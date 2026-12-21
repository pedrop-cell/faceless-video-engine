"""Setup problems the code team can solve on this computer without touching the code."""
import os
import shutil
import subprocess
from pathlib import Path

from src import remotion_render

from .common import run

NODE_ID = "OpenJS.NodeJS.LTS"


def find_node() -> bool:
    """True if npm is usable. On Windows it also looks where the installer puts it: a
    program opened before (or by) the Node.js setup still has the old PATH."""
    if shutil.which("npm"):
        return True
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        for sub in ("nodejs", "Programs/nodejs"):
            folder = Path(os.getenv(base) or "-") / sub
            if (folder / "npm.cmd").exists():
                os.environ["PATH"] += os.pathsep + str(folder)
                return True
    return False


def find_ffmpeg() -> bool:
    """Same as find_node, for the places winget puts ffmpeg."""
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    winget = Path(os.getenv("LOCALAPPDATA") or "-") / "Microsoft" / "WinGet"
    for folder in (winget / "Links", *winget.glob("Packages/Gyan.FFmpeg*/*/bin")):
        if (folder / "ffmpeg.exe").exists():
            os.environ["PATH"] += os.pathsep + str(folder)
            return True
    return False


def _tail(result: subprocess.CompletedProcess) -> str:
    lines = [ln.strip() for ln in (result.stderr + "\n" + result.stdout).splitlines() if ln.strip()]
    errors = [ln for ln in lines if "ERR!" in ln or "error" in ln.lower()]
    return " | ".join((errors or lines)[:4])[:500] or f"código {result.returncode}"


def install_remotion() -> None:
    """Install Node.js (if missing), the Remotion project and its browser. Raises
    RuntimeError with a message the person can act on."""
    if not find_node():
        if not shutil.which("winget"):
            raise RuntimeError("O Node.js não está instalado. Baixe a versão LTS em nodejs.org, instale "
                               "e clique em Instalar agora de novo.")
        result = run(["winget", "install", "--id", NODE_ID, "-e", "--silent",
                      "--accept-source-agreements", "--accept-package-agreements"], timeout=1200)
        if not find_node():
            raise RuntimeError("O Windows não instalou o Node.js. Se apareceu um pedido de permissão, "
                               f"clique em Sim na próxima vez. Detalhe: {_tail(result)}")
    project = remotion_render.project_dir()
    result = run([shutil.which("npm"), "install", "--no-audit", "--no-fund"], timeout=1800, cwd=project)
    if result.returncode or not remotion_render.available():
        raise RuntimeError(f"O npm não terminou a instalação. Detalhe: {_tail(result)}")
    # fetched now, so the first video does not stall on the download
    result = run([shutil.which("npx"), "remotion", "browser", "ensure"], timeout=1200, cwd=project)
    if result.returncode:
        raise RuntimeError(f"O navegador do Remotion não foi baixado. Detalhe: {_tail(result)}")
