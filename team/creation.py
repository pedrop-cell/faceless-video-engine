"""Equipe de Vídeo: turns an approved script into voice, pictures and the finished video."""
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from src import visuals

from .common import LIBRARY, NO_WINDOW, ROOT, child_env, kill_tree, python_exe, redact

STALL_SECONDS = 45 * 60  # a Remotion render can stay silent for up to 30 minutes

class Cancelled(Exception):
    """The person stopped this video."""


class BuildFailed(RuntimeError):
    """The engine stopped. It already wrote the full error to logs/ itself."""


def video_dir(video_id: int) -> Path:
    return LIBRARY / str(video_id)


def work_dir(video_id: int) -> Path:
    """The parts of a video still under review: voice, pictures, blocks. Kept so a repair
    redoes one scene instead of the whole video."""
    return video_dir(video_id) / "work"


def clear_work(video_id: int) -> None:
    shutil.rmtree(work_dir(video_id), ignore_errors=True)


def repair(video: dict, problems: list, give_up: bool = False) -> bool:
    """Undo the parts of a finished video that the review complained about, so the next
    produce() makes only those again. Returns False when the file itself was fixed.
    give_up: do not look for other pictures, stay on the ones beside the bad scenes."""
    work, scenes = work_dir(video["id"]), video["data"].get("scenes") or []
    rebuild = False
    for p in problems:
        if p["action"] == "cena":
            for number in p["scenes"]:
                scene = scenes[number]
                visuals.redo_scene(work / scene["part"], scene["index"], p.get("search", ""), give_up)
        elif p["action"] == "voz":
            for number in p["scenes"]:
                for name in ("words.json", "plain.json", "scenes.json", "direction.json"):  # the clips were cut for the old voice
                    (work / scenes[number]["part"] / name).unlink(missing_ok=True)
        elif p["action"] == "tudo":
            clear_work(video["id"])
            return True
        else:
            continue
        rebuild = True
        for part in {scenes[number]["part"] for number in p["scenes"]} - {""}:
            (work / part / f"{part}.mp4").unlink(missing_ok=True)
    if not rebuild:
        _normalize_sound(Path(video["data"]["file"]))
    return rebuild


def _normalize_sound(path: Path) -> None:
    """Best effort: if it fails the review still tells the person the sound is low."""
    louder = path.with_name("louder.mp4")
    subprocess.run(["ffmpeg", "-y", "-i", str(path), "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
                    "-ar", "48000", "-c:a", "aac", "-b:a", "192k", str(louder)],
                   capture_output=True, creationflags=NO_WINDOW)
    if louder.exists() and louder.stat().st_size > 0.5 * path.stat().st_size:
        louder.replace(path)


def record(video: dict, on_line, cancelled: threading.Event) -> float:
    """Only the narration. Returns how many seconds the video will last. The recording is
    kept, so produce() does not make it again."""
    return _engine(video, on_line, cancelled, "--voice-only")["seconds"]


def storyboard(video: dict, on_line, cancelled: threading.Event) -> list:
    """Choose the picture of every scene, before building anything. Returns the scenes."""
    return _engine(video, on_line, cancelled, "--pictures-only")["scenes"]


def produce(video: dict, on_line, cancelled: threading.Event) -> dict:
    """Run the engine on an approved script and move the result to library/<id>/.

    Returns {"file", "plan", "thumb", "scenes"}."""
    folder = video_dir(video["id"])
    result = _engine(video, on_line, cancelled)
    final = folder / "video.mp4"
    shutil.move(result["file"], final)
    thumb = folder / "thumb.jpg"
    subprocess.run(["ffmpeg", "-y", "-ss", "1", "-i", str(final), "-frames:v", "1",
                    "-vf", "scale=640:-2", str(thumb)],
                   capture_output=True, creationflags=NO_WINDOW)
    return {"file": str(final), "engine_file": Path(result["file"]).name, "plan": result["plan"],
            "thumb_custom": result.get("thumb"), "scenes": result["scenes"],
            "reserve_voice": (work_dir(video["id"]) / "narrator.txt").exists()
            and (work_dir(video["id"]) / "narrator.txt").read_text(encoding="utf-8") == "reserve"}


def _engine(video: dict, on_line, cancelled: threading.Event, *extra: str) -> dict:
    """One run of the engine. Returns what it wrote to the result file.

    on_line(text) receives each log line. Whatever is already in work_dir() is reused."""
    folder = video_dir(video["id"])
    folder.mkdir(parents=True, exist_ok=True)
    plan_file, result_file = folder / "plan.json", folder / "result.json"
    plan_file.write_text(json.dumps(video["data"]["plan"]), encoding="utf-8")
    result_file.unlink(missing_ok=True)
    script = "run_weekly.py" if video["kind"] == "long" else "run_daily.py"
    proc = subprocess.Popen(
        [python_exe(), script, "--no-upload", "--plan-file", str(plan_file),
         "--result-file", str(result_file), "--work-dir", str(work_dir(video["id"])), *extra],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", env=child_env(), creationflags=NO_WINDOW,
        start_new_session=True)

    last_output = [time.monotonic()]
    finished = threading.Event()

    def watchdog():
        while not finished.wait(1):
            if cancelled.is_set() or time.monotonic() - last_output[0] > STALL_SECONDS:
                kill_tree(proc)
                return

    threading.Thread(target=watchdog, daemon=True).start()
    lines = []
    try:
        with open(folder / "build.log", "w", encoding="utf-8") as log:
            for line in proc.stdout:
                last_output[0] = time.monotonic()
                line = redact(line.rstrip())
                lines.append(line)
                log.write(line + "\n")
                log.flush()
                on_line(line)
        proc.wait()
    finally:
        finished.set()
        kill_tree(proc)
    if cancelled.is_set():
        raise Cancelled()
    if proc.returncode != 0 or not result_file.exists():
        offline = next((ln for ln in reversed(lines) if "VoiceUnavailable: " in ln), None)
        if offline:
            raise BuildFailed(offline.split("VoiceUnavailable: ", 1)[1])
        reason = next((ln for ln in reversed(lines) if re.match(r"\w*(Error|Exception)\b", ln)),
                      lines[-1] if lines else "sem mensagem")
        raise BuildFailed(f"A montagem do vídeo falhou: {reason[:300]}")

    return json.loads(result_file.read_text(encoding="utf-8"))
