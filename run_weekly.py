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
from src import archive_images, assemble, captions, framing, longform_gen, tts, visuals  # noqa: E402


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


def _build_segment(name: str, script: str, terms: list, hook: str | None,
                   cfg: dict, workdir: Path, scene_prompts: list | None = None,
                   archive_queries: list | None = None) -> Path:
    """One countdown segment = one mini video through the normal engine, no music."""
    seg_dir = workdir / name
    seg_dir.mkdir(parents=True, exist_ok=True)
    done = seg_dir / f"{name}.mp4"
    if done.exists():  # resume: an earlier interrupted run already built this one
        try:
            _probe(done)
            return done
        except Exception:
            pass
    voice = seg_dir / "voice.mp3"
    words = tts.make_voiceover(script, cfg, voice, narrator=workdir / "narrator.txt")
    duration = words[-1]["end"]
    ass_file = seg_dir / "subs.ass"
    captions.build_ass(words, cfg, ass_file, hook=hook)
    # Shorts-style pacing: a fresh clip roughly every 9-10 seconds, never a long
    # static shot. Terms repeat if needed; used_ids in visuals prevents dupes.
    n_clips = max(1, round(duration / float(cfg["video"].get("seconds_per_clip", 9.5))))
    briefs = visuals.scene_prompt_list(terms, scene_prompts)
    archive = visuals.scene_prompt_list(terms, archive_queries)
    terms = (list(terms) * ((n_clips // max(1, len(terms))) + 1))[:n_clips] if terms else []
    if briefs:  # cycled with the same formula so brief i still narrates clip i
        briefs = (briefs * ((n_clips // max(1, len(briefs))) + 1))[:n_clips]
    if archive:  # same cycling, so query i still matches clip i
        archive = (archive * ((n_clips // max(1, len(archive))) + 1))[:n_clips]
    td = float(cfg["video"]["transition_seconds"])
    per_clip = (duration + 0.6 + (n_clips - 1) * td) / n_clips + 0.3
    clips = visuals.fetch_clips(terms[:n_clips], per_clip, cfg, seg_dir, ai_prompts=briefs,
                                archive_queries=archive, script=script)
    seg_out = seg_dir / f"{name}.mp4"
    # sonic logo plays once, under the intro's hook — not on every segment
    assemble.build_video(clips, voice, ass_file, cfg, seg_dir, seg_out,
                         with_music=False, with_logo=(name == "intro"),
                         words=words, hook=hook)
    return seg_out


def _concat_with_music(segments: list, cfg: dict, workdir: Path,
                       out_file: Path, music_mood: str | None) -> None:
    """Stitch segments, then lay one continuous quiet music bed under everything."""
    concat_list = workdir / "concat.txt"
    concat_list.write_text(
        "".join(f"file '{p.as_posix()}'\n" for p in segments), encoding="utf-8")
    stitched = workdir / "stitched.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
         "-c", "copy", str(stitched)],
        check=True, capture_output=True)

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
        segments, chapters, scenes, cursor = [], [], [], 0.0
        parts = [("intro", plan["intro"], "Intro", plan["thumbnail_text"])]
        for i, item in enumerate(plan["items"]):
            rank = n - i
            parts.append((f"item_{rank}", item, f"#{rank} {item['name']}",
                          f"#{rank} {item['name']}"))
        parts.append(("outro", plan["outro"], "Outro", None))

        for name, part, chapter_label, hook in parts:
            seg = _build_segment(name, part["script"], part.get("search_terms", []),
                                 hook, cfg, workdir,
                                 scene_prompts=part.get("scene_prompts"),
                                 archive_queries=part.get("archive_queries"))
            chapters.append(f"{_fmt_chapter(cursor)} {chapter_label}")
            words = json.loads((workdir / name / "words.json").read_text(encoding="utf-8"))["words"]
            scenes += visuals.timeline(workdir / name, words, _probe(seg),
                                       float(cfg["video"]["transition_seconds"]), name, cursor)
            cursor += _probe(seg)
            segments.append(seg)
            log(f"    segment done: {chapter_label} ({_fmt_chapter(cursor)} total)")

        log("[LONG] 3/6 Stitching + music bed...")
        out_file = OUT_DIR / f"long_{stamp}.mp4"
        _concat_with_music(segments, cfg, workdir, out_file, plan.get("music_mood"))
        log(f"    saved: {out_file} ({_fmt_chapter(_probe(out_file))})")

        text = plan["description"].split("\n\nChapters:\n")[0].rstrip()  # a rebuild may shift them
        plan["description"] = text + "\n\nChapters:\n" + "\n".join(chapters)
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
        write_result(args.result_file, out_file, plan, url, thumb, scenes)
        log("[LONG] 6/6 Cleaning up...")
        cleanup(None if args.work_dir else workdir, out_file, uploaded=url is not None, config=config)
        log("Done (long-form).")
        return 0
    except Exception:
        log("[LONG] FAILED:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
