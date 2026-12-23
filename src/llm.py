"""LLM access layer. Primary: Google Gemini free tier. Fallback: Pollinations (no key)."""
import base64
import json
import os
import re
import threading
import time
from pathlib import Path

import requests

SEARCH_MODEL = "gemini-2.5-flash-lite"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class PermanentLLMError(RuntimeError):
    """The request itself was refused (bad key, unknown model): retrying is useless."""


class OutOfQuota(RuntimeError):
    """HTTP 429. daily: gone until tomorrow; otherwise wait this many seconds."""

    def __init__(self, text: str):
        super().__init__(f"HTTP 429: {text[:200]}")
        self.daily = bool(re.search(r"PerDay|per day|limit: 0\b", text))
        wait = re.search(r'"retryDelay":\s*"(\d+)', text)
        self.wait = int(wait.group(1)) + 1 if wait else 20


def _post_gemini(model: str, api_key: str, parts: list, tools: list | None = None) -> dict:
    """One generateContent call; returns the first candidate.

    The key travels in a header, never in the URL: requests puts the URL in its
    error messages, and those end up in logs/.
    """
    body = {
        "contents": [{"parts": parts}],
        # thinking models spend part of this budget before writing a word, so a
        # small cap truncates the JSON of a long-form plan
        "generationConfig": {"temperature": 0.9, "maxOutputTokens": 32768},
    }
    if tools:
        body["tools"] = tools
    resp = requests.post(GEMINI_URL.format(model=model), json=body, timeout=180,
                         headers={"x-goog-api-key": api_key})
    if resp.status_code in (400, 401, 403, 404):
        raise PermanentLLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    if resp.status_code == 429:
        raise OutOfQuota(resp.text)
    resp.raise_for_status()
    candidates = resp.json().get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini returned no candidates (prompt blocked?)")
    return candidates[0]


def _text(candidate: dict) -> str:
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise RuntimeError(f"Gemini returned no text ({candidate.get('finishReason')})")
    return text


def _gemini(prompt: str, model: str, api_key: str, images: list | None = None, audio: Path | None = None) -> str:
    parts = [{"text": prompt}]
    if audio:
        parts.append({"inline_data": {"mime_type": "audio/mp3",
                                      "data": base64.b64encode(audio.read_bytes()).decode("ascii")}})
    for image in images or []:
        if isinstance(image, tuple):  # (label, path): the label comes right before its picture
            parts.append({"text": image[0]})
            image = image[1]
        parts.append({"inline_data": {
            "mime_type": "image/jpeg",
            "data": base64.b64encode(Path(image).read_bytes()).decode("ascii")}})
    return _text(_post_gemini(model, api_key, parts))


def search_web(prompt: str, config: dict) -> tuple[str, list]:
    """Answer a prompt with Google Search grounding: (text, [{title, url}, ...]).

    Only some models include grounding in the free tier, hence its own setting
    (llm.search_model). Raises when unavailable; callers treat it as optional.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    # since 2026 free search exists only in this model, and only for older Google projects
    model = config.get("llm", {}).get("search_model", SEARCH_MODEL)
    model = SEARCH_MODEL if model in RETIRED else model
    if model in _limits():
        raise RuntimeError(f"{model} is resting")
    try:
        cand = _post_gemini(model, api_key, [{"text": prompt}], tools=[{"google_search": {}}])
    except PermanentLLMError as e:
        if "HTTP 404" in str(e):
            _rest(model, time.time() + 7 * 86400)
        raise
    except OutOfQuota as e:
        if e.daily:
            _rest(model, next_reset(), daily=True)
        raise
    links = []
    for chunk in (cand.get("groundingMetadata") or {}).get("groundingChunks") or []:
        web = chunk.get("web") or {}
        if web.get("uri"):
            links.append({"title": web.get("title") or web["uri"], "url": web["uri"]})
    return _text(cand), links


def _pollinations(prompt: str) -> str:
    import random
    resp = requests.post(
        "https://text.pollinations.ai/openai",
        json={
            "messages": [
                {"role": "system", "content": "Reasoning: low"},
                {"role": "user", "content": prompt},
            ],
            "model": "openai-fast",
            "seed": random.randint(1, 10**9),
            "max_tokens": 6000,
        },
        timeout=180,
    )
    resp.raise_for_status()
    resp.encoding = "utf-8"
    data = resp.json()
    content = data["choices"][0]["message"].get("content") or ""
    if not content.strip():
        # anonymous tier often burns its whole budget on reasoning and returns nothing
        raise RuntimeError("pollinations returned empty content (token budget exhausted)")
    return content


# Every free model has its own small daily allowance (about 20 requests for the good ones, 500 for
# the light ones, reported by users in Nov 2026), so the good ones are kept for the work that shows.
WRITERS = ["gemini-4-hydrogen", "gemini-helium", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3-flash-preview"]
WORKERS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
EYES = ["gemini-3-flash-preview", "gemini-3.6-flash"]  # choosing and checking pictures
# defaults of older configs: retired or, on the free tier, never available
RETIRED = {"gemini-2.5-pro", "gemini-2.5-flash", "gemini-flash-latest"}
LIMITS_FILE = Path(__file__).resolve().parent.parent / "data" / "llm_limits.json"
_limits_lock = threading.Lock()


class DailyLimit(RuntimeError):
    """Every good model used up its free allowance for today. until: when it comes back."""

    def __init__(self, until: float):
        super().__init__("O limite grátis de hoje do Gemini acabou.")
        self.until = until


def next_reset(now: float | None = None) -> float:
    """The daily allowance comes back at midnight in California: 08:00 UTC in their winter."""
    now = time.time() if now is None else now
    return (now // 86400 + (1 if now % 86400 >= 8 * 3600 else 0)) * 86400 + 8 * 3600


def _limits() -> dict:
    """{model: {"until": time, "daily": bool}}, shared with the processes that build videos."""
    try:
        saved = json.loads(LIMITS_FILE.read_text(encoding="utf-8"))
        return {m: v for m, v in saved.items() if v["until"] > time.time()}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _rest(model: str, until: float, daily: bool = False) -> None:
    with _limits_lock:
        limits = _limits()
        limits[model] = {"until": until, "daily": daily}
        try:
            LIMITS_FILE.parent.mkdir(exist_ok=True)
            LIMITS_FILE.write_text(json.dumps(limits), encoding="utf-8")
        except OSError:
            pass  # only costs a wasted request


def forget_limits() -> None:
    """A new key has its own allowance."""
    LIMITS_FILE.unlink(missing_ok=True)


def chain(config: dict, best: bool, images: bool) -> list:
    cfg = config.get("llm", {})
    mine = [cfg.get("quality_model") if best else cfg.get("model")]
    order = WRITERS + WORKERS if best else (EYES if images else []) + WORKERS + WRITERS[::-1]
    return list(dict.fromkeys([m for m in mine if m and m not in RETIRED] + order))


def generate(prompt: str, config: dict, best: bool = False, strict: bool = False,
             images: list | None = None, audio: Path | None = None) -> str:
    """Return raw LLM text for a prompt, moving down the list of models as they refuse.

    best: start with the models that write well. strict: and accept no other, raising
    DailyLimit when they are used up, because a weak script is worse than a later one.
    images: JPEG paths, or (label, path) pairs, the model should look at. audio: an MP3 file it should
    listen to. Both need Gemini."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    errors, daily = [], []
    for model in chain(config, best, bool(images)) if api_key else []:
        if strict and daily and model in WORKERS:
            raise DailyLimit(min(daily))
        resting = _limits().get(model)
        if resting:
            if resting["daily"]:
                daily.append(resting["until"])
            errors.append(f"{model}: resting")
            continue
        for attempt in range(3):
            try:
                return _gemini(prompt, model, api_key, images, audio)
            except PermanentLLMError as e:
                errors.append(f"{model}: {e}")
                if "HTTP 404" in str(e):  # this key does not have the model
                    _rest(model, time.time() + 7 * 86400)
                break
            except OutOfQuota as e:
                errors.append(f"{model}: {e}")
                if e.daily:
                    _rest(model, next_reset(), daily=True)
                    daily.append(next_reset())
                    break
                if attempt == 2:
                    _rest(model, time.time() + 600)
                    break
                time.sleep(min(65, e.wait))
            except Exception as e:  # network, 5xx, empty answer
                errors.append(f"{model} attempt {attempt + 1}: {e}")
                if attempt == 1:
                    break
                time.sleep(8)
    if strict and daily:
        raise DailyLimit(min(daily))
    if images or audio or strict and api_key:  # the keyless fallback cannot see or hear, and writes badly
        raise RuntimeError("No suitable model available:\n" + "\n".join(errors))
    for attempt in range(2):
        try:
            return _pollinations(prompt)
        except Exception as e:
            errors.append(f"pollinations attempt {attempt + 1}: {e}")
            time.sleep(5)
    raise RuntimeError("All LLM providers failed:\n" + "\n".join(errors))


def generate_json(prompt: str, config: dict, best: bool = False, strict: bool = False,
                  images: list | None = None, audio: Path | None = None) -> dict:
    """Ask for JSON and parse it robustly (strips markdown fences, finds outer braces)."""
    last_err = None
    for _ in range(3):
        text = generate(prompt, config, best=best, strict=strict, images=images, audio=audio)
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE)
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError as e:
                last_err = e
        else:
            last_err = f"no JSON object in response (got {len(text)} chars: {text[:200]!r})"
    raise RuntimeError(f"LLM did not return valid JSON: {last_err}")
