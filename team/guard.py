"""Equipe de Código: keeps looking for bugs in the code, the logs and the setup.

It finds and explains. Changing the code is fixer.py's job, behind tests and with a way back.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta

from src import llm, music, remotion_render

from .common import CONFIG_FILE, LOG_DIR, ROOT, load_config, python_exe, run
from .store import Store

LOG_WINDOW = timedelta(days=3)
# the internet dropping is not a problem in the code; the video that stopped says so itself
OFFLINE = re.compile(r"ClientConnect\w*Error|VoiceUnavailable|NameResolutionError|getaddrinfo failed")

EXPLAIN_PROMPT = """Um programa em Python que gera vídeos registrou este erro:
{error}

Trecho do código onde aconteceu ({where}):
{code}

Explique para alguém que não programa. Responda SOMENTE com JSON válido:
{{"cause": "a causa provável, em uma ou duas frases", "fix": "o que fazer para resolver: passos
simples se for configuração, internet ou chave; ou a mudança exata no código se for bug"}}"""

BUGS_PROMPT = """Você revisa código Python em busca de BUGS REAIS: erros que quebram a execução ou
dão resultado errado numa situação que acontece de verdade no uso normal, no Windows. Ignore estilo,
nomes, documentação, desempenho e hipóteses improváveis. O programa roda no computador de uma pessoa
e só ela usa.

Não aponte: programa, biblioteca, chave ou arquivo de configuração que falte no computador (outra
verificação já cuida disso), falta de internet, nem erro que o programa já deixa aparecer com clareza.

Arquivo {name}:
{code}

Responda SOMENTE com JSON válido, com no máximo 3 itens, e lista vazia se não houver bug claro:
{{"bugs": [{{"line": "a linha de código exata, copiada do arquivo", "title": "o bug em até 12
palavras", "scenario": "a situação concreta em que ele acontece e o resultado errado",
"fix": "a mudança exata no código"}}]}}"""

CONFIRM_PROMPT = """Outro revisor afirma que este código Python tem um bug. Tente provar que ele está
ERRADO. O bug só é real se você conseguir apontar, no próprio código, o caminho que leva ao resultado
errado durante o uso normal. Não é bug se: depende de algo faltar no computador (programa, chave,
internet, configuração); fala de uma opção ou tela que o código não mostra existir; ou o código já
trata o caso em outro ponto, como um filtro, um glob ou uma condição anterior que impede o valor
problemático de chegar à linha. Siga de onde vem cada valor antes de responder.

Afirmação: {title}
Cenário: {scenario}
Linha: {line}

Arquivo {name}:
{code}

Responda SOMENTE com JSON válido: {{"reason": "sua conclusão em uma frase", "real": true ou false}}"""

REVIEW_VERSION = 3  # raise it when the prompts change, so every file is read again


def _files() -> list:
    return sorted([*ROOT.glob("*.py"), *(ROOT / "src").glob("*.py"), *(ROOT / "team").glob("*.py")])


def _key(*parts) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:16]


def check_setup(remotion_error: str = "", preparing: bool = False) -> list:
    """(key, severity, title, detail, suggestion) for everything the PC is missing. preparing:
    the app has yet to install the renderer by itself, so there is nothing to ask for."""
    out = []
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            out.append((tool, "grave", f"O programa {tool} não foi encontrado",
                        "Sem ele nenhum vídeo é montado.", "Rode o INSTALAR.bat de novo."))
    if not os.getenv("GEMINI_API_KEY", "").strip():
        out.append(("gemini", "grave", "Falta a chave do Gemini",
                    "As equipes usam o Gemini para pesquisar, escrever e revisar.",
                    "Crie a chave grátis no Google AI Studio e cole em Ajustes."))
    if not preparing and not remotion_render.available():
        out.append(("remotion", "leve", "O renderizador Remotion não está instalado",
                    "Os vídeos saem pelo ffmpeg, com animações mais simples."
                    + (f"\n\nÚltima tentativa: {remotion_error}" if remotion_error else ""),
                    "Clique em Instalar agora. Leva alguns minutos."))
    if not music.has_music():
        out.append(("music", "leve", "Os vídeos estão sem trilha sonora",
                    "A pasta assets/music está vazia, então só há a voz.",
                    "Baixe músicas da Biblioteca de Áudio do YouTube e coloque os .mp3 em "
                    "assets/music/suspense e assets/music/chill."))
    free_gb = shutil.disk_usage(ROOT).free / 1e9
    if free_gb < 5:
        out.append(("disk", "medio", f"Pouco espaço em disco ({free_gb:.1f} GB livres)",
                    "A montagem usa vários GB temporários.", "Apague vídeos já publicados."))
    try:
        config = load_config()
        for name in ("niche", "channel_persona", "video", "llm"):
            if name not in config:
                out.append((f"config-{name}", "grave", f"O config.json não tem o campo {name}", "",
                            "Copie o campo do arquivo config.example.ptbr.json."))
    except json.JSONDecodeError as e:
        out.append(("config", "grave", "O config.json está com erro de formatação",
                    f"Linha {e.lineno}: {e.msg}",
                    f"Corrija a linha, ou apague {CONFIG_FILE.name} para voltar ao padrão."))
    return out


def check_static() -> list:
    """Syntax errors and undefined names, without running anything."""
    out = []
    for path in _files():
        name = path.relative_to(ROOT).as_posix()
        try:
            compile(path.read_text(encoding="utf-8-sig"), name, "exec")
        except SyntaxError as e:
            out.append((_key("syntax", name), "grave", f"Erro de sintaxe em {name}",
                        f"Linha {e.lineno}: {e.msg}", "Desfaça a última mudança nesse arquivo.", name))
    result = run([python_exe(), "-m", "pyflakes", *map(str, _files())], timeout=120)
    for line in result.stdout.splitlines():
        if not re.search(r"undefined name|referenced before|redefinition of", line):
            continue  # unused imports and the like break nothing
        match = re.match(r"(.+?\.py):(\d+):\d+:? (.+)", line)
        if match:
            name = os.path.relpath(match.group(1), ROOT).replace("\\", "/")
            out.append((_key("flakes", name, match.group(3)), "grave", f"Nome inválido em {name}",
                        f"Linha {match.group(2)}: {match.group(3)}", "", name))
    return out


def check_tests() -> list:
    if not (ROOT / "tests").exists():
        return []
    try:
        result = run([python_exe(), "-m", "unittest", "discover", "-s", "tests", "-t", "."], timeout=300)
    except subprocess.TimeoutExpired:
        return [("tests-timeout", "medio", "Os testes automáticos travaram", "Passaram de 5 minutos.", "")]
    if result.returncode == 0:
        return []
    failed = re.findall(r"^(?:FAIL|ERROR): (.+)$", result.stderr, flags=re.M)
    return [("tests", "grave", f"{len(failed) or 'Alguns'} testes automáticos falharam",
             "\n".join(failed) + "\n\n" + result.stderr[-2500:], "")]


def check_update() -> list:
    """Is there a newer version of the project on GitHub?"""
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        return []
    try:
        # never let git open a login window from the background
        if run(["git", "-c", "credential.interactive=never", "fetch", "--quiet", "origin", "main"],
               timeout=60).returncode:
            return []
        behind = run(["git", "rev-list", "--count", "HEAD..origin/main"], timeout=30).stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        return []
    if behind.isdigit() and int(behind):
        return [("update", "leve", "Há uma versão nova do programa",
                 f"{behind} atualizações no GitHub ainda não estão neste computador.",
                 "Clique em Atualizar agora. No fim, o app pede para reiniciar.")]
    return []


def log_errors(now: datetime | None = None) -> list:
    """Distinct recent failures in logs/: (key, last line, traceback, file, line number, time)."""
    now, found = now or datetime.now(), {}
    for path in sorted(LOG_DIR.glob("*.log")) if LOG_DIR.exists() else []:
        text = path.read_text(encoding="utf-8", errors="replace")
        for entry in re.split(r"(?m)^(?=\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\])", text):
            if "Traceback (most recent call last)" not in entry:
                continue
            at = datetime.strptime(entry[1:20], "%Y-%m-%d %H:%M:%S")
            if now - at > LOG_WINDOW:
                continue
            frames = [(f, n) for f, n in re.findall(r'File "(.+?)", line (\d+)', entry)
                      if str(ROOT) in f and "site-packages" not in f]
            errors = [ln for ln in entry.splitlines() if re.match(r"[\w.]+(Error|Exception|Exit|Expired)\b", ln)]
            last = errors[-1] if errors else entry.strip().splitlines()[-1]
            if OFFLINE.search(last):
                continue
            file, line = frames[-1] if frames else ("", "0")
            name = os.path.relpath(file, ROOT).replace("\\", "/") if file else ""
            # digits change on every run (ids, timestamps): they are not part of the bug
            key = _key("log", name, line, re.sub(r"\d+", "#", last)[:160])
            found[key] = (key, last[:200], entry.strip()[-2500:], name, int(line), at.timestamp())
    return list(found.values())


def explain(error: tuple, config: dict) -> tuple[str, str]:
    _, _, detail, name, line, _ = error
    code = "(não disponível)"
    if name and (ROOT / name).exists():
        rows = (ROOT / name).read_text(encoding="utf-8-sig").splitlines()
        code = "\n".join(rows[max(0, line - 25):line + 10])
    answer = llm.generate_json(EXPLAIN_PROMPT.format(error=detail, where=f"{name}:{line}", code=code), config)
    return str(answer.get("cause") or ""), str(answer.get("fix") or "")


def review_next_file(store: Store, config: dict) -> tuple[str, int] | None:
    """Read one file that changed since it was last read. Returns (name, bugs) or None."""
    if store.get("review_version") != REVIEW_VERSION:
        store.drop_readings()  # one file is read per round: old claims would linger for days
        store.set("review_version", REVIEW_VERSION)
    reviewed = store.get("reviewed_files", {})
    for path in _files():
        code = path.read_text(encoding="utf-8-sig")
        name, digest = path.relative_to(ROOT).as_posix(), _key(REVIEW_VERSION, code)
        if len(code) < 200 or reviewed.get(name) == digest:
            continue
        answer = llm.generate_json(BUGS_PROMPT.format(name=name, code=code), config)
        seen, rows = set(), {ln.strip() for ln in code.splitlines()}
        for bug in (answer.get("bugs") or [])[:3]:
            quoted = str(bug.get("line") or "").strip()
            if len(quoted) < 5 or quoted not in rows:
                continue  # a bug on a line that does not exist is an invented bug
            # a first reading invents problems; only what survives a sceptic is shown
            check = llm.generate_json(CONFIRM_PROMPT.format(
                title=bug.get("title"), scenario=bug.get("scenario"), line=quoted, name=name, code=code),
                config)
            if check.get("real") is not True:
                continue
            key = _key("review", name, quoted)
            seen.add(key)
            store.report_issue(key, f"leitura:{name}", "medio", str(bug.get("title") or "Possível bug"),
                               f"{bug.get('scenario', '')}\n\nLinha: {quoted}", str(bug.get("fix") or ""), name)
        store.resolve_missing(f"leitura:{name}", seen)
        store.set("reviewed_files", {**reviewed, name: digest})
        return name, len(seen)
    return None


def run_checks(store: Store, config: dict | None, preparing: bool = False) -> int:
    """One full round. config is None when config.json itself is broken."""
    fresh = 0

    def publish(source: str, rows: list) -> None:
        nonlocal fresh
        seen = set()
        for row in rows:
            key, severity, title, detail, suggestion, file = (*row, "")[:6]
            key = f"{source}:{key}"
            seen.add(key)
            fresh += store.report_issue(key, source, severity, title, detail, suggestion, file)
        store.resolve_missing(source, seen)

    publish("computador", check_setup(store.get("remotion_error", ""), preparing))
    publish("código", check_static())
    publish("testes", check_tests())
    publish("versão", check_update())

    use_ai = bool(config and os.getenv("GEMINI_API_KEY", "").strip())
    rows = []
    fixed = {p["issue"]: p["at"] for p in reversed(store.get("patches", [])) if p["status"] != "undone"}
    for error in log_errors():
        key, last, detail, name, _, at = error
        if fixed.get(f"registro:{key}", 0) > at:
            continue  # the log remembers it, but the code has been fixed since
        known = store.issue_by_key(f"registro:{key}")
        suggestion = known["suggestion"] if known else ""
        if not suggestion and use_ai:
            try:
                cause, fix = explain(error, config)
                suggestion = f"{cause}\n{fix}".strip()
            except Exception:
                pass  # the raw error is still worth showing
        rows.append((key, "medio", last, detail, suggestion, name))
    publish("registro", rows)

    if use_ai:
        try:
            done = review_next_file(store, config)
            if done:
                store.event("codigo", f"Leu {done[0]}: " + (f"{done[1]} possíveis bugs" if done[1] else "nada errado"))
        except Exception as e:
            store.event("codigo", f"A leitura do código por IA não respondeu: {str(e)[:120]}", "aviso")
    # what the AI suspects from reading is not a confirmed problem, so it is not counted
    total = sum(not i["source"].startswith("leitura:") for i in store.issues())
    store.event("codigo", f"Verificação completa: {total} {'ponto' if total == 1 else 'pontos'} em aberto" if total
                else "Verificação completa: tudo certo", "aviso" if fresh else "ok")
    return fresh


if __name__ == "__main__":  # python -m team.guard: the same checks from a terminal
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    db = Store()
    run_checks(db, load_config())
    for issue in db.issues():
        print(f"[{issue['severity']}] {issue['title']}\n    {issue['suggestion'] or issue['detail'][:200]}")
    sys.exit(1 if any(i["severity"] == "grave" for i in db.issues()) else 0)
