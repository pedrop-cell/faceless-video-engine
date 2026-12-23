"""Voiceover via Microsoft Edge neural TTS (free), with emotional pacing.

The script is synthesized sentence-by-sentence with varied rate/pitch so the
delivery has energy and never drones:
  - hook (1st sentence): faster + brighter, followed by a dramatic pause
  - body: gentle pitch alternation between sentences
  - twist (2nd-to-last): slower + lower, preceded by a pause
  - CTA (last): upbeat
Word timings are collected per sentence and shifted onto the final timeline
so captions stay perfectly synced.
"""
import asyncio
import json
import re
import subprocess
import time
from functools import partial
from pathlib import Path

import aiohttp
import edge_tts

from . import reserve_voice

# how long a dropped connection is waited out: less when another voice can take over
OUTAGE_SECONDS, OUTAGE_WITH_RESERVE = 300, 60


class VoiceUnavailable(RuntimeError):
    """The voice service cannot be reached: an internet problem, not a bug."""


def _split_sentences(text: str) -> list:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _fmt_rate(base: str, delta: int) -> str:
    val = int(base.replace("%", "").replace("+", "")) + delta
    return f"{val:+d}%"


def _plan_prosody(n: int, base_rate: str) -> list:
    """Return per-sentence (rate, pitch, pre_pause_seconds)."""
    plan = []
    for i in range(n):
        if i == 0:  # hook: energetic
            plan.append((_fmt_rate(base_rate, 6), "+6Hz", 0.0))
        elif n >= 3 and i == n - 1:  # CTA: upbeat
            plan.append((_fmt_rate(base_rate, 4), "+8Hz", 0.20))
        elif n >= 3 and i == n - 2:  # twist: slower, lower, dramatic pause before
            plan.append((_fmt_rate(base_rate, -6), "-4Hz", 0.30))
        else:  # body: subtle alternation so it never drones
            pitch = "+3Hz" if i % 2 else "-2Hz"
            plan.append((_fmt_rate(base_rate, 0), pitch, 0.35 if i == 1 else 0.0))
    return plan


async def _synth(text: str, voice: str, rate: str, pitch: str, out_path: Path) -> list:
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch,
                                       boundary="WordBoundary")
    words, cursor = [], 0
    with open(out_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                # the voice reports bare words; captions need the punctuation back
                at = text.find(chunk["text"], cursor)
                tail = ""
                if at >= 0:
                    cursor = at + len(chunk["text"])
                    tail = re.match(r"[.,;:!?…]*", text[cursor:]).group()
                words.append({
                    "word": chunk["text"] + tail,
                    "start": chunk["offset"] / 10_000_000,
                    "end": (chunk["offset"] + chunk["duration"]) / 10_000_000,
                })
    if not words:
        raise RuntimeError(f"TTS produced no word timings for: {text[:60]}")
    return words


def _synth_with_retry(text: str, voice: str, rate: str, pitch: str,
                      out_path: Path, patience: float, attempts: int = 4) -> list:
    """edge-tts occasionally returns no audio for a perfectly fine sentence;
    a backoff and retry rides that out. A dropped connection is waited out for
    longer, because everything already built would be lost with the run."""
    failures, waited, pause = 0, 0, 5
    while True:
        try:
            return asyncio.run(_synth(text, voice, rate, pitch, out_path))
        except (aiohttp.ClientConnectionError, OSError, asyncio.TimeoutError) as e:
            if waited >= patience:
                raise VoiceUnavailable(
                    "Sem conexão com o serviço de voz da Microsoft (speech.platform.bing.com). "
                    "Confira a internet e, se usar VPN, antivírus ou firewall, se eles não bloqueiam "
                    "esse endereço. Depois tente de novo.") from e
            print(f"  Sem conexão com o serviço de voz, nova tentativa em {pause} s", flush=True)
            time.sleep(pause)
            waited += pause
            pause = min(pause * 2, 60)
        except Exception:
            failures += 1
            if failures >= attempts:
                raise
            time.sleep(6 * failures)


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def _silence(seconds: float, out_path: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
         "-t", f"{seconds:.2f}", "-c:a", "libmp3lame", "-b:a", "48k", str(out_path)],
        check=True, capture_output=True,
    )


def with_rate_shift(config: dict, plan: dict) -> dict:
    """The config with the voice speed this script needs to end on time."""
    tts_cfg = config.get("tts", {})
    if not plan.get("rate_shift"):
        return config
    return {**config, "tts": {**tts_cfg, "rate": _fmt_rate(tts_cfg.get("rate", "+8%"), int(plan["rate_shift"])),
                             "shift": int(plan["rate_shift"])}}


def make_voiceover(text: str, config: dict, out_mp3: Path, narrator: Path) -> list:
    """Generate out_mp3 and return [{word, start, end}, ...] timings in seconds."""
    return make_voiceovers([(text, out_mp3)], config, narrator)[0]


def make_voiceovers(parts: list, config: dict, narrator: Path) -> list:
    """Record [(text, out_mp3), ...], the blocks of one video, and return the word timings of each.

    narrator: a file that remembers which voice this video started with, so a drop in the middle
    of a long video never changes the narrator halfway.

    A voice already recorded for the same text is kept: only the pictures may need work."""
    settings, results, todo = config.get("tts", {}), {}, []

    def keep(i: int, words: list) -> None:
        text, out = parts[i]
        results[i] = words
        out.with_name("words.json").write_text(
            json.dumps({"request": [text, settings], "words": words}), encoding="utf-8")

    for i, (text, out) in enumerate(parts):
        saved = out.with_name("words.json")
        if saved.exists() and out.exists():
            earlier = json.loads(saved.read_text(encoding="utf-8"))
            if earlier["request"] == [text, settings]:
                results[i] = earlier["words"]
                continue
        todo.append(i)

    chosen = narrator.read_text(encoding="utf-8") if narrator.exists() else ""
    if chosen != "reserve":
        while todo:
            can_switch = not chosen and reserve_voice.available()
            text, out = parts[todo[0]]
            try:
                words = _edge_voiceover(text, config, out, OUTAGE_WITH_RESERVE if can_switch else OUTAGE_SECONDS)
            except Exception as e:
                if not can_switch:
                    raise
                unreachable = e
                print(f"  A voz da Microsoft falhou ({type(e).__name__}), tentando a voz reserva do Google", flush=True)
                break
            narrator.write_text("edge", encoding="utf-8")
            chosen = "edge"
            keep(todo.pop(0), words)
    def keep_reserve(i: int, words: list) -> None:
        """This voice has no speed setting and few free requests a day: the reading is kept as it
        came, and a change of speed is made from it."""
        out = parts[i][1]
        plain = out.with_name("plain.mp3")
        out.replace(plain)
        plain.with_name("plain.json").write_text(json.dumps({"text": parts[i][0], "words": words}), encoding="utf-8")
        keep(i, reserve_voice.change_speed(plain, words, settings.get("shift", 0), out))

    if chosen == "reserve":
        for i in list(todo):
            plain = parts[i][1].with_name("plain.json")
            earlier = json.loads(plain.read_text(encoding="utf-8")) if plain.exists() else {}
            if earlier.get("text") == parts[i][0]:
                out = parts[i][1]
                keep(i, reserve_voice.change_speed(out.with_name("plain.mp3"), earlier["words"], settings.get("shift", 0), out))
                todo.remove(i)
    if todo:
        try:
            reserve_voice.speak([(*parts[i], partial(keep_reserve, i)) for i in todo], config)
        except Exception as e:
            print(f"  A voz reserva também falhou: {e}", flush=True)
            if any(i in results for i in todo):
                narrator.write_text("reserve", encoding="utf-8")  # goes on from here next time
                chosen = "reserve"
            if chosen == "reserve":
                raise VoiceUnavailable(
                    "A voz reserva do Google não respondeu. O limite grátis pode ter acabado por hoje. "
                    "O que já foi gravado está guardado. Tente de novo mais tarde.") from e
            raise unreachable
        narrator.write_text("reserve", encoding="utf-8")
        print("  Reserve voice used", flush=True)
    return [results[i] for i in range(len(parts))]


# These voices guess the language of every sentence and read one full of foreign names in English.
FIXED_LANGUAGE = {"pt-BR-ThalitaMultilingualNeural": "pt-BR-FranciscaNeural"}


def _voice_name(config: dict) -> str:
    voice = config.get("tts", {}).get("voice", "en-US-AndrewMultilingualNeural")
    if "portug" in str(config.get("language", "")).lower() and not voice.startswith("pt-"):
        return "pt-BR-AntonioNeural"
    return FIXED_LANGUAGE.get(voice, voice)


def _edge_voiceover(text: str, config: dict, out_mp3: Path, patience: float) -> list:
    tts_cfg = config.get("tts", {})
    voice = _voice_name(config)
    base_rate = tts_cfg.get("rate", "+8%")
    workdir = out_mp3.parent

    # drop "sentences" with nothing speakable (bare numbers-only lines are kept;
    # pure punctuation would make edge-tts return no audio)
    sentences = [s for s in _split_sentences(text) if re.search(r"[A-Za-z0-9]", s)]
    if not tts_cfg.get("dynamic", True) or len(sentences) < 3:
        words = _synth_with_retry(text, voice, base_rate, "+0Hz", out_mp3, patience)
        return words

    prosody = _plan_prosody(len(sentences), base_rate)
    all_words, concat_entries, cursor = [], [], 0.0
    for i, (sentence, (rate, pitch, pre_pause)) in enumerate(zip(sentences, prosody)):
        if pre_pause > 0:
            sil = workdir / f"sil_{i}.mp3"
            _silence(pre_pause, sil)
            concat_entries.append(sil)
            cursor += pre_pause
        seg = workdir / f"seg_{i}.mp3"
        seg_words = _synth_with_retry(sentence, voice, rate, pitch, seg, patience)
        for w in seg_words:
            all_words.append({"word": w["word"], "start": w["start"] + cursor,
                              "end": w["end"] + cursor})
        concat_entries.append(seg)
        cursor += _duration(seg)

    concat_list = workdir / "voice_concat.txt"
    concat_list.write_text(
        "".join(f"file '{p.name}'\n" for p in concat_entries), encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
         "-c:a", "libmp3lame", "-b:a", "96k", str(out_mp3)],
        check=True, capture_output=True, cwd=workdir,
    )
    return all_words
