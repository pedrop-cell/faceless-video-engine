"""Weekly long-form countdown video — orchestrator.

Builds an 8-10 minute landscape countdown from little-known facts: each segment
(intro, items, outro) runs through the same engine as the daily Shorts, then the
segments are stitched with chapters, a music bed, and an auto-generated custom
thumbnail before uploading.

Usage:
  python run_weekly.py               # full run: generate + build + upload
  python run_weekly.py --no-upload   # build but don't upload
"""
import argparse
import copy
import json
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from run_daily import OUT_DIR, cleanup, engage, log, recover_orphans, write_result  # noqa: E402
from src import archive_images, assemble, captions, framing, longform_gen, scenes, tts, visuals  # noqa: E402


def _longform_config(config: dict) -> dict:
    """Derive a landscape config so the Shorts engine renders 16:9 segments."""
    lf = config.get("longform", {})
    cfg = copy.deepcopy(config)
    cfg["video"].update({
        "width": int(lf.get("width", 1920)),
        "height": int(lf.get("height", 1080)),
        "transition_seconds": 0.4,
    })
    if lf.get("font_size"):
        cfg.setdefault("captions", {})["font_size"] = int(lf["font_size"])
    return cfg


def _probe(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def _fmt_chapter(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


def _find_resumable(wanted: dict | None = None) -> Path | None:
    """Long-form work dir whose run died before its video was rendered.

    Prefers the dir with the most finished segments (least work left), then the
    newest, so an almost-done build always wins over a barely-started one.
    With a wanted plan, only a build of that same script qualifies.
    """
    candidates = []
    for plan_path in (ROOT / "work").glob("*/plan.json"):
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if wanted and any(plan.get(k) != wanted.get(k) for k in ("intro", "items", "outro")):
            continue
        if "items" in plan and not (OUT_DIR / f"long_{plan_path.parent.name}.mp4").exists():
            built = len(list(plan_path.parent.glob("*/*.mp4")))
            candidates.append((built, plan_path.parent.name, plan_path.parent))
    if not candidates:
        return None
    return max(candidates)[2]


def _record(parts: list, cfg: dict, workdir: Path) -> list:
    """The voice of each segment, from [(name, script)]: [{"dir", "words", "seconds"}]."""
    voices = [workdir / name / "voice.mp3" for name, _ in parts]
    before = []
    for voice in voices:
        voice.parent.mkdir(parents=True, exist_ok=True)
        before.append(voice.stat().st_mtime_ns if voice.exists() else 0)
    words = tts.make_voiceovers([(script, voice) for (_, script), voice in zip(parts, voices)], cfg,
                                narrator=workdir / "narrator.txt")
    out = []
    for (name, _), voice, old, spoken in zip(parts, voices, before, words):
        if voice.stat().st_mtime_ns != old:
            (voice.parent / f"{name}.mp4").unlink(missing_ok=True)  # built with another narration
        out.append({"dir": voice.parent, "words": spoken, "seconds": _probe(voice) + 0.6})  # the tail build_video leaves
    return out


def _build_segment(name: str, part: dict, hook: str | None, cfg: dict, shown: set) -> Path:
    """One segment = one mini video through the normal engine, no music."""
    seg_dir = part["dir"]
    seg_out = seg_dir / f"{name}.mp4"
    if seg_out.exists():  # resume: an earlier interrupted run already built this one
        try:
            _probe(seg_out)
            return seg_out
        except Exception:
            pass
    ass_file = seg_dir / "subs.ass"
    captions.build_ass(part["words"], cfg, ass_file, hook=hook)
    clips = visuals.fetch_clips(part["shots"], part["scenes"], cfg, seg_dir, about=part["about"],
                                article=part["article"], shown=shown)
    # sonic logo plays once, under the intro's hook — not on every segment
    assemble.build_video(clips, part["scenes"], seg_dir / "voice.mp3", ass_file, cfg, seg_dir, seg_out,
                         with_music=False, with_logo=(name == "intro"),
                         words=part["words"], hook=hook)
    return seg_out


def _signature(path: Path) -> str:
    """What must be equal in two files for them to be joined without encoding again."""
    return subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_name,width,height,pix_fmt,color_range,r_frame_rate,time_base,sample_rate,channels",
         "-of", "csv", str(path)], capture_output=True, text=True, check=True).stdout


def _stitch(segments: list, cfg: dict, workdir: Path, out: Path) -> None:
    """Join the segments. When Remotion fails on one of them ffmpeg builds it, and the two write
    different clocks: joined as they are, the video came out stretched to several times its length."""
    if len({_signature(p) for p in segments}) == 1:
        concat_list = workdir / "concat.txt"
        concat_list.write_text("".join(f"file '{p.as_posix()}'\n" for p in segments), encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(out)],
                       check=True, capture_output=True)
        if abs(_probe(out) - sum(map(_probe, segments))) < 1 + 0.1 * len(segments):
            return
    log("    segments differ, encoding them together")
    v = cfg["video"]
    same = "".join(
        f"[{i}:v]scale={v['width']}:{v['height']},setsar=1,fps={v['fps']},format=yuv420p[v{i}];"
        f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}];" for i in range(len(segments)))
    joined = "".join(f"[v{i}][a{i}]" for i in range(len(segments)))
    subprocess.run(
        ["ffmpeg", "-y", *[arg for p in segments for arg in ("-i", str(p))], "-filter_complex",
         f"{same}{joined}concat=n={len(segments)}:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-c:a", "aac", "-b:a", "192k", str(out)],
        check=True, capture_output=True)


def _concat_with_music(segments: list, cfg: dict, workdir: Path,
                       out_file: Path, music_mood: str | None) -> None:
    """Stitch segments, then lay one continuous quiet music bed under everything."""
    stitched = workdir / "stitched.mp4"
    _stitch(segments, cfg, workdir, stitched)

    music = assemble._pick_music(music_mood)
    if not music:
        stitched.replace(out_file)
        return
    vol = float(cfg["video"].get("music_volume", 0.06))
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(stitched), "-stream_loop", "-1", "-i", str(music),
         "-filter_complex",
         f"[1:a]volume={vol}[m];[0:a][m]amix=inputs=2:duration=first:"
         "dropout_transition=0:normalize=0[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
         str(out_file)],
        check=True, capture_output=True)


def _make_thumbnail(seg_dirs: list, text: str, workdir: Path) -> Path | None:
    """The first good picture of the video with the thumbnail text beside it."""
    shots = [s for d in seg_dirs for s in archive_images.load_shots(d) if s["image"].exists()]
    thumb = workdir / "thumb.jpg"
    try:
        if shots:
            image, focus = shots[0]["image"], shots[0]["focus"]
        else:  # stock footage only: a frame from before the captions went in
            clip = next((c for d in seg_dirs for c in sorted(d.glob("raw_*.mp4"))), None)
            if not clip:
                return None
            image, focus = workdir / "thumb_frame.jpg", (0.5, 0.4)
            subprocess.run(["ffmpeg", "-y", "-ss", "1", "-i", str(clip), "-frames:v", "1",
                            "-q:v", "2", str(image)], check=True, capture_output=True)
        framing.thumbnail(image, text, captions.FONT_FILE, thumb, focus)
    except Exception as e:  # a missing thumbnail never costs the video
        log(f"    thumbnail failed: {e}")
        return None
    return thumb


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument("--plan-file", default=None,
                        help="skip the AI writing step and build this prepared plan")
    parser.add_argument("--result-file", default=None,
                        help="write a JSON summary of the finished build here (used by the app)")
    parser.add_argument("--work-dir", default=None,
                        help="build here and keep the files, so a later run redoes only what is missing")
    parser.add_argument("--voice-only", action="store_true",
                        help="only record the narration and write its length to --result-file")
    parser.add_argument("--pictures-only", action="store_true",
                        help="stop after choosing the picture of each scene and list them in --result-file")
    args = parser.parse_args()

    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    cfg = _longform_config(config)
    OUT_DIR.mkdir(exist_ok=True)

    try:
        if not args.no_upload:
            recover_orphans(config)

        prepared = None
        if args.plan_file:
            prepared = json.loads(Path(args.plan_file).read_text(encoding="utf-8-sig"))
        resume_dir = None if args.work_dir else _find_resumable(prepared)
        if resume_dir:
            workdir, stamp = resume_dir, resume_dir.name
            plan = json.loads((workdir / "plan.json").read_text(encoding="utf-8-sig"))
            n = len(plan["items"])
            log(f"[LONG] 1/6 Resuming interrupted build {stamp} ({plan['theme']})")
        else:
            stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
            workdir = Path(args.work_dir) if args.work_dir else ROOT / "work" / stamp
            workdir.mkdir(parents=True, exist_ok=True)
            log("[LONG] 1/6 Generating countdown plan...")
            plan = prepared or longform_gen.generate_longform_plan(config)
            n = len(plan["items"])
            log(f"    theme: {plan['theme']} ({n} items)")
            log(f"    title: {plan['title']}")
            (workdir / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")

        log("[LONG] 2/6 Building segments...")
        # a countdown numbers its items on screen; one continuous story only names its chapters
        numbered = plan.get("format", "lista") == "lista"
        opening, ending, heading = (("Abertura", "Encerramento", "Capítulos:")
                                    if "portug" in str(config.get("language") or "").lower()
                                    else ("Intro", "Outro", "Chapters:"))
        parts = [("intro", plan["intro"], opening, plan["thumbnail_text"])]
        for i, item in enumerate(plan["items"]):
            label = f"#{n - i} {item['name']}" if numbered else item["name"]
            parts.append((f"item_{n - i}", item, label, label))
        parts.append(("outro", plan["outro"], ending, None))

        # all the voices first: they say how long the video is before any picture is fetched
        log(f"    recording {len(parts)} parts")
        voices = _record([(name, part["script"]) for name, part, *_ in parts], tts.with_rate_shift(cfg, plan), workdir)
        for (_, part, *_), voice in zip(parts, voices):
            voice.update(about=part.get("name") or plan["theme"], article=part.get("wiki", ""))
        if args.voice_only:
            Path(args.result_file).write_text(
                json.dumps({"seconds": sum(v["seconds"] for v in voices)}), encoding="utf-8")
            return 0
        log("    choosing what each scene shows")
        scenes.plan(voices, plan["title"], cfg)

        def elsewhere(voice: dict) -> set:
            return visuals.shown_in([v["dir"] for v in voices if v is not voice])

        # the opening borrows from the stories it announces, so they choose first
        for voice in voices[1:] + voices[:1]:
            visuals.pick(voice["shots"], voice["scenes"], cfg, voice["dir"], about=voice["about"],
                         article=voice["article"], shown=elsewhere(voice))
        if args.pictures_only:
            listed, cursor = [], 0.0
            for (name, *_), voice in zip(parts, voices):
                listed += visuals.timeline(voice["dir"], voice["scenes"], name, cursor)
                cursor += voice["seconds"]
            Path(args.result_file).write_text(json.dumps({"scenes": listed}), encoding="utf-8")
            return 0

        segments, chapters, shown, cursor = [], [], [], 0.0
        for (name, _, chapter_label, hook), voice in zip(parts, voices):
            seg = _build_segment(name, voice, hook, cfg, elsewhere(voice))
            chapters.append(f"{_fmt_chapter(cursor)} {chapter_label}")
            shown += visuals.timeline(voice["dir"], voice["scenes"], name, cursor)
            cursor += _probe(seg)
            segments.append(seg)
            log(f"    segment done: {chapter_label} ({_fmt_chapter(cursor)} total)")

        log("[LONG] 3/6 Stitching + music bed...")
        out_file = OUT_DIR / f"long_{stamp}.mp4"
        _concat_with_music(segments, cfg, workdir, out_file, plan.get("music_mood"))
        assemble.level(out_file)
        log(f"    saved: {out_file} ({_fmt_chapter(_probe(out_file))})")

        text = plan["description"].split(f"\n\n{heading}\n")[0].rstrip()  # a rebuild may shift them
        plan["description"] = text + f"\n\n{heading}\n" + "\n".join(chapters)
        archive_images.add_credits(plan, [workdir / name for name, *_ in parts])
        (workdir / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")

        log("[LONG] 4/6 Generating thumbnail...")
        thumb = _make_thumbnail([workdir / name for name, *_ in parts],
                                plan["thumbnail_text"], workdir)
        log(f"    thumbnail: {thumb if thumb else 'skipped'}")

        url = None
        if args.no_upload or not config.get("upload", {}).get("enabled", True):
            log("[LONG] 5/6 Upload skipped (--no-upload or disabled in config).")
        else:
            log("[LONG] 5/6 Uploading to YouTube...")
            from src import upload
            url = upload.upload_video(out_file, plan, config, is_short=False)
            log(f"    LIVE: {url}")
            engage(url, plan)
            if thumb:
                try:
                    upload.set_thumbnail(url, thumb)
                    log("    custom thumbnail set.")
                except Exception as e:
                    log(f"    thumbnail skipped (channel not phone-verified?): {e}")

        longform_gen.save_history_entry({
            "date": f"{datetime.now():%Y-%m-%d}",
            "theme": plan["theme"],
            "title": plan["title"],
            "file": out_file.name,
            "url": url,
        })
        write_result(args.result_file, out_file, plan, url, thumb, shown)
        log("[LONG] 6/6 Cleaning up...")
        cleanup(None if args.work_dir else workdir, out_file, uploaded=url is not None, config=config)
        log("Done (long-form).")
        return 0
    except Exception:
        log("[LONG] FAILED:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
