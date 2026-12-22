"""Real images from free banks: photos of today, historical photos and artworks.

Banks (no key unless noted): Wikipedia articles, Wikimedia Commons, The Met, Art Institute of
Chicago, Cleveland Museum of Art, Library of Congress, Wellcome Collection, Openverse and,
with a free key, Pixabay. Only pictures whose licence allows commercial use and editing are
considered, and the ones that ask for credit are collected so the description can name them.

How a scene gets its picture:
  1. the exact subject of the scene (an object, person or place with a Wikipedia article) brings
     every picture of its article and of its Commons category: they show that very thing
  2. museums and archives are searched when the subject has few pictures
  3. a vision model looks at the options and ranks the ones that fit the words being spoken,
     saying where the subject is, so a crop never cuts it off
  4. a stock bank is asked only for scenes about an everyday thing, never for a named subject
Any failure just means fewer options: this layer can never break a build.
"""
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

import requests

HEADERS = {"User-Agent": "FacelessVideoEngine/1.0 (open-source video tool)"}
CACHE = Path(__file__).resolve().parent.parent / "data" / "bank_cache"
CACHE_DAYS = 30
MIN_SIDE = 600
OPTIONS_PER_QUERY = 8
PICTURES_PER_SUBJECT = 14
ENOUGH = 6  # pictures of the exact subject that make a search in the museums unnecessary
PUBLIC_DOMAIN_BEFORE = 95  # years: older US publications are public domain

REST = 120  # seconds a bank is left alone after refusing us
PATIENCE = 60  # seconds one build may spend waiting for the same bank
WIKI_PATIENCE = 900  # the bank with the exact subject of nearly every scene is worth waiting for
# Wikimedia allows 10 requests a minute to whoever does not say how to be reached and 200 to
# whoever does. Asking faster than that gets every request refused.
WIKI_GAP, WIKI_GAP_WITH_CONTACT = 6.2, 0.4

_waited: dict = {}  # bank -> seconds spent waiting for it so far
_down: dict = {}  # bank -> when it may be asked again
_loc_lock, _loc_last = threading.Lock(), [0.0]
_wiki_lock, _wiki_last = threading.Lock(), [0.0]
_files_free = [0.0]  # when Wikimedia accepts another download


class Refused(RuntimeError):
    """The bank is limiting us."""


def _is_wikimedia(url: str) -> bool:
    return urlsplit(url).hostname.endswith((".wikipedia.org", ".wikimedia.org"))


def _headers(url: str) -> dict:
    """The contact is the person's own and optional (Ajustes). Only Wikimedia, which asks for
    it, ever receives it."""
    contact = re.sub(r"[^\w.@+:/ -]", "", os.getenv("WIKIMEDIA_CONTACT", ""), flags=re.ASCII).strip()
    if contact and _is_wikimedia(url):
        return {"User-Agent": f"FacelessVideoEngine/1.0 ({contact}) bot"}
    return HEADERS


def _wait_turn(url: str) -> None:
    if not _is_wikimedia(url):
        return
    gap = WIKI_GAP_WITH_CONTACT if _headers(url) is not HEADERS else WIKI_GAP
    with _wiki_lock:
        time.sleep(max(0.0, gap - (time.monotonic() - _wiki_last[0])))
        _wiki_last[0] = time.monotonic()


def get_json(bank: str, url: str, params: dict, again: bool = True) -> dict:
    """GET with polite retries when asked to slow down; then the bank rests for a while.
    Answers are kept, so a repair or a new version of the video does not ask them again."""
    shown = {k: v for k, v in params.items() if k != "key"}
    saved = CACHE / f"{hashlib.sha256(json.dumps([url, shown], sort_keys=True).encode()).hexdigest()[:32]}.json"
    try:
        if time.time() - saved.stat().st_mtime < CACHE_DAYS * 86400:
            return json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    # looking an article up always answers; searching is often "too busy", and must not hold that up
    exact = _is_wikimedia(url) and params.get("generator") != "search"
    bank = bank if exact or not _is_wikimedia(url) else f"{bank} (search)"
    if _down.get(bank, 0) > time.monotonic():
        raise Refused(f"{bank} is resting")
    patience = WIKI_PATIENCE if exact else PATIENCE
    for attempt in range(6 if exact else 3):
        _wait_turn(url)
        resp = requests.get(url, headers=_headers(url), params=params, timeout=30)
        if resp.status_code != 429:
            break
        wait = resp.headers.get("retry-after", "")
        pause = int(wait) + 1 if wait.isdigit() else 8 * (attempt + 1)
        if pause > 90 or _waited.get(bank, 0) + pause > patience:
            break  # hours, not seconds: no point in waiting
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
            return get_json(bank.removesuffix(" (search)"), url, params, again=False)
        if not exact:
            _down[bank] = time.monotonic() + REST
        raise RuntimeError(f"{bank}: {str(data['error'])[:120]}")
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass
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


JUNK = re.compile(r"\b(icon|logo|flag|coat of arms|symbol|locator|location map|map marker|signature|question book|"
                  r"wiki(pedia|media|source|quote|books)?|commons-)\b", re.IGNORECASE)
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_INFO = {"prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1920,
                "iiextmetadatafilter": "LicenseShortName|Artist"}


# Wikimedia serves copies in these widths to everyone, and refuses programs that ask for the
# original or any other width: https://www.mediawiki.org/wiki/Common_thumbnail_sizes
WIDTHS = (1920, 1280, 960, 500, 330)


def _sized(url: str, width: int, wanted: int) -> str:
    """The address of the copy closest to the wanted width. Small originals have no useful copy."""
    size = next((w for w in WIDTHS if w <= wanted and w < width), 0)
    url = url.split("?")[0]
    if not size or wanted > 960 > size:
        return url
    name = url.rsplit("/", 1)[1]
    url = url.replace("//upload.wikimedia.org/", "//thumb.wikimedia.org/")
    return re.sub(r"/(commons|en|pt)/(?=\w/\w\w/)", r"/\1/thumb/", url, count=1) + f"/{size}px-{name}"


def _commons_options(data: dict) -> list:
    out = []
    pages = ((data.get("query") or {}).get("pages") or {}).values()
    for page in sorted(pages, key=lambda p: p.get("index", 99)):  # keep the search ranking
        info = (page.get("imageinfo") or [{}])[0]
        if info.get("mime") not in ("image/jpeg", "image/png", "image/webp") \
                or min(info.get("width", 0), info.get("height", 0)) < MIN_SIDE or JUNK.search(page.get("title", "")):
            continue
        meta = info.get("extmetadata") or {}
        if not (meta.get("LicenseShortName") or {}).get("value"):
            continue  # no licence, no way to know if the picture may be used
        url = _sized(info["url"], info["width"], 1920)
        title = re.sub(r"^File:|\.\w{3,4}$", "", page.get("title", "")).replace("_", " ")
        # files seen through Wikipedia come without a page id: the name is what tells them apart
        out.append(_option("Wikimedia Commons", title, title, url,
                           _sized(info["url"], info["width"], 330),
                           _plain((meta.get("Artist") or {}).get("value", ""))[:80],
                           (meta.get("LicenseShortName") or {}).get("value", "")))
    return out


def commons(query: str, limit: int = 6) -> list:
    return _commons_options(get_json("Wikimedia Commons", COMMONS_API, {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": 6, "gsrlimit": limit * 2, **COMMONS_INFO}))[:limit]


def wikipedia(query: str, limit: int = 2) -> list:
    """The picture editors chose to lead the article: usually THE image of the subject."""
    data = get_json("Wikipedia", "https://en.wikipedia.org/w/api.php", {
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query,
        "gsrlimit": limit, "prop": "pageimages", "piprop": "name", "pilicense": "free"})
    names = [p["pageimage"] for p in ((data.get("query") or {}).get("pages") or {}).values()
             if p.get("pageimage")]
    if not names:
        return []
    return _commons_options(get_json("Wikimedia Commons", COMMONS_API, {
        "action": "query", "format": "json", "titles": "|".join(f"File:{n}" for n in names), **COMMONS_INFO}))


def subject_images(title: str, limit: int = PICTURES_PER_SUBJECT) -> list:
    """Pictures of one exact subject, by the title of its English Wikipedia article: the ones
    in the article, chosen by people who know it, then the ones in its Commons category."""
    if not title:
        return []
    out, failed = [], None
    for bank, api, query in (
            ("Wikipedia", "https://en.wikipedia.org/w/api.php",
             {"generator": "images", "gimlimit": 50, "titles": title, "redirects": 1}),
            ("Wikimedia Commons", COMMONS_API,
             {"generator": "categorymembers", "gcmtitle": f"Category:{title}", "gcmtype": "file", "gcmlimit": 50})):
        try:
            found = _commons_options(get_json(bank, api, {"action": "query", "format": "json", **query, **COMMONS_INFO}))
        except Exception as e:
            failed = e
            continue
        words = {w[:5] for w in re.findall(r"\w{4,}", title.lower())}
        # the article also shows its neighbours; what is named after the subject comes first
        found.sort(key=lambda o: not words & {w[:5] for w in re.findall(r"\w{4,}", o["title"].lower())})
        seen = {o["key"] for o in out}
        out += [o for o in found if o["key"] not in seen][:limit - len(out) if out else round(limit * 0.7)]
    if failed and not out:
        raise failed
    return out


def met(query: str, limit: int = 3) -> list:
    base = "https://collectionapi.metmuseum.org/public/collection"
    found = get_json("The Met", f"{base}/v1.1/search", {
        "q": query, "hasImages": "true", "isPublicDomain": "true", "limit": limit})
    out = []
    for object_id in (found.get("objectIDs") or [])[:limit]:
        try:
            item = get_json("The Met", f"{base}/v1/objects/{object_id}", {})
        except requests.RequestException:  # the index lists objects that no longer exist
            continue
        if item.get("isPublicDomain") and item.get("primaryImage"):
            title = f"{item.get('title', '')}, {item.get('artistDisplayName', '')} {item.get('objectDate', '')}"
            out.append(_option("The Met", object_id, title, item["primaryImage"],
                               item.get("primaryImageSmall", ""), "", "CC0"))
    return _on_topic(query, out)


def cleveland(query: str, limit: int = 3) -> list:
    data = get_json("Cleveland Museum of Art", "https://openaccess-api.clevelandart.org/api/artworks/", {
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


def art_institute(query: str, limit: int = 3) -> list:
    data = get_json("Art Institute of Chicago", "https://api.artic.edu/api/v1/artworks/search", {
        "q": query, "query[term][is_public_domain]": "true", "limit": limit * 2,
        "fields": "id,title,image_id,date_display,artist_title,is_public_domain"})
    base = (data.get("config") or {}).get("iiif_url") or "https://www.artic.edu/iiif/2"
    return _on_topic(query, [
        _option("Art Institute of Chicago", item["id"],
                f"{item.get('title', '')}, {item.get('artist_title') or ''} {item.get('date_display') or ''}",
                f"{base}/{item['image_id']}/full/1686,/0/default.jpg",
                f"{base}/{item['image_id']}/full/400,/0/default.jpg", "", "CC0")
        for item in data.get("data") or [] if item.get("image_id") and item.get("is_public_domain")])[:limit]


def wellcome(query: str, limit: int = 3) -> list:
    """Science, medicine and daily life of every century."""
    data = get_json("Wellcome Collection", "https://api.wellcomecollection.org/catalogue/v2/images", {
        "query": query, "locations.license": "pdm,cc0,cc-by", "pageSize": limit * 2})
    out = []
    for item in data.get("results") or []:
        place = next((x for x in item.get("locations") or [] if str(x.get("url", "")).endswith("/info.json")), None)
        if not place:
            continue
        base, licence = place["url"][:-len("/info.json")], (place.get("license") or {}).get("id", "")
        name = {"pdm": "PDM", "cc0": "CC0", "cc-by": "CC BY 4.0"}.get(licence)
        if name:
            out.append(_option("Wellcome Collection", item.get("id"), (item.get("source") or {}).get("title", ""),
                               f"{base}/full/!1920,1920/0/default.jpg", f"{base}/full/!400,400/0/default.jpg",
                               place.get("credit") or "Wellcome Collection", name))
    return _on_topic(query, out)[:limit]


def library_of_congress(query: str, limit: int = 3) -> list:
    with _loc_lock:  # over 20 requests a minute the Library blocks us for an hour
        time.sleep(max(0.0, 3.5 - (time.monotonic() - _loc_last[0])))
        _loc_last[0] = time.monotonic()
        data = get_json("Library of Congress", "https://www.loc.gov/photos/", {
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
    data = get_json("Openverse", "https://api.openverse.org/v1/images/", {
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
        data = get_json("Pixabay", "https://pixabay.com/api/", {
            "key": key, "q": query[:100], "per_page": 10, "safesearch": "true",
            "min_width": MIN_SIDE, "min_height": MIN_SIDE})
    except requests.RequestException as e:  # its error text carries the key in the URL
        raise RuntimeError(f"Pixabay: {type(e).__name__}") from None
    return [_option("Pixabay", h["id"], h.get("tags", ""), h["largeImageURL"], h.get("webformatURL", ""),
                    "", "Pixabay") for h in (data.get("hits") or [])[:limit]]


# best first: when options are cut to fit, the last banks lose
ARCHIVES = [wikipedia, commons, openverse, met, wellcome, library_of_congress, art_institute, cleveland]


def search(query: str, banks: list) -> list:
    """Options from these banks, interleaved so no single one crowds out the others."""
    def ask(bank):
        try:
            return bank(query)
        except Refused:
            return []
        except Exception as e:
            print(f"    {bank.__name__} failed for '{query}': {str(e)[:120]}")
            return []
    with ThreadPoolExecutor(len(banks)) as pool:
        columns = list(pool.map(ask, banks))
    out, seen = [], set()
    for row in range(max(map(len, columns), default=0)):
        for column in columns:
            if row < len(column) and column[row]["key"] not in seen:
                seen.add(column[row]["key"])
                out.append(column[row])
    return out


# ------------------------------------------------------------------ choosing

PICK_PROMPT = """You are the picture editor of a professional documentary channel. Pick the image for each
moment of the narration.

This part of the video is about: {about}

Every image has a label and its original title, which tells who or what it is. Every scene says
what must be on screen, the exact words spoken meanwhile (in the channel's language) and which
images were found for it. For each scene, rank best first ONLY the images that deserve to be on
screen (up to {keep}). The test: a viewer hearing those words and seeing that image feels it
shows exactly what is being said.
- Best: the actual person, place, event or object named, in a photo of today or of the time, a
  painting or an engraving.
- Good: another real view of the same subject: a detail, the site, the discoverer, the museum piece.
- Never: a picture that would fit a hundred other videos (a random street, a landscape, hands, a
  book, someone looking away), one that only shares a word with the scene, the right theme in the
  wrong century or country, a similar object that is not the one named.
- Only show modern clothes or objects when the words are about today.
- Prefer strong, sharp pictures with one clear subject, readable on a phone. Reject blurry scans,
  pages of text, book covers, logos, diagrams, charts, unreadable maps, watermarks and collages,
  unless that very object is the subject.
- Scenes in a row should not show the same image: rank different ones first when they fit as well.
An empty ranking is better than a generic or unrelated picture. When a scene has none, propose in
"retry" a different, more findable English search for the same words (a concrete person, place or
object, 2-4 words).
For each chosen image give "focus": the centre of the main subject as [x, y], from 0 to 1, measured
from the top left; and "vertical": true if a tall 9:16 crop around that point still tells the story.

Scenes:
{scenes}

Return ONLY valid JSON, with one entry for every scene:
{{"scenes": [{{"scene": 1, "ranking": [{{"image": "A1", "focus": [0.5, 0.4], "vertical": true}}], "retry": ""}}]}}"""


def _pause_files(seconds: float) -> None:
    """Everyone downloading from Wikimedia waits together: insisting makes the refusal longer."""
    with _wiki_lock:
        _files_free[0] = max(_files_free[0], time.monotonic() + seconds)


def _download(url: str, out: Path, tries: int = 4) -> bool:
    wikimedia = _is_wikimedia(url)
    try:
        if wikimedia:
            time.sleep(max(0.0, _files_free[0] - time.monotonic()))
        with requests.get(url, headers=_headers(url), stream=True, timeout=60) as r:
            if r.status_code == 429 and tries > 1:
                wait = r.headers.get("retry-after", "")
                wait = int(wait) + 1 if wait.isdigit() else 5
                if wait > 30:
                    return False
                if wikimedia:
                    _pause_files(wait)
                else:
                    time.sleep(wait)
                return _download(url, out, tries - 1)
            if not r.ok or not r.headers.get("content-type", "").startswith("image/"):
                return False
            with open(out, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    f.write(chunk)
        return True
    except (requests.RequestException, OSError):
        return False


def _make_thumb(option: dict, out: Path) -> Path | None:
    """A small copy for the model to look at. Kept, because a repair looks at the same ones again."""
    from PIL import Image
    kept = CACHE / f"{hashlib.sha256(option['key'].encode()).hexdigest()[:32]}.jpg"
    raw = out.with_suffix(".raw")
    try:
        if not kept.exists():
            if not _download(option["thumb"], raw) and (
                    option["thumb"] == option["url"] or not _download(option["url"], raw, tries=1)):
                return None
            with Image.open(raw) as im:
                im = im.convert("RGB")
                im.thumbnail((384, 384))
                CACHE.mkdir(parents=True, exist_ok=True)
                im.save(kept, quality=80)
        shutil.copyfile(kept, out)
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


def _plain_pick(option: dict) -> dict:
    return {**option, "focus": (0.5, 0.4), "vertical": False}


def _by_title(query: str, options: list, keep: int) -> list:
    """No model available: trust only titles that have most of the words searched."""
    wanted = {w[:6] for w in re.findall(r"\w+", query.lower()) if len(w) > 3}
    scored = []
    for position, option in enumerate(options):
        shared = len(wanted & {w[:6] for w in re.findall(r"\w+", option["title"].lower())})
        if shared and shared >= 0.6 * len(wanted):
            scored.append((-shared, position, option))
    return [_plain_pick(o) for *_, o in sorted(scored, key=lambda s: s[:2])[:keep]]


KEEP = 5  # ranked pictures per scene: enough to give neighbours different ones
IMAGES_PER_CALL = 48  # more pictures than this in one request and the model starts to mix them up


def _rank(jobs: list, about: str, config: dict, workdir: Path) -> list:
    """jobs: [(scene, options)] in order -> [(ranking, retry query)] in the same order."""
    out: list = [([], "") for _ in jobs]
    batch, keys = [], set()
    for n, (_, options) in enumerate(jobs):
        new = {o["key"] for o in options}
        if batch and len(keys | new) > IMAGES_PER_CALL:
            _rank_batch(jobs, batch, about, config, workdir, out)
            batch, keys = [], set()
        batch.append(n)
        keys |= new
    if keys:
        _rank_batch(jobs, batch, about, config, workdir, out)
    return out


def _rank_batch(jobs: list, batch: list, about: str, config: dict, workdir: Path, out: list) -> None:
    from . import llm
    options = list({o["key"]: o for n in batch for o in jobs[n][1]}.values())
    with ThreadPoolExecutor(2) as workers:  # Wikimedia asks for no more than two downloads at a time
        thumbs = list(workers.map(lambda i: _make_thumb(options[i], workdir / f"opt_{i}.jpg"), range(len(options))))
    labels = {f"A{i + 1}": o for i, (o, thumb) in enumerate(zip(options, thumbs)) if thumb}
    names = {o["key"]: label for label, o in labels.items()}
    rows = []
    for number, n in enumerate(batch, 1):
        scene, found = jobs[n]
        mine = ", ".join(names[o["key"]] for o in found if o["key"] in names) or "none"
        rows.append(f"Scene {number}: must show: {scene.get('show') or scene['query']}. "
                    f"Words: \"{scene.get('text', '')}\" Images found for it: {mine}")
    try:
        if not labels:
            return
        answer = llm.generate_json(
            PICK_PROMPT.format(about=about or "(see the scenes)", keep=KEEP, scenes="\n".join(rows)), config,
            images=[(f"Image {label}: {o['title'][:100]}", thumb) for (label, o), thumb in
                    zip(labels.items(), [t for t in thumbs if t])])
        for row in answer.get("scenes") or []:
            number = int(row.get("scene", 0))
            if not 1 <= number <= len(batch):
                continue
            ranking = []
            for pick in row.get("ranking") or []:
                option = labels.get(str(pick.get("image")))
                if option and all(option["key"] != r["key"] for r in ranking):
                    ranking.append({**option, "focus": _point(pick.get("focus")), "vertical": pick.get("vertical") is True})
            out[batch[number - 1]] = (ranking, str(row.get("retry") or "").strip()[:80])
    except Exception as e:
        print(f"    picture editor unavailable, choosing by title: {str(e)[:120]}")
        for n in batch:
            scene, found = jobs[n]
            ranking = _by_title(scene["query"], found, KEEP)
            # nobody could look at them, but these are pictures of the very subject
            ranking += [_plain_pick(o) for o in found if o.get("exact") and all(o["key"] != r["key"] for r in ranking)]
            out[n] = (ranking, "")
    finally:
        for thumb in thumbs:
            if thumb:
                thumb.unlink(missing_ok=True)


def choose(scenes: list, config: dict, workdir: Path, about: str = "", article: str = "",
           avoid: set = frozenset(), shown: set = frozenset()) -> list:
    """One shot (or None) per scene: {"image": Path, "focus", "vertical", "close", option fields}.

    scenes: [{"subject", "query", "stock", "show", "text"}] in order. subject is the English
    Wikipedia title of what must be on screen, empty for an everyday thing. "idea" is true when
    query was suggested by the review.
    article: Wikipedia article this part is about, for scenes whose own subject finds nothing.
    avoid: keys turned down by the review. shown: keys used elsewhere in the video, taken again
    only when there is nothing else."""
    pools: dict = {}

    def pool(title: str) -> list:
        if title not in pools:
            try:
                pools[title] = [{**o, "exact": True} for o in subject_images(title) if o["key"] not in avoid]
            except Exception as e:
                print(f"    pictures of '{title}' failed: {str(e)[:120]}")
                pools[title] = []
            if title:
                print(f"    {len(pools[title])} pictures of '{title}'", flush=True)
        return pools[title]

    found_by: dict = {}

    def find(query: str, banks: list) -> list:
        key = (query, tuple(b.__name__ for b in banks))
        if query and key not in found_by:
            found_by[key] = [o for o in search(query, banks) if o["key"] not in avoid][:OPTIONS_PER_QUERY]
        return found_by.get(key, [])

    jobs = []
    for s in scenes:
        # an idea of the review comes first: it may be the title of an article or just a search
        options = pool(s["query"]) + pool(s.get("subject", "")) if s.get("idea") else list(pool(s.get("subject", "")))
        if len(options) < ENOUGH or s.get("idea"):
            options += find(s["query"], ARCHIVES)
        if not s.get("subject"):
            options += find(s.get("stock", ""), [pixabay])
        jobs.append((s, list({o["key"]: o for o in options}.values())))
    ranked = _rank(jobs, about, config, workdir)

    # nothing suitable: one more search, by the editor's idea, among the archives and the part's own article
    again = [i for i, (ranking, _) in enumerate(ranked) if not ranking]
    if again:
        second = []
        for i in again:
            s, retry = scenes[i], ranked[i][1]
            options = pool(article) + find(retry or s["query"], ARCHIVES)
            if not s.get("subject"):
                options = options + find(retry, [pixabay])
            second.append(({**s, "query": retry or s["query"]}, list({o["key"]: o for o in options}.values())))
        for i, answer in zip(again, _rank(second, about, config, workdir)):
            ranked[i] = answer

    files: dict = {}  # key -> picture on disk, or None when it cannot be used
    times: dict = {}  # key -> scene that showed it last

    def fetch(option: dict) -> Path | None:
        if option["key"] not in files:
            image = workdir / f"pick_{uuid.uuid4().hex[:10]}"
            files[option["key"]] = image if _download(option["url"], image) and _usable(image) else None
        return files[option["key"]]

    result: list = [None] * len(scenes)
    for i, (ranking, _) in enumerate(ranked):
        fresh = [o for o in ranking if o["key"] not in times and o["key"] not in shown]
        # then one of another part of the video, then a detail of one from a few scenes ago
        used = [o for o in ranking if o["key"] not in times and o["key"] in shown]
        back = sorted((o for o in ranking if o["key"] in times and i - times[o["key"]] > 2), key=lambda o: times[o["key"]])
        for option in fresh + used + back:
            image = fetch(option)
            if image:
                close = option["key"] in times
                times[option["key"]] = i
                result[i] = {**{k: v for k, v in option.items() if k != "exact"}, "image": image, "close": close}
                break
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
