"""Background clips: archive images, AI-generated scenes and Pexels stock (free).

Per search term, even slots get an AI-generated image animated with Ken Burns
motion (unique visuals no other channel has); odd slots and every AI failure
use the stock chain — a plain generated background is a last resort only:
  0. real image from the free banks (see archive_images), chosen for the scene and
     framed -> Ken Burns clip, when config video.archive_images is true and the
     plan has archive queries
  1. AI image -> Ken Burns clip (even slots, config video.ai_image_ratio)
  2. Pexels: the exact term (with network retries)
  3. Pexels: the term's first word (broader search)
  4. generic niche terms from config (video.fallback_search_terms)
  5. a random clip from the local b-roll cache (every download is saved there)
  6. an image already used in this video, re-animated with a different motion
  7. generated animated gradient
"""
import json
import os
import random
import shutil
import subprocess
import time
from pathlib import Path

import requests

PEXELS_SEARCH = "https://api.pexels.com/videos/search"
BROLL_CACHE = Path(__file__).resolve().parent.parent / "assets" / "broll"


def _pexels_clip(query: str, api_key: str, out_path: Path, min_seconds: float,
                 used_ids: set, orientation: str = "portrait",
                 target_height: int = 1920) -> bool:
    resp = None
    for attempt in range(3):  # ride out transient DNS/network blips
        try:
            resp = requests.get(
                PEXELS_SEARCH,
                headers={"Authorization": api_key},
                params={"query": query, "orientation": orientation, "per_page": 15},
                timeout=60,
            )
            break
        except requests.exceptions.ConnectionError:
            if attempt == 2:
                raise
            time.sleep(8)
    resp.raise_for_status()
    videos = resp.json().get("videos", [])
    random.shuffle(videos)
    for video in videos:
        if video.get("id") in used_ids:
            continue
        if video.get("duration", 0) < min_seconds:
            continue
        files = [f for f in video.get("video_files", []) if f.get("height") and f["height"] >= 1080]
        if not files:
            continue
        # closest to the canvas height: sharp without huge downloads
        files.sort(key=lambda f: abs(f["height"] - target_height))
        url = files[0]["link"]
        used_ids.add(video.get("id"))
        with requests.get(url, stream=True, timeout=180) as dl:
            dl.raise_for_status()
            with open(out_path, "wb") as f:
                for chunk in dl.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
        try:  # grow the local b-roll cache for days when the API is unreachable
            BROLL_CACHE.mkdir(parents=True, exist_ok=True)
            cached = BROLL_CACHE / f"pexels_{video.get('id')}.mp4"
            if not cached.exists():
                shutil.copyfile(out_path, cached)
        except OSError:
            pass
        return True
    return False


def _cache_clip(out_path: Path, used_cache: set) -> bool:
    clips = [p for p in sorted(BROLL_CACHE.glob("*.mp4")) if p.name not in used_cache]
    if not clips:
        return False
    pick = random.choice(clips)
    used_cache.add(pick.name)
    shutil.copyfile(pick, out_path)
    return True


def _gradient_clip(seconds: float, index: int, out_path: Path, width: int, height: int, fps: int) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"gradients=s={width}x{height}:d={seconds:.2f}:speed=0.05:seed={index * 7 + 1}",
            "-r", str(fps), "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
            str(out_path),
        ],
        check=True, capture_output=True,
    )


def _still_clip(shot: dict, seconds: float, w: int, h: int, fps: int, still: Path, out: Path) -> None:
    from . import ai_images, framing
    point = framing.compose(shot["image"], w, h, still, focus=shot["focus"],
                            vertical_ok=shot["vertical"], close=shot["close"])
    ai_images.ken_burns(still, seconds, w, h, fps, out, focus=point)


def scene_prompt_list(terms: list, prompts) -> list | None:
    """The plan's per-scene illustration briefs, but only if they line up 1:1
    with the search terms — anything else (missing, wrong length, junk entries)
    means the AI slots fall back to the search term, exactly as before briefs
    existed."""
    if isinstance(prompts, list) and len(prompts) == len(terms) \
            and all(isinstance(p, str) and p.strip() for p in prompts):
        return [p.strip() for p in prompts]
    return None


def cycle(items, n: int) -> list | None:
    """Repeat a per-scene list to exactly n entries (None stays None)."""
    if not items:
        return None
    return (list(items) * (n // len(items) + 1))[:n]


# ---- what each scene shows, kept beside the clips so a repair can touch only some of them

def load_scenes(workdir: Path) -> list:
    """[{"kind", "query", "term", "shot"} or None, ...], one per scene."""
    path = workdir / "scenes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save_scenes(scenes: list, workdir: Path) -> None:
    (workdir / "scenes.json").write_text(json.dumps(scenes), encoding="utf-8")


def load_fixes(workdir: Path) -> dict:
    """{"rejected": [picture keys], "queries": {"scene number": new search}}."""
    path = workdir / "fixes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"rejected": [], "queries": {}}


def redo_scene(workdir: Path, index: int, query: str = "") -> None:
    """Have the next build look for another picture for this scene."""
    scenes, fixes = load_scenes(workdir), load_fixes(workdir)
    scene = scenes[index]
    if scene:
        if scene["shot"] and scene["shot"]["key"] not in fixes["rejected"]:
            fixes["rejected"].append(scene["shot"]["key"])
        fixes["queries"][str(index)] = query or scene["term"]
    elif query:  # already sent back for another reason, now with a better idea
        fixes["queries"][str(index)] = query
    scenes[index] = None
    save_scenes(scenes, workdir)
    (workdir / "fixes.json").write_text(json.dumps(fixes), encoding="utf-8")


def timeline(workdir: Path, words: list, seconds: float, transition: float,
             part: str = "", offset: float = 0.0) -> list:
    """When each scene is on screen and what is being said meanwhile."""
    scenes = load_scenes(workdir)
    step = (seconds - transition) / max(1, len(scenes))
    out = []
    for i, scene in enumerate(scenes):
        start, end = i * step, (i + 1) * step
        out.append({"part": part, "index": i, "start": round(offset + start, 2), "end": round(offset + end, 2),
                    "kind": scene["kind"], "query": scene["query"],
                    "title": (scene["shot"] or {}).get("title", ""),
                    "text": " ".join(w["word"] for w in words if start <= w["start"] < end)})
    return out


def fetch_clips(search_terms: list, seconds_each: float, config: dict, workdir: Path,
                ai_prompts: list | None = None,
                archive_queries: list | None = None, script: str = "") -> list:
    """Return a list of raw clip paths, one per search term (order preserved).

    ai_prompts: optional per-scene illustration briefs (same order as
    search_terms). AI slots render the brief — a full description of what the
    picture must show to carry the narration's meaning — while Pexels keeps
    the short search term, which is all a stock library can match.

    archive_queries: optional per-scene image searches (same order) naming what
    must be on screen; used only when config video.archive_images is true.

    script: the narration, so the picture editor knows what each image must match."""
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    video_cfg = config["video"]
    orientation = "portrait" if video_cfg["height"] > video_cfg["width"] else "landscape"
    fallback_terms = list(video_cfg.get("fallback_search_terms", []))
    random.shuffle(fallback_terms)
    paths = []
    used_ids: set = set()
    used_cache: set = set()
    ai_ratio = float(video_cfg.get("ai_image_ratio", 0.5))
    use_archive = bool(video_cfg.get("archive_images")) and bool(archive_queries)
    w, h, fps = video_cfg["width"], video_cfg["height"], video_cfg["fps"]
    # a build that goes back for repairs keeps every scene nobody complained about
    n = len(search_terms)
    scenes = load_scenes(workdir)
    if len(scenes) != n:
        scenes = [None] * n
    fixes = load_fixes(workdir)
    queries = cycle(archive_queries, n) if use_archive else [""] * n
    queries = [fixes["queries"].get(str(i)) or str(q).strip() for i, q in enumerate(queries)]
    missing = [i for i in range(n) if not scenes[i] or not (workdir / f"raw_{i}.mp4").exists()]
    kept = [s for i, s in enumerate(scenes) if i not in missing]
    shots: list = [None] * n
    if use_archive and missing:
        from . import archive_images
        try:
            chosen = archive_images.choose(
                [{"query": queries[i], "stock": fixes["queries"].get(str(i)) or search_terms[i],
                  "brief": ai_prompts[i] if ai_prompts and i < len(ai_prompts) else ""} for i in missing],
                script, config, workdir,
                avoid=set(fixes["rejected"]) | {s["shot"]["key"] for s in kept if s.get("shot")})
            for i, shot in zip(missing, chosen):
                shots[i] = shot
        except Exception as e:
            print(f"  Image banks failed: {e}")
    # pictures a scene without one can revisit
    seen: list = [{**s["shot"], "image": workdir / s["shot"]["image"]} for s in kept if s.get("shot")]
    seen += [s for s in shots if s]
    for i, term in enumerate(search_terms):
        out = workdir / f"raw_{i}.mp4"
        paths.append(out)
        if i not in missing:
            continue
        got = ""  # how the scene got its picture
        shown = None
        if shots[i]:
            shot = shots[i]
            try:
                _still_clip(shot, seconds_each, w, h, fps, workdir / f"still_{i}.jpg", out)
                got = "repetida" if shot["close"] else "arquivo"
                shown = shot
                if shot["close"]:
                    print(f"  Reusing an earlier image, now a detail: '{shot['title']}'")
                else:
                    print(f"  Archive image: '{queries[i]}' <- {shot['bank']}: {shot['title']}")
            except Exception as e:
                print(f"  Archive image failed for '{term}': {e}")
        if not got and ai_ratio > 0 and i % max(1, round(1 / ai_ratio)) == 0:
            from . import ai_images
            img = workdir / f"ai_{i}.jpg"
            brief = ai_prompts[i] if ai_prompts and i < len(ai_prompts) else term
            try:
                if ai_images.generate_scene_image(brief, video_cfg["width"],
                                                  video_cfg["height"], img,
                                                  style=video_cfg.get("ai_style")):
                    ai_images.ken_burns(img, seconds_each, video_cfg["width"],
                                        video_cfg["height"], video_cfg["fps"], out)
                    print(f"  AI-generated visual: '{brief}'")
                    seen.append({"image": img, "focus": (0.5, 0.45), "vertical": True,
                                 "title": brief})
                    got = "ia"
            except Exception as e:
                print(f"  AI visual failed for '{term}', using stock: {e}")
        if not got and api_key:
            queries = [term, term.split()[0]] + fallback_terms
            for query in queries:
                try:
                    if _pexels_clip(query, api_key, out, seconds_each, used_ids,
                                    orientation, video_cfg["height"]):
                        got = "banco"
                except Exception as e:
                    print(f"  Pexels failed for '{query}': {e}")
                if got:
                    break
        if not got and _cache_clip(out, used_cache):
            print(f"  Using cached b-roll for '{term}'")
            got = "banco"
        if not got and seen:
            try:  # a closer look at a real picture beats a blank screen
                shot = seen[i % len(seen)]
                _still_clip({**shot, "close": True}, seconds_each, w, h, fps,
                            workdir / f"still_{i}.jpg", out)
                print(f"  Reusing an earlier image for '{term}'")
                got, shown = "repetida", shot if shot.get("key") else None
            except Exception as e:
                print(f"  Reuse failed for '{term}': {e}")
        if not got:
            print(f"  Using generated background for '{term}' (last resort)")
            _gradient_clip(seconds_each, i, out, video_cfg["width"], video_cfg["height"], video_cfg["fps"])
            got = "vazia"
        scenes[i] = {"kind": got, "query": queries[i] or term, "term": term,
                     "shot": {**shown, "image": Path(shown["image"]).name} if shown else None}
    save_scenes(scenes, workdir)
    return paths
