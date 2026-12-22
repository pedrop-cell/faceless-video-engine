"""The moving picture behind each scene of the narration (free sources only).

For each scene, the first of these that works:
  1. a real image from the free banks, chosen for the words being spoken (see archive_images),
     framed and slowly zoomed, when config video.archive_images is true
  2. the picture of the nearest scene, closer up
  3. an AI image, on the share of scenes set in config video.ai_image_ratio
  4. a Pexels clip of the everyday subject, only when video.archive_images is false
  5. a plain animated background, which the review sends back
Nothing generic is ever used to fill a gap: a random clip says less than the last good picture.
"""
import json
import os
import random
import subprocess
import time
from pathlib import Path

import requests

PEXELS_SEARCH = "https://api.pexels.com/videos/search"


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
        return True
    return False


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


# ---- what each scene shows, kept beside the clips so a repair can touch only some of them

def load_scenes(workdir: Path) -> list:
    """[{"kind", "query", "term", "shot"} or None, ...], one per scene."""
    path = workdir / "scenes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save_scenes(scenes: list, workdir: Path) -> None:
    (workdir / "scenes.json").write_text(json.dumps(scenes), encoding="utf-8")


def load_fixes(workdir: Path) -> dict:
    """{"rejected": [picture keys], "queries": {"scene number": new search}, "neighbour": [scenes that
    show the picture beside them, because every one found for them was turned down]}."""
    path = workdir / "fixes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"rejected": [], "queries": {}, "neighbour": []}


def redo_scene(workdir: Path, index: int, query: str = "", give_up: bool = False) -> None:
    """Have the next build look for another picture for this scene, or, when give_up, stay on the
    picture beside it instead of showing one that was turned down."""
    scenes, fixes = load_scenes(workdir), load_fixes(workdir)
    scene = scenes[index]
    if scene:
        if scene["shot"] and scene["shot"]["key"] not in fixes["rejected"]:
            fixes["rejected"].append(scene["shot"]["key"])
        fixes["queries"][str(index)] = query or scene["term"]
    elif query:  # already sent back for another reason, now with a better idea
        fixes["queries"][str(index)] = query
    if give_up:
        fixes["neighbour"].append(index)
    scenes[index] = None
    save_scenes(scenes, workdir)
    (workdir / "fixes.json").write_text(json.dumps(fixes), encoding="utf-8")


def shown_in(workdirs: list) -> set:
    """Keys of the pictures these parts of the video show."""
    return {s["shot"]["key"] for d in workdirs for s in load_scenes(d) if s and s["shot"]}


def timeline(workdir: Path, cuts: list, part: str = "", offset: float = 0.0) -> list:
    """When each scene is on screen, what it shows and what is being said meanwhile."""
    return [{"part": part, "index": i, "start": round(offset + cut["start"], 2), "end": round(offset + cut["end"], 2),
             "kind": scene["kind"], "query": scene["query"], "title": (scene["shot"] or {}).get("title", ""),
             "bank": (scene["shot"] or {}).get("bank", ""),
             "image": str(workdir / scene["shot"]["image"]) if scene["shot"] else "",
             "text": cut["text"]} for i, (scene, cut) in enumerate(zip(load_scenes(workdir), cuts))]


def pick(shots: list, cuts: list, config: dict, workdir: Path, about: str = "", article: str = "",
         shown: set = frozenset()) -> None:
    """Decide which picture each scene shows, without building anything: the editing team looks at
    them before the slow part begins. Scenes already decided stay as they are.

    shots: what each scene shows (scenes.direct). cuts: when it shows (scenes.split).
    about, article: subject of this part and its Wikipedia article, whose own pictures can stand in
    for any scene without one. shown: keys of the pictures in the other parts of the video."""
    n = len(shots)
    scenes = load_scenes(workdir)
    if len(scenes) != n:
        scenes = [None] * n
    fixes = load_fixes(workdir)
    queries = [fixes["queries"].get(str(i)) or shot["query"] for i, shot in enumerate(shots)]
    missing = [i for i in range(n) if not scenes[i]]
    wanted = [i for i in missing if i not in fixes["neighbour"]]
    kept = {i: s for i, s in enumerate(scenes) if s}
    found: list = [None] * n
    if wanted and config["video"].get("archive_images"):
        from . import archive_images
        here = {s["shot"]["key"] for s in kept.values() if s.get("shot")}
        try:
            chosen = archive_images.choose(
                [{**shots[i], "query": queries[i], "text": cuts[i]["text"],
                  "idea": str(i) in fixes["queries"]} for i in wanted],
                config, workdir, about=about, article=article,
                avoid=set(fixes["rejected"]), shown=set(shown) | here)
            for i, shot in zip(wanted, chosen):
                found[i] = shot
        except Exception as e:
            print(f"  Image banks failed: {e}")
    # pictures a scene without one can go back to: {scene: shot}
    seen = {i: s["shot"] for i, s in kept.items() if s.get("shot")}
    seen.update({i: {**s, "image": Path(s["image"]).name} for i, s in enumerate(found) if s})
    for i in missing:
        got, shot = "", seen.get(i)  # how the scene got its picture, and which
        if shot:
            got = "repetida" if shot["close"] else "arquivo"
            print(f"  {'Detail of an earlier image' if shot['close'] else 'Archive image'}: "
                  f"'{shots[i].get('subject') or queries[i]}' <- {shot['bank']}: {shot['title']}", flush=True)
        elif seen:  # stay on the picture being talked about just before: it is still the subject
            shot = {**seen[min(seen, key=lambda j: (j > i, abs(j - i)))], "close": True}
            got = "repetida"
            print(f"  Reusing an earlier image for '{queries[i]}'")
        scenes[i] = {"kind": got or "vazia", "query": queries[i], "term": shots[i].get("stock") or queries[i],
                     "shot": shot}
        (workdir / f"raw_{i}.mp4").unlink(missing_ok=True)  # it shows the picture from before
    save_scenes(scenes, workdir)


def fetch_clips(shots: list, cuts: list, config: dict, workdir: Path, about: str = "", article: str = "",
                shown: set = frozenset()) -> list:
    """Return one raw clip path per scene, each long enough for its cut plus the crossfade."""
    pick(shots, cuts, config, workdir, about, article, shown)
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    video_cfg = config["video"]
    w, h, fps = video_cfg["width"], video_cfg["height"], video_cfg["fps"]
    spare = float(video_cfg.get("transition_seconds", 0.35)) + 0.3
    used_ids: set = set()
    ai_ratio = float(video_cfg.get("ai_image_ratio", 0.5))
    scenes = load_scenes(workdir)
    paths = [workdir / f"raw_{i}.mp4" for i in range(len(shots))]
    for i, scene in enumerate(scenes):
        out, seconds = paths[i], cuts[i]["end"] - cuts[i]["start"] + spare
        if out.exists():
            continue
        shot, got = scene["shot"], ""
        if shot:
            try:
                _still_clip({**shot, "image": workdir / shot["image"]}, seconds, w, h, fps, workdir / f"still_{i}.jpg", out)
                got = scene["kind"]
            except Exception as e:
                print(f"  Image failed for '{scene['query']}': {e}")
        if not got and ai_ratio > 0 and i % max(1, round(1 / ai_ratio)) == 0:
            from . import ai_images
            img = workdir / f"ai_{i}.jpg"
            try:
                if ai_images.generate_scene_image(shots[i]["show"], w, h, img, style=video_cfg.get("ai_style")):
                    ai_images.ken_burns(img, seconds, w, h, fps, out)
                    print(f"  AI-generated visual: '{shots[i]['show']}'")
                    got = "ia"
            except Exception as e:
                print(f"  AI visual failed: {e}")
        # nobody looks at these clips before they go in, so they never stand in for a real picture
        if not got and api_key and not video_cfg.get("archive_images"):
            try:
                if _pexels_clip(scene["term"], api_key, out, seconds, used_ids, "portrait" if h > w else "landscape", h):
                    got = "banco"
            except Exception as e:
                print(f"  Pexels failed for '{scene['term']}': {e}")
        if not got:
            print(f"  Using generated background for '{scene['query']}' (last resort)")
            _gradient_clip(seconds, i, out, w, h, fps)
            got = "vazia"
        scenes[i] = {**scene, "kind": got, "shot": shot if got in ("arquivo", "repetida") else None}
    save_scenes(scenes, workdir)
    return paths
