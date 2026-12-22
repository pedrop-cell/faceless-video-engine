"""Real images from free banks: photos of today, historical photos and artworks.

Banks (no key unless noted): Wikipedia article images, Wikimedia Commons, The Met,
Cleveland Museum of Art, Library of Congress, Openverse and, with a free key, Pixabay.
Only pictures whose licence allows commercial use and editing are considered, and the
ones that ask for credit are collected so the description can name them.

How a scene gets its picture:
  1. every bank is searched for the scene's query (stock banks for its everyday subject)
  2. a vision model looks at the options and ranks the ones that really show the subject,
     saying where the subject is, so a crop never cuts it off
  3. without the model, title words decide
Any failure just means fewer options: this layer can never break a build.
"""
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path

import requests

# Wikimedia asks automated clients to identify themselves with a User-Agent.
HEADERS = {"User-Agent": "FacelessVideoEngine/1.0 (open-source video tool; python-requests)"}
MIN_SIDE = 600
OPTIONS_PER_QUERY = 8
PUBLIC_DOMAIN_BEFORE = 95  # years: older US publications are public domain

REST = 120  # seconds a bank is left alone after refusing us
PATIENCE = 120  # seconds one build may spend waiting for the same bank
WIKI_GAP = 0.6  # seconds between two requests to Wikimedia

_waited: dict = {}  # bank -> seconds spent waiting for it so far
_down: dict = {}  # bank -> when it may be asked again
_loc_lock, _loc_last = threading.Lock(), [0.0]
_wiki_lock, _wiki_last = threading.Lock(), [0.0]


class Refused(RuntimeError):
    """The bank is limiting us."""


def _wait_turn(bank: str) -> None:
    """Wikimedia blocks bursts from people without an account: one request at a time."""
    if bank not in ("Wikipedia", "Wikimedia Commons"):
        return
    with _wiki_lock:
        time.sleep(max(0.0, WIKI_GAP - (time.monotonic() - _wiki_last[0])))
        _wiki_last[0] = time.monotonic()


def _get_json(bank: str, url: str, params: dict, headers: dict | None = None,
              again: bool = True) -> dict:
    """GET with polite retries when asked to slow down; then the bank rests for a while."""
    if _down.get(bank, 0) > time.monotonic():
        raise Refused(f"{bank} is resting")
    for attempt in range(3):
        _wait_turn(bank)
        resp = requests.get(url, headers={**HEADERS, **(headers or {})}, params=params, timeout=30)
        if resp.status_code != 429 or attempt == 2:
            break
        wait = resp.headers.get("retry-after", "")
        if wait.isdigit() and int(wait) > 60:
            break  # hours, not seconds: no point in waiting
        pause = int(wait) if wait.isdigit() else 8 * (attempt + 1)
        if _waited.get(bank, 0) + pause > PATIENCE:
            break
        _waited[bank] = _waited.get(bank, 0) + pause
        time.sleep(pause)
    if resp.status_code in (403, 429):
        _down[bank] = time.monotonic() + REST
        raise Refused(f"{bank}: HTTP {resp.status_code}")
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):  # Wikimedia reports errors with HTTP 200, "too busy" the most common
        if again:
            time.sleep(3)
            return _get_json(bank, url, params, headers, again=False)
        raise RuntimeError(f"{bank}: {str(data['error'])[:120]}")
    return data


def _option(bank: str, key, title: str, url: str, thumb: str, credit: str = "", licence: str = "") -> dict:
    return {"key": f"{bank}:{key}", "bank": bank, "title": re.sub(r"\s+", " ", title or "").strip()[:160],
            "url": url, "thumb": thumb or url, "credit": credit, "licence": licence}


# ------------------------------------------------------------------ the banks

def _on_topic(query: str, options: list) -> list:
    """Museum searches read whole records, so half the answers only mention the words in
    passing. Keep the ones whose title has at least one of them."""
    words = {w[:5] for w in re.findall(r"\w{4,}", query.lower())}
    return [o for o in options if words & {w[:5] for w in re.findall(r"\w{4,}", o["title"].lower())}]


def _plain(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html or ""))).strip()


COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_INFO = {"prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1920,
                "iiextmetadatafilter": "LicenseShortName|Artist"}


def _commons_options(data: dict) -> list:
    out = []
    pages = ((data.get("query") or {}).get("pages") or {}).values()
    for page in sorted(pages, key=lambda p: p.get("index", 99)):  # keep the search ranking
        info = (page.get("imageinfo") or [{}])[0]
        if info.get("mime") not in ("image/jpeg", "image/png", "image/webp") \
                or min(info.get("width", 0), info.get("height", 0)) < MIN_SIDE:
            continue
        meta = info.get("extmetadata") or {}
        if not (meta.get("LicenseShortName") or {}).get("value"):
            continue  # no licence, no way to know if the picture may be used
        url = info.get("thumburl") or info["url"]
        title = re.sub(r"^File:|\.\w{3,4}$", "", page.get("title", "")).replace("_", " ")
        out.append(_option("Wikimedia Commons", page.get("pageid"), title, url,
                           re.sub(r"/\d+px-", "/330px-", url),
                           _plain((meta.get("Artist") or {}).get("value", ""))[:80],
                           (meta.get("LicenseShortName") or {}).get("value", "")))
    return out


def commons(query: str, limit: int = 6) -> list:
    return _commons_options(_get_json("Wikimedia Commons", COMMONS_API, {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": 6, "gsrlimit": limit * 2, **COMMONS_INFO}))[:limit]


def wikipedia(query: str, limit: int = 2) -> list:
    """The picture editors chose to lead the article: usually THE image of the subject."""
    data = _get_json("Wikipedia", "https://en.wikipedia.org/w/api.php", {
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query,
        "gsrlimit": limit, "prop": "pageimages", "piprop": "name", "pilicense": "free"})
    names = [p["pageimage"] for p in ((data.get("query") or {}).get("pages") or {}).values()
             if p.get("pageimage")]
    if not names:
        return []
    return _commons_options(_get_json("Wikimedia Commons", COMMONS_API, {
        "action": "query", "format": "json", "titles": "|".join(f"File:{n}" for n in names), **COMMONS_INFO}))


def article_images(title: str, limit: int = 10) -> list:
    """The pictures inside the English Wikipedia article of a subject: chosen by people who
    know it, so they fit the story when a search does not."""
    if not title:
        return []
    data = _get_json("Wikipedia", "https://en.wikipedia.org/w/api.php", {
        "action": "query", "format": "json", "generator": "images", "gimlimit": 50, "titles": title,
        "redirects": 1, **COMMONS_INFO})
    small = re.compile(r"\b(icon|logo|flag|coat of arms|symbol|map marker|signature)\b", re.IGNORECASE)
    return [o for o in _commons_options(data) if not small.search(o["title"])][:limit]


def met(query: str, limit: int = 3) -> list:
    base = "https://collectionapi.metmuseum.org/public/collection"
    found = _get_json("The Met", f"{base}/v1.1/search", {
        "q": query, "hasImages": "true", "isPublicDomain": "true", "limit": limit})
    out = []
    for object_id in (found.get("objectIDs") or [])[:limit]:
        try:
            item = _get_json("The Met", f"{base}/v1/objects/{object_id}", {})
        except requests.RequestException:  # the index lists objects that no longer exist
            continue
        if item.get("isPublicDomain") and item.get("primaryImage"):
            title = f"{item.get('title', '')}, {item.get('artistDisplayName', '')} {item.get('objectDate', '')}"
            out.append(_option("The Met", object_id, title, item["primaryImage"],
                               item.get("primaryImageSmall", ""), "", "CC0"))
    return _on_topic(query, out)


def cleveland(query: str, limit: int = 3) -> list:
    data = _get_json("Cleveland Museum of Art", "https://openaccess-api.clevelandart.org/api/artworks/", {
        "q": query, "has_image": 1, "cc0": "", "limit": limit})
    out = []
    for item in data.get("data") or []:
        images = item.get("images") or {}
        full = (images.get("print") or images.get("web") or {}).get("url")
        if full and item.get("share_license_status") == "CC0":
            out.append(_option("Cleveland Museum of Art", item["id"],
                               f"{item.get('title', '')}, {item.get('creation_date', '')}", full,
                               (images.get("web") or {}).get("url", ""), "", "CC0"))
    return _on_topic(query, out)


def library_of_congress(query: str, limit: int = 3) -> list:
    with _loc_lock:  # over 20 requests a minute the Library blocks us for an hour
        time.sleep(max(0.0, 3.5 - (time.monotonic() - _loc_last[0])))
        _loc_last[0] = time.monotonic()
        data = _get_json("Library of Congress", "https://www.loc.gov/photos/", {
            "q": query, "fo": "json", "c": 15, "at": "results"})
    out = []
    for item in data.get("results") or []:
        rights = str((item.get("item") or {}).get("rights_advisory") or "").lower()
        year = re.match(r"\d{4}", str(item.get("date") or ""))
        old = year and int(year.group()) < time.localtime().tm_year - PUBLIC_DOMAIN_BEFORE
        if item.get("access_restricted") or not (old or "no known restrictions" in rights):
            continue
        sizes = []
        for url in item.get("image_url") or []:
            size = re.search(r"#h=(\d+)&w=(\d+)", url)
            if size:
                sizes.append((min(int(size.group(1)), int(size.group(2))), url.split("#")[0]))
        sizes.sort()
        good = [s for s in sizes if MIN_SIDE <= s[0] <= 3500]
        if good:
            small = next((u for side, u in sizes if side >= 180), good[0][1])
            title = item.get("title")
            out.append(_option("Library of Congress", item.get("id"), str(title), good[-1][1], small,
                               "", "domínio público"))
    return _on_topic(query, out)[:limit]


def openverse(query: str, limit: int = 4) -> list:
    data = _get_json("Openverse", "https://api.openverse.org/v1/images/", {
        "q": query, "page_size": limit * 2, "mature": "false",
        "license_type": "commercial,modification"})  # the channel is monetised and edits the picture
    out = []
    for item in data.get("results") or []:
        if min(item.get("width") or 0, item.get("height") or 0) < MIN_SIDE or not item.get("url"):
            continue
        licence = f"{item.get('license', '')} {item.get('license_version') or ''}".strip().upper()
        if licence.startswith(("BY", "SA")):
            licence = f"CC {licence}"
        out.append(_option("Openverse", item.get("id"), item.get("title") or "", item["url"],
                           item.get("thumbnail") or "", (item.get("creator") or "")[:80], licence))
    return out[:limit]


def pixabay(query: str, limit: int = 4) -> list:
    key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not key:
        return []
    try:
        data = _get_json("Pixabay", "https://pixabay.com/api/", {
            "key": key, "q": query[:100], "per_page": 10, "safesearch": "true",
            "min_width": MIN_SIDE, "min_height": MIN_SIDE})
    except requests.RequestException as e:  # its error text carries the key in the URL
        raise RuntimeError(f"Pixabay: {type(e).__name__}") from None
    return [_option("Pixabay", h["id"], h.get("tags", ""), h["largeImageURL"], h.get("webformatURL", ""),
                    "", "Pixabay") for h in (data.get("hits") or [])[:limit]]


# best first: when options are cut to fit, the last banks lose
BANKS = [wikipedia, pixabay, commons, openverse, met, library_of_congress, cleveland]


def search(query: str, stock: str = "") -> list:
    """Options from every bank, interleaved so no single bank crowds out the others.

    stock: the everyday subject of the scene. A stock library knows "crowded street
    market" but not the name of an event."""
    def ask(bank):
        try:
            return bank(stock or query if bank is pixabay else query)
        except Refused:
            return []
        except Exception as e:
            print(f"    {bank.__name__} failed for '{query}': {str(e)[:120]}")
            return []
    with ThreadPoolExecutor(len(BANKS)) as pool:
        columns = list(pool.map(ask, BANKS))
    out, seen = [], set()
    for row in range(max(map(len, columns), default=0)):
        for column in columns:
            if row < len(column) and column[row]["key"] not in seen:
                seen.add(column[row]["key"])
                out.append(column[row])
    return out


# ------------------------------------------------------------------ choosing

PICK_PROMPT = """You are the picture editor of a YouTube channel that tells true stories. Pick the image
for each moment of the narration.

This part of the video is about: {about}

Each group below is one thing to show: what must be on screen, and the exact words spoken meanwhile
(in the channel's language). For each group, look at its images and rank, best first, ONLY the ones that
deserve to be on screen (up to {keep}). The test: a viewer hearing those words and seeing that image
feels it shows exactly what is being said.
- Best: the actual person, place, event or object, in a photo of today or of the time, a painting or
  an engraving. The image titles help to tell who or what it is.
- Good: a picture whose main subject is clearly what those words talk about.
- Not good enough: a picture that would fit a hundred other videos (a random street, a landscape, a
  person looking away, a book), one that only shares a word with the search, the right theme in the
  wrong century or country, a different person with a similar name.
- Only show modern clothes or objects when the words are about today.
- Prefer strong, sharp pictures with one clear subject, readable on a phone. Reject blurry scans,
  pages of text, book covers, logos, diagrams, unreadable maps, colour charts, watermarks and collages,
  unless that very object is the subject.
An empty ranking is better than a generic or unrelated picture. When a group has none, propose in "retry" a
different, more findable English search for the same words (a concrete person, place, object, 2-4 words).
{pool}
For each chosen image give "focus": the centre of the main subject as [x, y], from 0 to 1, measured
from the top left; and "vertical": true if a tall 9:16 crop around that point still tells the story.

Groups:
{groups}

Return ONLY valid JSON:
{{"groups": [{{"group": 1, "ranking": [{{"image": "1A", "focus": [0.5, 0.4], "vertical": true}}], "retry": ""}}]}}"""

POOL_NOTE = """
The images whose label starts with P come from the encyclopedia article of this part. Any group may use them
when they fit its words. Also return a group 0 ranking the P images that show the subject of this part
well enough to appear at any moment of it."""


def _download(url: str, out: Path, retry: bool = True) -> bool:
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=60) as r:
            if r.status_code == 429 and retry:
                time.sleep(4)
                return _download(url, out, retry=False)
            if not r.ok or not r.headers.get("content-type", "").startswith("image/"):
                return False
            with open(out, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    f.write(chunk)
        return True
    except (requests.RequestException, OSError):
        return False


def _make_thumb(option: dict, out: Path) -> Path | None:
    from PIL import Image
    raw = out.with_suffix(".raw")
    try:
        if not _download(option["thumb"], raw) and not _download(option["url"], raw):
            return None
        with Image.open(raw) as im:
            im = im.convert("RGB")
            im.thumbnail((384, 384))
            im.save(out, quality=80)
        return out
    except Exception:  # not an image, truncated, absurdly large
        return None
    finally:
        raw.unlink(missing_ok=True)


def _point(value) -> tuple:
    try:
        x, y = (min(1.0, max(0.0, float(v))) for v in value)
        return x, y
    except (TypeError, ValueError):
        return 0.5, 0.4


def _by_title(query: str, options: list, keep: int) -> list:
    """No model available: trust only titles that have most of the words searched."""
    wanted = {w[:6] for w in re.findall(r"\w+", query.lower()) if len(w) > 3}
    scored = []
    for position, option in enumerate(options):
        shared = len(wanted & {w[:6] for w in re.findall(r"\w+", option["title"].lower())})
        if shared and shared >= 0.6 * len(wanted):
            scored.append((-shared, position, option))
    return [{**o, "focus": (0.5, 0.4), "vertical": False} for *_, o in sorted(scored, key=lambda s: s[:2])[:keep]]


def _rank(groups: list, about: str, keep: int, config: dict, workdir: Path, pool: list) -> tuple[list, list, list]:
    """groups: [(scene, options)], pool: options any scene may use
    -> (ranking per group, retry query per group, ranking of the pool)."""
    from . import llm
    jobs = [("P", i, option) for i, option in enumerate(pool)]
    jobs += [(g, i, option) for g, (_, options) in enumerate(groups) for i, option in enumerate(options)]
    with ThreadPoolExecutor(4) as workers:
        thumbs = list(workers.map(lambda j: _make_thumb(j[2], workdir / f"opt_{j[0]}_{j[1]}.jpg"), jobs))
    labels, images = {}, []
    for (g, i, option), thumb in zip(jobs, thumbs):
        if thumb:
            label = f"P{i + 1}" if g == "P" else f"{g + 1}{chr(65 + i)}"
            labels[label] = (g, option)
            images.append((f"Image {label}: {option['title'][:90]}", thumb))
    rankings, retries, general = [[] for _ in groups], ["" for _ in groups], []
    try:
        if not images:
            return rankings, retries, general
        answer = llm.generate_json(PICK_PROMPT.format(
            about=about or "(see the groups)", keep=keep, pool=POOL_NOTE if pool else "",
            groups="\n".join(f"Group {g + 1}: must show: {scene.get('show') or scene['query']}. "
                             f"Searched '{scene['query']}'. Words: \"{scene.get('text', '')}\""
                             for g, (scene, _) in enumerate(groups))),
            config, images=images)
        for row in answer.get("groups") or []:
            g = int(row.get("group", -1)) - 1
            if not -1 <= g < len(groups):
                continue
            if g >= 0:
                retries[g] = str(row.get("retry") or "").strip()[:80]
            ranking = general if g == -1 else rankings[g]
            for pick in row.get("ranking") or []:
                owner, option = labels.get(str(pick.get("image")), (None, None))
                if owner is not None and owner in (g, "P") and all(option["key"] != r["key"] for r in ranking):
                    ranking.append({**option, "focus": _point(pick.get("focus")),
                                    "vertical": pick.get("vertical") is True})
    except Exception as e:
        print(f"    picture editor unavailable, choosing by title: {str(e)[:120]}")
        rankings = [_by_title(scene["query"], options + pool, keep) for scene, options in groups]
        # nobody could look at them, but they are the article's own pictures
        general = [{**o, "focus": (0.5, 0.4), "vertical": False} for o in pool]
    finally:
        for thumb in thumbs:
            if thumb:
                thumb.unlink(missing_ok=True)
    return rankings, retries, general


GROUPS_PER_CALL = 8  # more pictures than this in one request and the model starts to mix them up


def choose(scenes: list, config: dict, workdir: Path, about: str = "", article: str = "",
           avoid: set = frozenset()) -> list:
    """One shot (or None) per scene: {"image": Path, "focus", "vertical", "close", option fields}.

    scenes: [{"query", "stock", "show", "text"}] in order. Scenes sharing a query get different
    pictures while there are any, then a close-up of one already shown, the way
    documentaries revisit a painting.
    article: Wikipedia article (English) this part is about.
    avoid: keys of pictures already on screen or turned down by the review."""
    queries = [s["query"] for s in scenes]
    groups = []
    for query in dict.fromkeys(q for q in queries if q):
        same = [s for s in scenes if s["query"] == query]
        groups.append({**same[0], "text": " / ".join(s.get("text", "") for s in same)})
    if not groups:
        return [None] * len(scenes)
    keep = max(3, max(queries.count(s["query"]) for s in groups) + 1)
    try:
        pool = [o for o in article_images(article) if o["key"] not in avoid]
    except Exception as e:
        print(f"    article pictures failed for '{article}': {str(e)[:120]}")
        pool = []

    def rank(wanted: list, pool: list) -> tuple:
        rankings, retries, general = [], [], []
        for first in range(0, len(wanted), GROUPS_PER_CALL):
            some = [(s, [o for o in search(s["query"], s.get("stock", "")) if o["key"] not in avoid]
                     [:OPTIONS_PER_QUERY]) for s in wanted[first:first + GROUPS_PER_CALL]]
            a, b, c = _rank(some, about, keep, config, workdir, pool)
            rankings, retries, general = rankings + a, retries + b, general + c
        return rankings, retries, general

    rankings, retries, general = rank(groups, pool)
    # nothing suitable: one more search, by the editor's idea or the scene's everyday subject
    again = [(i, {**s, "query": retries[i] or s.get("stock") or ""})
             for i, s in enumerate(groups) if not rankings[i]]
    again = [(i, s) for i, s in again if s["query"] and s["query"] != groups[i]["query"]]
    if again:
        second, *_ = rank([{**s, "stock": s["query"]} for _, s in again], [])
        for (i, _), ranking in zip(again, second):
            rankings[i] = ranking

    ready, used = {}, set(avoid)  # query -> shots already on disk

    def take(ranking: list, wanted: int) -> list:
        shots = []
        for option in ranking:
            if len(shots) >= wanted:
                break
            image = workdir / f"pick_{uuid.uuid4().hex[:10]}"
            if option["key"] not in used and _download(option["url"], image) and _usable(image):
                used.add(option["key"])
                shots.append({**option, "image": image})
        return shots

    for scene, ranking in zip(groups, rankings):
        ready[scene["query"]] = take(ranking, queries.count(scene["query"]))
    for scene in groups:  # still nothing: the subject itself, from its own article
        if not ready[scene["query"]]:
            ready[scene["query"]] = take(general, 1)
    turn: dict = {}
    result = []
    for query in queries:
        shots = ready.get(query) or []
        n = turn[query] = turn.get(query, -1) + 1
        result.append({**shots[n % len(shots)], "close": n >= len(shots)} if shots else None)
    return result


def _usable(path: Path) -> bool:
    from PIL import Image
    try:
        with Image.open(path) as im:
            ok = min(im.size) >= MIN_SIDE * 0.8
            im.convert("RGB")  # a truncated download fails here, not in the render
        return ok
    except Exception:
        return False


# licences that ask for nothing in return
FREE = ("CC0", "PDM", "PUBLIC DOMAIN", "PD", "NO RESTRICTIONS", "DOMÍNIO PÚBLICO", "PIXABAY")
DESCRIPTION_LIMIT = 4900  # YouTube refuses descriptions over 5000


def load_shots(workdir: Path) -> list:
    """The pictures on screen, for the credits and the thumbnail."""
    from .visuals import load_scenes
    shots = {s["shot"]["key"]: s["shot"] for s in load_scenes(workdir) if s and s["shot"]}
    return [{**shot, "image": workdir / shot["image"]} for shot in shots.values()]


def add_credits(plan: dict, workdirs: list) -> None:
    """Name the authors in the description when the licence asks for it."""
    heading = "Imagens:"
    lines = dict.fromkeys(
        re.sub(r"[<>]", "", f"{shot['title'][:70]}, {shot['credit'] or 'autor não informado'} "
                            f"({shot['licence']}), {shot['bank']}")
        for workdir in workdirs for shot in load_shots(workdir)
        if not shot["licence"].upper().startswith(FREE))
    # a rebuild may have changed pictures: the list is always made again
    text = plan["description"].split(f"\n\n{heading}\n")[0].rstrip()
    if lines:
        text += f"\n\n{heading}"
    for line in lines:
        if len(text) + len(line) < DESCRIPTION_LIMIT:
            text += f"\n{line}"
    plan["description"] = text
