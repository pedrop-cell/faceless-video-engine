"""Shared plumbing: paths, config, logging and child processes."""
import json
import os
import re
import subprocess
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "library"
LOG_DIR = ROOT / "logs"
CONFIG_FILE = ROOT / "config.json"
CONFIG_EXAMPLE = ROOT / "config.example.ptbr.json"
ENV_FILE = ROOT / ".env"

# The app runs without a console on Windows. Without this flag every ffmpeg call
# would flash a black window on the person's screen.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_config_lock = threading.Lock()


def load_config() -> dict:
    with _config_lock:
        source = CONFIG_FILE if CONFIG_FILE.exists() else CONFIG_EXAMPLE
        return json.loads(source.read_text(encoding="utf-8-sig"))


def long_minutes(config: dict) -> int:
    return int(config.get("longform", {}).get("target_minutes") or 10)


def update_config(changes: dict) -> None:
    """Merge {"section.key": value} changes into config.json, keeping the rest."""
    config = load_config()
    with _config_lock:
        for dotted, value in changes.items():
            node = config
            *parents, leaf = dotted.split(".")
            for name in parents:
                node = node.setdefault(name, {})
            node[leaf] = value
        write_atomic(CONFIG_FILE, json.dumps(config, indent=2, ensure_ascii=False))


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def set_env_key(name: str, value: str) -> None:
    """Store a key in .env and make it visible to this process right away."""
    value = value.strip()
    if not re.fullmatch(r"[\w\-.]+", value):
        raise ValueError("A chave tem caracteres inválidos. Copie de novo, sem espaços.")
    lines = []
    if ENV_FILE.exists():
        lines = [ln for ln in ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
                 if not ln.strip().startswith(f"{name}=")]
    lines.append(f"{name}={value}")
    write_atomic(ENV_FILE, "\n".join(lines) + "\n")
    os.environ[name] = value


def redact(text: str) -> str:
    """Strip API keys from anything that will be stored or shown."""
    for name in ("GEMINI_API_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY", "YOUTUBE_API_KEY", "WIKIMEDIA_CONTACT"):
        value = os.getenv(name, "").strip()
        if value:
            text = text.replace(value, "***")
    return re.sub(r"([?&]key=)[\w\-]+", r"\1***", text)


def log_error(where: str) -> str:
    """Append the current exception to logs/ (same format as the pipeline, so the
    code team can read it) and return a one-line summary."""
    LOG_DIR.mkdir(exist_ok=True)
    now = datetime.now()
    with open(LOG_DIR / f"app-{now:%Y-%m}.log", "a", encoding="utf-8") as f:
        f.write(f"[{now:%Y-%m-%d %H:%M:%S}] FAILED: {where}\n{redact(traceback.format_exc())}\n")
    exc = sys.exc_info()[1]
    return redact(f"{exc}" or type(exc).__name__)[:400]


def python_exe() -> str:
    """python.exe even when the app itself runs under pythonw.exe: a child of
    pythonw has no console, so each of ITS children would open a window."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.exists():
            return str(console)
    return str(exe)


def child_env() -> dict:
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


def run(args: list, timeout: int = 600, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace", env=child_env(),
                          creationflags=NO_WINDOW)


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop a child and everything it started (ffmpeg, node)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def script_parts(plan: dict) -> list:
    """Every spoken block of a plan as (label, dict holding "script"), in order.
    A Short is one block; a long video is intro, items and outro."""
    if "items" in plan:
        return ([("Abertura", plan["intro"])]
                + [(item.get("name") or f"Item {i + 1}", item)
                   for i, item in enumerate(plan["items"])]
                + [("Encerramento", plan["outro"])])
    return [("Roteiro", plan)]


def full_script(plan: dict) -> str:
    parts = script_parts(plan)
    if len(parts) == 1:
        return parts[0][1]["script"]
    return "\n\n".join(f"[{label}]\n{part['script']}" for label, part in parts)


def promised(title: str) -> int:
    """How many items the title announces: 15 in "15 descobertas que...". 0 when it announces none."""
    match = re.match(r"\W*(?:as |os |top )?(\d{1,2})\s+[^\W\d]", title.lower())
    # "20 anos depois" counts time, not items
    if not match or re.match(r"\W*(?:as |os |top )?\d{1,2}\s+(anos?|dias?|horas?|minutos?|segundos?|s[ée]culos?|mil|milh)", title.lower()):
        return 0
    return int(match.group(1))
