"""Real images from free public archives (no API key): Wikimedia Commons first,
then Openverse. Built for channels about history and real events, where a real
painting, engraving, map or photo of the actual subject beats any stock clip or
generated picture.

Every function returns False on any failure, so this layer can never break a
build: the caller falls through to the next visual source.
"""
import random
import subprocess
import time
from pathlib import Path

import requests

# Wikimedia asks automated clients to identify themselves with a User-Agent.
HEADERS = {"User-Agent": "FacelessVideoEngine/1.0 (open-source video tool; python-requests)"}
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
OPENVERSE_API = "https://api.openverse.org/v1/images/"
MIN_WIDTH = 700
IMAGE_MIMES = ("image/jpeg", "image/png", "image/webp")


def _get_json(url: str, params: dict) -> dict:
    """GET with one polite retry when the API says we are going too fast (429),
    waiting what its Retry-After asks for (capped at 30 s)."""
    for attempt in range(2):
        resp = requests.get(url, headers=HEADERS, params=params, timeout=30)
        if resp.status_code == 429 and attempt == 0:
            try:
                wait = min(30.0, float(resp.headers.get("retry-after", 10)))
            except ValueError:
                wait = 10.0
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp.json()
    return {}


def _download(url: str, out_path: Path) -> bool:
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=60) as r:
            if not r.ok or not r.headers.get("content-type", "").startswith("image/"):
                return False
            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    f.write(chunk)
    except Exception:
        return False
    return _valid(out_path)


def _valid(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 15_000:
        return False
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() != ""


def _commons_candidates(query: str) -> list:
    data = _get_json(
        COMMONS_API,
        {
            "action": "query", "format": "json",
            "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
            "gsrnamespace": 6, "gsrlimit": 12,
            "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 1920,
        })
    pages = (data.get("query") or {}).get("pages") or {}
    out = []
    # keep the search ranking: the API returns it in each page's "index"
    for page in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        info = (page.get("imageinfo") or [{}])[0]
        if info.get("mime") not in IMAGE_MIMES or info.get("width", 0) < MIN_WIDTH:
            continue
        url = info.get("thumburl") or info.get("url")
        if url:
            out.append((f"commons:{page.get('pageid')}", url))
    return out


def _openverse_candidates(query: str) -> list:
    data = _get_json(OPENVERSE_API, {"q": query, "page_size": 12, "mature": "false"})
    out = []
    for item in data.get("results", []):
        if (item.get("width") or 0) < MIN_WIDTH:
            continue
        if item.get("url"):
            out.append((f"openverse:{item.get('id')}", item["url"]))
    return out


def fetch_image(query: str, out_path: Path, used: set) -> bool:
    """Save the best unused archive image for the query. Tries the top results
    in rank order (with a little shuffle among the top 3 so reruns vary)."""
    for source in (_commons_candidates, _openverse_candidates):
        try:
            cands = [c for c in source(query) if c[0] not in used]
        except Exception as e:
            print(f"    {source.__name__.strip('_').split('_')[0]} search failed for '{query}': {e}")
            continue
        head, tail = cands[:3], cands[3:]
        random.shuffle(head)
        for key, url in (head + tail)[:6]:
            if _download(url, out_path):
                used.add(key)
                return True
    return False


def fit_to_frame(image: Path, w: int, h: int, out_path: Path) -> None:
    """Fit any image into a w x h frame without stretching or cropping the subject:
    the whole picture sits centred over a blurred, darkened copy of itself. This
    keeps a landscape painting readable inside a vertical Short."""
    vf = (
        f"split[a][b];"
        f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
        f"boxblur=30:3,eq=brightness=-0.12[bg];"
        f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuvj420p"
    )
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(image), "-filter_complex", vf, "-frames:v", "1",
         "-q:v", "2", str(out_path)],
        check=True, capture_output=True)
