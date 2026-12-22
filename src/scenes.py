"""Decides where the picture changes and what each picture shows.

The recorded narration is cut at the end of sentences and phrases, never in the middle of an
idea, and then a director reads the exact words of each scene to say what must be on screen
while they are spoken.
"""
import json
import re
from pathlib import Path

from . import llm

SHORTEST, LONGEST = 0.45, 1.5  # share of the usual scene length


def split(words: list, total: float, usual: float) -> list:
    """[{"start", "end", "text"}], covering the whole part from 0 to total seconds."""
    def cost(first: int, last: int) -> float:
        """How bad is a scene that speaks words[first..last]."""
        length = (words[last + 1]["start"] if last + 1 < len(words) else total) \
            - (words[first]["start"] if first else 0.0)
        mark = words[last]["word"][-1:]
        cut = 0.0 if mark in ".!?…" or last + 1 == len(words) else 0.35 if mark in ",;:" \
            else 1.2 if len(words[last]["word"]) > 3 else 2.5  # "o | Rio" splits a pair that is read together
        off = abs(length - usual) / usual
        if not SHORTEST * usual <= length <= LONGEST * usual:
            off += 2
        return cut + off

    best = [(0.0, 0)]  # best[i]: (cost of cutting words[:i] into scenes, where its last scene begins)
    for end in range(1, len(words) + 1):
        options = []
        for begin in range(end - 1, -1, -1):
            options.append((best[begin][0] + cost(begin, end - 1), begin))
            if words[end - 1]["end"] - words[begin]["start"] > 2.5 * usual:
                break
        best.append(min(options))
    out, end = [], len(words)
    while end:
        begin = best[end][1]
        out.append({"start": round(words[begin]["start"], 3) if begin else 0.0,
                    "end": round(words[end]["start"], 3) if end < len(words) else round(total, 3),
                    "text": " ".join(w["word"] for w in words[begin:end])})
        end = begin
    return out[::-1]


DIRECT_PROMPT = """You are the picture researcher of a YouTube documentary channel. For every scene below, say
which picture must be on screen WHILE those exact words are spoken. The pictures come from Wikipedia,
Wikimedia Commons, museums and stock photo sites, so they must be things that exist and can be found.

Video: {title}
Channel: {niche}
{direction}

For each scene return:
- "show": what the viewer sees, in one English sentence. Ask yourself: with the sound off, would
  someone understand what this moment is about? Pick the most concrete thing the words mention: the
  person, the place, the object, the document, the animal, the action.
- "subject": the exact title of the English Wikipedia article about the thing on screen: the artefact,
  person, place, building, event or animal ("Rosetta Stone", "Howard Carter", "Terracotta Army",
  "Valley of the Kings"). This is where the real pictures come from, so nearly every scene has one.
  Use the most specific article that exists. Leave it empty only for an everyday thing with no name.
- "query": an image search for the same thing in museums and archives, in English, 2 to 5 words, with
  the proper name when there is one ("Howard Carter opening tomb", "smallpox vaccine vial 1900s").
  Never moods or vague words: no "history", "mystery", "ancient", "old city", "people", "concept".
- "stock": only when "subject" is empty: the everyday thing, 1 to 3 words ("syringe", "wooden ship").
Rules:
- When the words have no picture of their own (a question, a link between ideas), use the person, place or
  object the sentence refers to, not a generic illustration.
- Stay on the same "subject" while the words do, and say in "show" which aspect each scene needs (the
  whole object, a detail, the site today, the discoverer). When the words name someone or somewhere
  else, change the subject with them.
- Respect the time and the country of the story. Only ask for modern things when the words are about today.

{parts}

Return ONLY valid JSON, with one entry for every scene number:
{{"scenes": [{{"n": 1, "show": "...", "subject": "...", "query": "...", "stock": "..."}}]}}"""


def direct(parts: list, title: str, config: dict) -> list:
    """What to show in each scene. parts: [{"about", "article", "scenes": [...]}] in order; returns
    one list of {"show", "subject", "query", "stock"} per part. Without a model, the subject of the
    part."""
    from .script_gen import editorial
    rows, number = [], 0
    for part in parts:
        rows.append(f"PART about: {part['about']}"
                    + (f" (main article: {part['article']})" if part.get("article") else ""))
        for scene in part["scenes"]:
            number += 1
            rows.append(f"{number}. \"{scene['text']}\"")
    given = {}
    try:
        answer = llm.generate_json(DIRECT_PROMPT.format(
            title=title, niche=config.get("niche", ""), parts="\n".join(rows),
            direction=editorial(config)["visual_direction"]), config, best=True)
        for row in answer.get("scenes") or []:
            query = re.sub(r"\s+", " ", str(row.get("query") or "")).strip()[:80]
            if query and str(row.get("n", "")).isdigit():
                subject = str(row.get("subject") or "").replace("_", " ").strip()[:120]
                given[int(row["n"])] = {"subject": subject, "show": str(row.get("show") or query)[:300], "query": query,
                                        "stock": "" if subject else str(row.get("stock") or "").strip()[:60]}
    except Exception as e:
        print(f"  Scene direction unavailable: {str(e)[:160]}")
    out, number = [], 0
    for part in parts:
        shots = []
        last = {"show": part["about"], "subject": part.get("article", ""), "query": part["about"][:80], "stock": ""}
        for _ in part["scenes"]:
            number += 1
            last = given.get(number, last)
            shots.append(last)
        out.append(shots)
    return out


def plan(parts: list, title: str, config: dict) -> None:
    """Fill part["scenes"] and part["shots"], keeping what an earlier run decided for the same
    narration. parts: [{"dir", "about", "article", "words", "seconds"}]."""
    usual = float(config["video"].get("seconds_per_clip", 5))
    if config["video"]["height"] > config["video"]["width"]:
        usual = min(usual, 4.0)  # a Short needs more movement
    new = []
    for part in parts:
        part["scenes"] = split(part["words"], part["seconds"], usual)
        saved = Path(part["dir"]) / "direction.json"
        earlier = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
        if earlier.get("scenes") == part["scenes"]:
            part["shots"] = earlier["shots"]
        else:
            new.append(part)
    if not new:
        return
    for part, shots in zip(new, direct(new, title, config)):
        part["shots"] = shots
        folder = Path(part["dir"])
        # pictures chosen for other words, and the segment built with them
        for name in ("scenes.json", "fixes.json", f"{folder.name}.mp4"):
            (folder / name).unlink(missing_ok=True)
        (folder / "direction.json").write_text(
            json.dumps({"scenes": part["scenes"], "shots": shots}), encoding="utf-8")
