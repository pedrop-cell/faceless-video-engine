"""Equipe de Qualidade: the last gate of each stage. It never repairs anything itself: every
problem goes back to the team that caused it, and is checked again when it returns.

Two gates:
  check_script  before the voice is recorded, when a new sentence is still free
  check_video   before the video reaches the person: the product as a whole (does it keep what the
                title promises?) and the process (did every stage deliver what the next one needs?)

A problem is the same dict of review.problem(), plus "team": roteiro or video. What comes back too
often is remembered (lessons), so the writer is told about it before the next script.
"""
import re
import subprocess
import tempfile
from pathlib import Path

from src import llm

from . import review
from .common import NO_WINDOW, full_script, promised, script_parts
from .review import problem

FRAMES = 14           # moments of the finished video shown to the model
MAX_REUSED = 0.35     # share of scenes that may repeat a picture
MAX_STOCK = 0.25      # share of scenes that may come from a stock photo bank
LESSONS_KEPT = 12

ENGLISH = {"the", "and", "of", "with", "was", "were", "that", "this", "from", "they", "his", "her", "which", "have", "had"}

PRODUCT_PROMPT = """Você é o responsável pela qualidade de um canal profissional de documentários no YouTube. As
outras equipes já terminaram. Decida se este vídeo pode chegar ao dono do canal, olhando o PRODUTO
INTEIRO, não detalhes que elas já conferiram.

Título: {title}
Roteiro:
{script}

As imagens são a miniatura (quando houver) e {count} momentos do vídeo, em ordem, com a fala de cada um.

Verifique só isto:
- promessa: o vídeo entrega o que o título diz? Conte os itens quando o título traz um número.
- começo: os primeiros segundos dão vontade de continuar?
- unidade: imagens, falas e textos parecem do mesmo vídeo, com acabamento profissional?
- idioma: alguma fala ou texto na tela em outra língua sem motivo?
- imagens: o conjunto é de fotos reais do assunto, ou parece banco de imagens?

Aponte só o que um espectador notaria. Se o vídeo está bom, devolva a lista vazia.
Em "team", quem conserta: "roteiro" (texto e título) ou "video" (imagens). Para "video", dê em
"moment" o número do momento e em "search" o título do artigo da Wikipédia em inglês sobre o que
deveria aparecer. Para "roteiro", copie em "quote" o trecho exato.

Responda SOMENTE com JSON válido:
{{"problems": [{{"team": "roteiro ou video", "severity": "grave ou medio", "problem": "em uma frase",
"fix": "em uma frase", "quote": "", "moment": 0, "search": ""}}], "summary": "sua decisão em uma frase"}}"""


def _for(team: str, *args, **repair) -> dict:
    return {**problem(*args, **repair), "team": team}


def check_script(video: dict) -> list:
    """What the voice would read as it is, wrong. No AI: it runs before every recording."""
    plan, out = video["data"]["plan"], []
    for label, part in script_parts(plan):
        for sentence in re.split(r"(?<=[.!?…])\s+", part["script"]):
            words = re.findall(r"[a-zà-ú']+", sentence.lower())
            if len(words) >= 4 and sum(w in ENGLISH for w in words) >= 0.2 * len(words):
                out.append(_for("roteiro", "grave", "idioma", f"Frase em inglês em \"{label}\".",
                                "Escrever em português.", sentence))
        if re.search(r"[*#_\[\]{}<>]|https?:", part["script"]):
            out.append(_for("roteiro", "grave", "idioma", f"Há símbolos que a voz leria em voz alta em \"{label}\".",
                            "Deixar só texto falado.", part["script"][:80]))
    count = promised(plan["title"])
    if "items" in plan and plan.get("format") == "lista" and count and count != len(plan["items"]):
        out.append(_for("roteiro", "grave", "titulo", f"O título promete {count} itens e o vídeo tem {len(plan['items'])}.",
                        f"Trocar o número do título para {len(plan['items'])}."))
    return out


def _process(video: dict, config: dict) -> list:
    """Did each stage deliver what it had to? Measured, not judged."""
    data, out = video["data"], []
    scenes = data.get("scenes") or []
    if not (data.get("dossier") or {}).get("text"):
        out.append(_for("roteiro", "medio", "fato", "O roteiro foi escrito sem nenhuma fonte.", "Confira os fatos."))
    for p in (data.get("script_review") or {}).get("problems", []):
        if p["severity"] == "grave":
            out.append({**p, "team": "roteiro", "tried": True})  # the writers already had their rounds
    for p in (data.get("video_review") or {}).get("problems", []):
        if p["severity"] != "leve":
            out.append({**p, "team": "video"})
    if scenes:
        stock = [i for i, s in enumerate(scenes) if s.get("bank") == "Pixabay"]
        if len(stock) > MAX_STOCK * len(scenes):
            out.append(_for("video", "medio", "imagem", f"{len(stock)} de {len(scenes)} cenas usam foto de banco, não do assunto.",
                            "Buscar fotos reais.", action="cena", scenes=stock))
        reused = [i for i, s in enumerate(scenes) if s["kind"] == "repetida"]
        if len(reused) > MAX_REUSED * len(scenes) and not any(set(p.get("scenes", [])) & set(reused) for p in out):
            out.append(_for("video", "medio", "imagem", f"{len(reused)} de {len(scenes)} cenas repetem imagem.",
                            "Buscar mais imagens.", action="cena", scenes=reused))
    return out + check_script(video)


def _product(video: dict, config: dict) -> tuple[list, str]:
    """A model sees the finished video from beginning to end, as the audience will."""
    data, path = video["data"], Path(video["data"]["file"])
    scenes = data.get("scenes") or []
    step = max(1, len(scenes) / FRAMES)
    picked = sorted({int(i * step) for i in range(min(FRAMES, len(scenes)))})
    images, out = [], []
    with tempfile.TemporaryDirectory() as folder:
        thumb = Path(data.get("thumb_custom") or "")
        if data.get("thumb_custom") and thumb.exists():
            images.append(("Miniatura", thumb))
        for number, i in enumerate(picked, 1):
            frame, at = Path(folder) / f"{number}.jpg", (scenes[i]["start"] + scenes[i]["end"]) / 2
            subprocess.run(["ffmpeg", "-y", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=-2:480",
                            str(frame)], capture_output=True, timeout=120, creationflags=NO_WINDOW)
            if frame.exists():
                images.append((f"Momento {number}. Fala: {scenes[i]['text']}", frame))
        answer = llm.generate_json(PRODUCT_PROMPT.format(title=data["plan"]["title"], script=full_script(data["plan"]),
                                                         count=len(picked)), config, images=images)
    script = review._flat(full_script(data["plan"]))
    for raw in answer.get("problems") or []:
        cleaned = review._clean({"problems": [raw]}, "produto") if isinstance(raw, dict) else []
        if not cleaned:
            continue
        found = {**cleaned[0], "team": "video" if raw.get("team") == "video" else "roteiro"}
        if found["team"] == "video":
            number = re.search(r"\d+", str(raw.get("moment")))
            number = int(number.group()) if number else 0
            if not 1 <= number <= len(picked):
                continue  # nothing anyone could act on
            found.update(action="cena", scenes=[picked[number - 1]], search=str(raw.get("search") or "")[:80])
        elif found["quote"] and review._flat(found["quote"])[:60] not in script + " " + review._flat(data["plan"]["title"]):
            continue  # complains about words the video does not have
        out.append(found)
    return out, str(answer.get("summary") or "")


def check_video(video: dict, config: dict) -> dict:
    """The verdict before release: the report of review.report(), each problem with its team."""
    problems, notes, summary = _process(video, config), [], ""
    try:
        seen, summary = _product(video, config)
        known = {(p["team"], tuple(p.get("scenes", [])), p["quote"]) for p in problems}
        problems += [p for p in seen if (p["team"], tuple(p.get("scenes", [])), p["quote"]) not in known]
    except Exception as e:
        notes.append(f"A Qualidade não conseguiu assistir ao vídeo inteiro ({str(e)[:80]}).")
    return review.report(problems, summary, notes, scenes=len(video["data"].get("scenes") or []))


def learn(store, problems: list) -> None:
    """Remember what was sent back to the writers, newest last."""
    mine = [f"{p['problem']} {p['fix']}".strip()[:200] for p in problems]
    if mine:
        kept = [x for x in store.get("lessons", []) if x not in mine]
        store.set("lessons", (kept + mine)[-LESSONS_KEPT:])


def solved(before: list, after: list) -> list:
    """The problems of the first verdict that the second one no longer has."""
    left = {(p["team"], p["problem"]) for p in after}
    scenes = {n for p in after for n in p.get("scenes", [])}
    return [p for p in before if (p["team"], p["problem"]) not in left and not set(p.get("scenes", [])) & scenes]
