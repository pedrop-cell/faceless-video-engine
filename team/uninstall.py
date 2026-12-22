"""Removes the program and everything it made from this computer.

Runs in two halves, because a program cannot delete the folder it is running from:
  1. the app, or DESINSTALAR.bat, asks the person and calls start()
  2. a copy of this file in the temporary folder waits for the app to close and deletes

The copy runs alone, so this file uses nothing but the standard library.
"""
import argparse
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
CONFIRMATION = "APAGAR"
SHORTCUT = "Canal Dark.lnk"
TASKS = ["YouTube Shorts Daily Upload", "YouTube Weekly Longform Upload"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# everything the program brings or creates at the top of its folder
OURS = {
    ".git", ".gitignore", ".env", ".env.example", ".env.tmp", "app.py", "authorize.py", "make_brand_sound.py",
    "run_daily.py", "run_weekly.py", "requirements.txt", "LICENSE", "README.md", "GUIA_PTBR.md", "ABRIR_APP.bat",
    "INSTALAR.bat", "DESINSTALAR.bat", "instalar.ps1", "setup_schedule.ps1", "setup_schedule_weekly.ps1",
    "config.json", "config.json.tmp", "config.example.json", "config.example.ptbr.json", "client_secret.json",
    "token.json", "token.json.old", "__pycache__", "assets", "branding", "data", "library", "logs", "output",
    "remotion", "src", "team", "tests", "web", "work"}


def problem_with(root: Path) -> str:
    """Why this folder must not be deleted, or nothing."""
    root = root.resolve()
    if not all((root / name).is_file() for name in ("app.py", "run_daily.py", "run_weekly.py", "team/uninstall.py")):
        return "Esta pasta não parece ser a do Canal Dark."
    home = Path.home().resolve()
    if root == Path(root.anchor) or root == home or root in home.parents \
            or root in [home / n for n in ("Desktop", "Documents", "Downloads", "OneDrive")]:
        return "O programa está solto numa pasta do Windows, junto com outras coisas. Apague os arquivos dele à mão."
    return ""


def inventory(root: Path = ROOT) -> dict:
    """What will be lost, for the person to decide."""
    size = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return {"folder": str(root), "gigabytes": round(size / 1e9, 2),
            "videos": len(list((root / "library").glob("*/video.mp4"))),
            "others": sorted(p.name for p in root.iterdir() if p.name not in OURS and p.suffix != ".whl"),
            "problem": problem_with(root)}


def start(root: Path = ROOT, port: int = PORT) -> None:
    """Launch the second half. The caller must close the app right after."""
    problem = problem_with(root)
    if problem:
        raise ValueError(problem)
    folder = Path(tempfile.mkdtemp(prefix="canal_dark_"))
    helper = folder / "uninstall.py"
    shutil.copyfile(Path(__file__).resolve(), helper)
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if os.name == "nt" else 0
    subprocess.Popen([str(windowless if windowless.exists() else exe), str(helper), "--delete", str(root),
                      "--port", str(port)], cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=flags, start_new_session=True)


# ------------------------------------------------------------------ the second half

def _app_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _remove(root: Path) -> list:
    """Delete the folder, insisting for a minute. Returns what could not be deleted."""
    def unlock(function, path, _):  # Git marks its files read-only, and Windows then refuses
        try:
            os.chmod(path, stat.S_IWRITE)
            function(path)
        except OSError:
            pass  # still in use: the next round tries again
    for _ in range(30):
        if not root.exists():
            break
        shutil.rmtree(root, **{"onexc" if sys.version_info >= (3, 12) else "onerror": unlock})
        if root.exists():
            time.sleep(2)
    return [str(p) for p in root.rglob("*") if p.is_file()] if root.exists() else []


def _run(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, creationflags=NO_WINDOW)
    return result.stdout.decode("utf-16" if result.stdout[:2] == b"\xff\xfe" else "utf-8", errors="replace")


def _remove_from_windows(root: Path, tasks: list) -> None:
    """The desktop shortcut and the scheduled runs, only when they point to this folder."""
    for name in tasks:
        if str(root).lower() in _run("schtasks", "/query", "/tn", name, "/xml").lower():
            _run("schtasks", "/delete", "/tn", name, "/f")
    desktop = _run("powershell", "-NoProfile", "-Command",
                   "[Console]::OutputEncoding=[Text.Encoding]::UTF8; [Environment]::GetFolderPath('Desktop')").strip()
    link = Path(desktop or Path.home() / "Desktop") / SHORTCUT
    if link.exists():
        content, name = link.read_bytes().lower(), root.name.lower()
        if name.encode("utf-16-le") in content or name.encode("cp1252", "replace") in content:
            link.unlink(missing_ok=True)


def _tell(text: str) -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Canal Dark", 0x40)
    else:
        print(text)


def delete(root: Path, port: int) -> int:
    root = root.resolve()
    problem = problem_with(root)  # checked again: this half receives a path from outside
    if problem:
        _tell(problem)
        return 1
    try:
        config = json.loads((root / "config.json").read_text(encoding="utf-8-sig"))
        named = [config.get("schedule_task_name"), config.get("longform", {}).get("schedule_task_name")]
        tasks = TASKS + [name for name in named if isinstance(name, str) and name]
    except (OSError, ValueError, AttributeError):
        tasks = TASKS
    for _ in range(60):
        if not _app_open(port):
            break
        time.sleep(1)
    else:
        _tell("O Canal Dark ainda está aberto, então nada foi apagado. Reinicie o computador e tente de novo.")
        return 1
    time.sleep(12)  # after closing the door the app gives a video in progress up to 10 s to stop
    if os.name == "nt":
        _remove_from_windows(root, tasks)
    left = _remove(root)
    if left:
        _tell("Quase tudo foi apagado, mas o Windows não liberou alguns arquivos. Reinicie o computador e apague "
              f"esta pasta à mão:\n\n{root}")
        return 1
    _tell("O Canal Dark foi apagado deste computador, com os vídeos e as chaves.")
    return 0


def ask_in_console() -> int:
    """DESINSTALAR.bat, for when the app does not open."""
    info = inventory()
    if info["problem"]:
        print(info["problem"])
        return 1
    print(f"Isto apaga para sempre a pasta {info['folder']}")
    print(f"São {info['gigabytes']} GB, com {info['videos']} vídeos, as chaves, os ajustes e a conexão com o YouTube.")
    if info["others"]:
        print("A pasta também tem arquivos que não são do programa e serão apagados: " + ", ".join(info["others"]))
    print("O que já está no YouTube não muda. Python, ffmpeg, Node.js e Git continuam instalados.")
    if input(f"\nPara confirmar, digite {CONFIRMATION} e aperte Enter: ").strip().upper() != CONFIRMATION:
        print("Nada foi apagado.")
        return 1
    if _app_open(PORT):
        try:
            state = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/state", timeout=10).read())
            if any(v["status"] == "uploading" for v in state.get("videos", [])):
                print("Um vídeo está sendo enviado ao YouTube. Tente de novo quando terminar.")
                return 1
            urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{PORT}/api/quit", data=b"{}", method="POST",
                headers={"X-App": "canal-dark"}), timeout=10).close()
        except (OSError, ValueError, KeyError):
            print("O app está aberto e não respondeu. Reinicie o computador e tente de novo.")
            return 1
    start()
    print("Apagando. Um aviso aparece quando terminar.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--delete", type=Path)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if not args.delete:
        sys.exit(ask_in_console())
    code = delete(args.delete, args.port)
    shutil.rmtree(Path(__file__).resolve().parent, ignore_errors=True)  # its own temporary copy
    sys.exit(code)
