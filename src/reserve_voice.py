"""Second narrator, for when Microsoft's voice service cannot be reached: Gemini TTS, free
tier, with the key the project already uses.

It reads a whole script in one request (the free tier allows about ten a day per model) and
returns no word timings, so those are estimated from the sentence pauses in the audio.
"""
import base64
import os
import re
import subprocess
from pathlib import Path

import requests

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# the TTS models with a free tier; each has its own daily allowance
MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview"]


def available() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _voice(config: dict) -> str:
    tts = config.get("tts", {})
    if tts.get("reserve_voice"):
        return tts["reserve_voice"]
    male = re.search(r"Antonio|Andrew|Brian|Guy|Christopher|Eric|Roger|Steffan", str(tts.get("voice", "")))
    return "Charon" if male else "Kore"


def _request(text: str, config: dict) -> bytes:
    language = config.get("language") or "English"
    prompt = (f"Read aloud in {language}, as a warm and curious storyteller, at a lively pace, "
              f"with a short pause between sentences:\n\n{text}")
    errors = []
    for model in MODELS:
        try:
            resp = requests.post(
                URL.format(model=model), timeout=300,
                headers={"x-goog-api-key": os.getenv("GEMINI_API_KEY", "").strip()},
                json={"contents": [{"parts": [{"text": prompt}]}],
                      "generationConfig": {
                          "responseModalities": ["AUDIO"],
                          "speechConfig": {"voiceConfig": {
                              "prebuiltVoiceConfig": {"voiceName": _voice(config)}}}}})
            if not resp.ok:
                errors.append(f"{model}: HTTP {resp.status_code}")
                continue
            for part in resp.json()["candidates"][0]["content"]["parts"]:
                if part.get("inlineData", {}).get("data"):
                    return base64.b64decode(part["inlineData"]["data"])
            errors.append(f"{model}: no audio")
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            errors.append(f"{model}: {type(e).__name__}")
    raise RuntimeError("; ".join(errors))


def _pauses(audio: Path) -> list:
    """Middle and length of every silence, in seconds: [(middle, length), ...]."""
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(audio),
         "-af", "silencedetect=n=-38dB:d=0.15", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    ends = re.findall(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)", log)
    return [(float(end) - float(length) / 2, float(length)) for end, length in ends]


def estimate_words(text: str, duration: float, pauses: list) -> list:
    """Word timings from the text alone: sentences start at the real pauses nearest to where
    their length says they should, and words share each sentence by their size."""
    sentences = [s.split() for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if re.search(r"\w", s)]
    sizes = [sum(len(w) + 1.5 for w in s) for s in sentences]
    marks, position, total = [(0.0, 0.0)], 0.0, sum(sizes)
    for i, size in enumerate(sizes[:-1]):
        # measured from the last pause found, so an error does not add up
        left = duration - marks[-1][0]
        guess = marks[-1][0] + left * size / (total - position)
        position += size
        reach = max(0.6, 0.35 * (guess - marks[-1][0]))
        near = [p for p in pauses if abs(p[0] - guess) <= reach and p[0] > marks[-1][0] + 0.3]
        # a long pause a little further away is likelier than a short one close by
        marks.append(max(near, key=lambda p: p[1] - 0.25 * abs(p[0] - guess)) if near else (guess, 0.0))
    marks.append((duration, 0.0))
    words = []
    for sentence, size, begin, end in zip(sentences, sizes, marks, marks[1:]):
        start = begin[0] + begin[1] / 2
        rate = max(0.1, end[0] - end[1] / 2 - start) / size
        for word in sentence:
            length = (len(word) + 1.5) * rate
            words.append({"word": word, "start": start, "end": start + length * 0.95})
            start += length
    return words


def speak(text: str, config: dict, out_mp3: Path) -> list:
    """Same contract as tts.make_voiceover."""
    data = _request(text, config)
    raw = out_mp3.with_name("reserve.raw")
    raw.write_bytes(data)
    # these models send bare 24 kHz samples; newer ones a complete WAV
    source = [] if data[:4] == b"RIFF" else ["-f", "s16le", "-ar", "24000", "-ac", "1"]
    trim = "silenceremove=start_periods=1:start_threshold=-45dB"
    subprocess.run(["ffmpeg", "-y", *source, "-i", str(raw), "-af", f"{trim},areverse,{trim},areverse",
                    "-c:a", "libmp3lame", "-b:a", "96k", str(out_mp3)], check=True, capture_output=True)
    raw.unlink()
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", str(out_mp3)], capture_output=True, text=True, check=True)
    return estimate_words(text, float(probe.stdout), _pauses(out_mp3))
