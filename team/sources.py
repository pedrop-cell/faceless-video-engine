"""Where the research team looks: free public signals of what people want now.

Each source returns [{"source", "text", "url", "weight"}] and may raise; gather()
records which ones answered, so one blocked site never stops the research.
"""
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import requests

HEADERS = {"User-Agent": "FacelessVideoEngine/1.0 (open-source video tool; python-requests)"}
TRENDS_NS = {"ht": "https://trends.google.com/trending/rss"}

# Used when config.json has no "research" block.
DEFAULT_QUERIES = {
    "youtube_queries": ["história curiosidades", "mistérios da história", "história do Brasil"],
    "news_queries": ["descoberta arqueológica", "historiadores descobrem", "curiosidade histórica"],
}


def queries(config: dict, name: str) -> list:
    return (config.get("research") or {}).get(name) or DEFAULT_QUERIES[name]


def _get(url: str, **params) -> requests.Response:
    """GET with one retry when the site asks to slow down (HTTP 429)."""
    for attempt in range(2):
        resp = requests.get(url, headers=HEADERS, params=params or None, timeout=25)
        if resp.status_code != 429 or attempt:
            break
        wait = resp.headers.get("retry-after", "")
        time.sleep(min(30, int(wait)) if wait.isdigit() else 10)
    resp.raise_for_status()
    return resp


def google_trends(config: dict) -> list:
    root = ET.fromstring(_get("https://trends.google.com/trending/rss", geo="BR").content)
    out = []
    for item in root.iter("item"):
        news = item.find("ht:news_item", TRENDS_NS)
        headline = url = ""
        if news is not None:
            headline = news.findtext("ht:news_item_title", "", TRENDS_NS)
            url = news.findtext("ht:news_item_url", "", TRENDS_NS)
        traffic = item.findtext("ht:approx_traffic", "", TRENDS_NS)
        out.append({
            "source": "Google Trends",
            "text": f"{item.findtext('title', '')} ({traffic} buscas) {headline}".strip(),
            "url": url or "https://trends.google.com/trending?geo=BR",
            "weight": int(re.sub(r"\D", "", traffic) or 0)})
    return out[:25]


def wikipedia_top(config: dict) -> list:
    """Most-read Portuguese Wikipedia articles on the latest day that has data."""
    articles = []
    for back in (1, 2, 3):
        day = datetime.now(timezone.utc).date() - timedelta(days=back)
        try:
            data = _get("https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
                        f"pt.wikipedia.org/all-access/{day:%Y/%m/%d}").json()
        except requests.HTTPError as e:
            if e.response.status_code != 404:
                raise
            continue  # yesterday's numbers may not be out yet
        articles = data["items"][0]["articles"]
        break
    out = []
    for art in articles:
        name = art["article"]
        if ":" in name or name in ("Página_principal", "-"):
            continue
        out.append({"source": "Wikipedia mais lidos",
                    "text": f"{name.replace('_', ' ')} ({art['views']} leituras no dia)",
                    "url": f"https://pt.wikipedia.org/wiki/{requests.utils.quote(name)}",
                    "weight": art["views"]})
    return out[:40]


def anniversaries(config: dict) -> list:
    """Historic events whose anniversary falls in the next days: time to make the video."""
    out = []
    for ahead in range(1, 5):
        day = date.today() + timedelta(days=ahead)
        data = _get("https://pt.wikipedia.org/api/rest_v1/feed/onthisday/events/"
                    f"{day:%m/%d}").json()
        events = data.get("events", [])
        # listed newest first: step through them so every century gets a chance
        for ev in events[::max(1, len(events) // 14)][:14]:
            page = (ev.get("pages") or [{}])[0]
            out.append({"source": "Efemérides",
                        "text": f"{day:%d/%m} faz {day.year - ev['year']} anos ({ev['year']}): {ev['text']}",
                        "url": page.get("content_urls", {}).get("desktop", {}).get("page", ""),
                        "weight": 0})
    return out


def news(config: dict) -> list:
    out = []
    for query in queries(config, "news_queries")[:4]:
        root = ET.fromstring(_get("https://news.google.com/rss/search", q=f"{query} when:14d",
                                  hl="pt-BR", gl="BR", ceid="BR:pt-419").content)
        for item in list(root.iter("item"))[:8]:
            out.append({"source": "Google Notícias", "text": item.findtext("title", ""),
                        "url": item.findtext("link", ""), "weight": 0})
    return out


def youtube_hot(config: dict) -> list:
    """Recent videos of the niche ranked by views per day: what is taking off now."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("falta a chave gratuita do YouTube (veja Ajustes)")
    base, since = "https://www.googleapis.com/youtube/v3", datetime.now(timezone.utc) - timedelta(days=21)

    def call(path: str, **params) -> dict:
        resp = requests.get(f"{base}/{path}", params=params, timeout=25,
                            headers={**HEADERS, "x-goog-api-key": api_key})
        if not resp.ok:
            raise RuntimeError(f"YouTube respondeu HTTP {resp.status_code}")
        return resp.json()

    ids = []
    for query in queries(config, "youtube_queries")[:4]:
        found = call("search", part="id", q=query, type="video", order="viewCount",
                     maxResults=15, regionCode="BR", relevanceLanguage="pt",
                     publishedAfter=since.strftime("%Y-%m-%dT%H:%M:%SZ"))
        ids += [i["id"]["videoId"] for i in found.get("items", []) if i["id"].get("videoId")]
    ids = list(dict.fromkeys(ids))[:50]
    if not ids:
        return []
    out = []
    for item in call("videos", part="snippet,statistics", id=",".join(ids)).get("items", []):
        snippet = item["snippet"]
        published = datetime.fromisoformat(snippet["publishedAt"].replace("Z", "+00:00"))
        days = max(1.0, (datetime.now(timezone.utc) - published).total_seconds() / 86400)
        per_day = int(int(item.get("statistics", {}).get("viewCount", 0)) / days)
        out.append({"source": "YouTube em alta",
                    "text": f"{snippet['title']} | {snippet['channelTitle']} ({per_day} views por dia)",
                    "url": f"https://www.youtube.com/watch?v={item['id']}", "weight": per_day})
    return sorted(out, key=lambda s: -s["weight"])[:20]


SOURCES = {
    "YouTube em alta": youtube_hot,
    "Google Trends": google_trends,
    "Google Notícias": news,
    "Wikipedia mais lidos": wikipedia_top,
    "Efemérides": anniversaries,
}


def gather(config: dict) -> tuple[list, dict]:
    """All signals plus {source: "ok" or the reason it failed}."""
    signals, status = [], {}
    with ThreadPoolExecutor(len(SOURCES)) as pool:
        futures = {name: pool.submit(fn, config) for name, fn in SOURCES.items()}
    for name, future in futures.items():
        try:
            found = future.result()
            signals += found
            status[name] = "ok" if found else "sem resultados"
        except requests.RequestException as e:
            code = getattr(e.response, "status_code", None)
            status[name] = f"HTTP {code}" if code else "sem conexão"
        except Exception as e:
            status[name] = str(e)[:120]
    return signals, status


def wikipedia_extracts(query: str, limit: int = 3) -> list:
    """Encyclopedia text about a subject (Portuguese first, then English), so the
    script and the fact check rest on a source instead of the model's memory."""
    out = []
    for lang in ("pt", "en"):
        api = f"https://{lang}.wikipedia.org/w/api.php"
        try:
            data = _get(api, action="query", format="json", generator="search", gsrsearch=query,
                        gsrlimit=limit, prop="extracts|info", inprop="url", explaintext=1,
                        exlimit="max", exintro=1).json()
        except requests.RequestException:
            continue  # one language failing must not lose the other
        pages = sorted(((data.get("query") or {}).get("pages") or {}).values(),
                       key=lambda p: p.get("index", 99))
        for page in pages:
            if page.get("extract"):
                out.append({"title": f"Wikipedia ({lang}): {page['title']}",
                            "url": page.get("fullurl", ""), "text": page["extract"][:2500]})
    return out


def _body(text: str) -> str:
    """The article without the closing sections that only list references."""
    return re.split(r"\n==+ *(?:Referências|Notas|Ver também|Bibliografia|Ligações externas|References|Notes|"
                    r"See also|Bibliography|External links|Further reading|Citations)\b", text)[0]


def wikipedia_article(title: str, lang: str, size: int) -> dict | None:
    """One whole article by its title, or by search when no article has that exact name.
    Returns {"title", "url", "text", "lang", "en"}; en is the same article's English title."""
    api = f"https://{lang}.wikipedia.org/w/api.php"
    ask = dict(action="query", format="json", prop="extracts|info|langlinks|pageprops", inprop="url",
               explaintext=1, exlimit=1, lllang="en", ppprop="disambiguation", redirects=1)
    for which in ({"titles": title}, {"generator": "search", "gsrsearch": title, "gsrlimit": 1}):
        pages = ((_get(api, **ask, **which).json().get("query") or {}).get("pages") or {}).values()
        for page in pages:
            text = _body(page.get("extract") or "").strip()
            if len(text) < 300 or "disambiguation" in (page.get("pageprops") or {}):
                continue
            links = page.get("langlinks") or [{}]
            return {"title": page["title"], "url": page.get("fullurl", ""), "lang": lang, "text": text[:size],
                    "en": page["title"] if lang == "en" else links[0].get("*", "")}
    return None
