"""LLM access layer. Primary: Google Gemini free tier. Fallback: Pollinations (no key)."""
import base64
import json
import os
import re
import time
from pathlib import Path

import requests

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class PermanentLLMError(RuntimeError):
    """The request itself was refused (bad key, unknown model): retrying is useless."""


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


def _gemini(prompt: str, model: str, api_key: str, images: list | None = None) -> str:
    parts = [{"text": prompt}]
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
    model = config.get("llm", {}).get("search_model", "gemini-2.5-flash")
    cand = _post_gemini(model, api_key, [{"text": prompt}], tools=[{"google_search": {}}])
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


FALLBACK_MODELS = ["gemini-3.1-flash-lite", "gemini-flash-lite-latest"]


def quality_model(config: dict) -> str:
    """The model for the few calls a day where the writing IS the product
    (topic research, script, critic). Falls back through the normal chain if
    its free-tier quota is exhausted, so it can never block a run."""
    return config.get("llm", {}).get("quality_model", "gemini-2.5-pro")


def generate(prompt: str, config: dict, model: str | None = None,
             images: list | None = None) -> str:
    """Return raw LLM text for a prompt, retrying and falling back as needed.

    model: optional override tried before the configured primary.
    images: optional JPEG paths, or (label, path) pairs, the model should look at
    (Gemini only)."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    primary = config.get("llm", {}).get("model", "gemini-flash-latest")
    wanted = [m for m in (model, primary) if m]
    models = list(dict.fromkeys(wanted + FALLBACK_MODELS))
    errors = []
    if api_key:
        for model in models:
            for attempt in range(2):
                try:
                    return _gemini(prompt, model, api_key, images)
                except PermanentLLMError as e:
                    errors.append(f"{model}: {e}")
                    break
                except Exception as e:  # rate limits, transient 5xx
                    errors.append(f"{model} attempt {attempt + 1}: {e}")
                    time.sleep(10 * (attempt + 1))
    if images:  # the keyless fallback cannot see pictures
        raise RuntimeError("No vision model available:\n" + "\n".join(errors))
    for attempt in range(2):
        try:
            return _pollinations(prompt)
        except Exception as e:
            errors.append(f"pollinations attempt {attempt + 1}: {e}")
            time.sleep(5)
    raise RuntimeError("All LLM providers failed:\n" + "\n".join(errors))


def generate_json(prompt: str, config: dict, model: str | None = None,
                  images: list | None = None) -> dict:
    """Ask for JSON and parse it robustly (strips markdown fences, finds outer braces)."""
    last_err = None
    for _ in range(3):
        text = generate(prompt, config, model=model, images=images)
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
