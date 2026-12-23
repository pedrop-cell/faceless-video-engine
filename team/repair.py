"""Setup problems the code team can solve on this computer without touching the code."""
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import requests

from src import remotion_render

from .common import ROOT, run

NODE_URL = "https://nodejs.org/dist/latest-v24.x/"  # the long-term version, always its newest fix
NODE_DIR = ROOT / "data" / "node"  # the app's own copy; it goes away with the app


def find_node() -> bool:
    """True if npm is usable. On Windows it also looks where the installer puts it: a
    program opened before (or by) the Node.js setup still has the old PATH."""
    if shutil.which("npm"):
        return True
    if (NODE_DIR / "npm.cmd").exists():
        os.environ["PATH"] += os.pathsep + str(NODE_DIR)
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


def download_node() -> None:
    """Put Node.js from nodejs.org inside the app's folder. Unlike its installer, this asks
    Windows for no permission, which was where the setup used to stop."""
    kind = "arm64" if platform.machine().lower() == "arm64" else "x64"
    sums = requests.get(NODE_URL + "SHASUMS256.txt", timeout=60)
    sums.raise_for_status()
    digest, name = next(line.split() for line in sums.text.splitlines() if line.endswith(f"-win-{kind}.zip"))
    NODE_DIR.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=NODE_DIR.parent) as tmp:
        package, seen = Path(tmp) / "node.zip", hashlib.sha256()
        with requests.get(NODE_URL + name, stream=True, timeout=60) as answer, package.open("wb") as out:
            answer.raise_for_status()
            for chunk in answer.iter_content(1 << 20):
                seen.update(chunk)
                out.write(chunk)
        if seen.hexdigest() != digest:
            raise RuntimeError("O Node.js baixado chegou incompleto. Clique em Instalar agora de novo.")
        with zipfile.ZipFile(package) as bundle:
            bundle.extractall(tmp)
        shutil.rmtree(NODE_DIR, ignore_errors=True)
        (Path(tmp) / name.removesuffix(".zip")).replace(NODE_DIR)


def install_remotion() -> None:
    """Install Node.js (if missing), the Remotion project and its browser. Raises
    RuntimeError with a message the person can act on."""
    if not find_node():
        by_hand = "Baixe a versão LTS em nodejs.org, instale e clique em Instalar agora de novo."
        if os.name != "nt":
            raise RuntimeError(f"O Node.js não está instalado. {by_hand}")
        try:
            download_node()
        except (OSError, StopIteration, zipfile.BadZipFile) as e:  # requests' errors are OSErrors
            raise RuntimeError(f"O Node.js não foi baixado. {by_hand} Detalhe: {e or type(e).__name__}") from e
        if not find_node():
            raise RuntimeError(f"O Node.js baixado não foi encontrado. {by_hand}")
    project = remotion_render.project_dir()
    result = run([shutil.which("npm"), "install", "--no-audit", "--no-fund"], timeout=1800, cwd=project)
    if result.returncode or not remotion_render.available():
        raise RuntimeError(f"O npm não terminou a instalação. Detalhe: {_tail(result)}")
    # fetched now, so the first video does not stall on the download
    result = run([shutil.which("npx"), "remotion", "browser", "ensure"], timeout=1200, cwd=project)
    if result.returncode:
        raise RuntimeError(f"O navegador do Remotion não foi baixado. Detalhe: {_tail(result)}")


def main() -> int:
    """The installer's step: python -m team.repair"""
    if find_node() and remotion_render.available():
        print("Remotion ok")
        return 0
    print("Baixando e instalando. Pode parecer parado por alguns minutos.", flush=True)
    try:
        install_remotion()
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"O Remotion não foi instalado. {e}")
        return 1
    print("Remotion ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
