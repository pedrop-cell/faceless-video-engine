"""Second narrator, for when Microsoft's voice service cannot be reached: Gemini TTS, free
tier, with the key the project already uses.

The free tier allows only a few requests a day, so several blocks are read in one request and
the recording is cut between them. It returns no word timings: they are worked out from the
pauses in the audio. And it now and then says something that is not in the script, so another
model listens to every recording before it is accepted.
"""
import base64
import os
import re
import subprocess
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import requests

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# the TTS models with a free tier; each has its own daily allowance
MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
WORDS_PER_REQUEST = 260  # longer readings start to drift away from the voice they began with
FAITHFUL, USABLE = 0.85, 0.6  # how much of the script must be heard to accept a reading; and the least bad one
STRAY = 5  # words in a row that are not in the script: the voice said something of its own


def available() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _voice(config: dict) -> str:
    tts = config.get("tts", {})
    if tts.get("reserve_voice"):
        return tts["reserve_voice"]
    male = re.search(r"Antonio|Andrew|Brian|Guy|Christopher|Eric|Roger|Steffan", str(tts.get("voice", "")))
    return "Charon" if male else "Kore"


def _style(config: dict) -> str:
    language = config.get("language") or "English"
    if "portug" in language.lower():
        return "narração em português do Brasil, calorosa e curiosa, ritmo animado"
    return f"{language} narration, warm and curious storyteller, lively pace"


def _request(text: str, config: dict, model: str) -> bytes:
    # these models read everything in "text" aloud: an instruction there is spoken in the video
    resp = requests.post(
        URL.format(model=model), timeout=300,
        headers={"x-goog-api-key": os.getenv("GEMINI_API_KEY", "").strip()},
        json={"contents": [{"role": "user", "parts": [{"text": text, "speech_metadata": {"style": _style(config)}}]}],
              "generationConfig": {
                  "responseModalities": ["AUDIO"],
                  "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": _voice(config)}}}}})
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}")
    for part in resp.json()["candidates"][0]["content"]["parts"]:
        if part.get("inlineData", {}).get("data"):
            return base64.b64decode(part["inlineData"]["data"])
    raise RuntimeError("no audio")


NUMBER = re.compile(
    r"e|and|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|treze|quatorze|catorze|quinze|"
    r"dezesseis|dezessete|dezoito|dezenove|vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa|cem|"
    r"cento|\w+entos|\w+entas|quinhent[oa]s|mil|milh(ao|oes)|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million")


def _bare(text: str) -> list:
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    # numbers may come back as digits or as words: neither counts
    return [w for w in re.findall(r"[a-z]+", text) if not NUMBER.fullmatch(w)]


HEAR_PROMPT = """Transcribe this narration word for word, exactly as spoken, in the language in which each part is
spoken. Never translate, correct, complete or leave anything out, not even a sentence in another language.
Write numbers in words. Return ONLY valid JSON: {"transcript": "..."}"""


def faithfulness(script: str, heard: str) -> float:
    """How well the recording follows the script, from 0 to 1. A whole stretch that
    differs, such as a sentence in another language, is never acceptable, however long the rest is."""
    script, heard = _bare(script), _bare(heard)
    match = SequenceMatcher(None, script, heard, autojunk=False)
    stray = max((max(j2 - j1, i2 - i1) for tag, i1, i2, j1, j2 in match.get_opcodes() if tag != "equal"), default=0)
    return min(match.ratio(), FAITHFUL - 0.01) if stray >= STRAY else match.ratio()


def _score(text: str, audio: Path, config: dict) -> float:
    from . import llm
    try:
        heard = str(llm.generate_json(HEAR_PROMPT, config, audio=audio).get("transcript") or "")
    except Exception as e:  # nobody could listen: the recording is probably fine
        print(f"  The recording was not checked: {str(e)[:100]}", flush=True)
        return 1.0
    score = faithfulness(text, heard) if heard else 1.0
    if score < FAITHFUL:
        print(f"  The voice left the script ({score:.0%}), heard: {heard[:120]}", flush=True)
    return score


def _pauses(audio: Path) -> list:
    """Middle and length of every silence, in seconds: [(middle, length), ...]."""
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(audio),
         "-af", "silencedetect=n=-38dB:d=0.15", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    ends = re.findall(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)", log)
    return [(float(end) - float(length) / 2, float(length)) for end, length in ends]


def _sentences(text: str) -> list:
    return [s.split() for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if re.search(r"\w", s)]


def _size(word: str) -> float:
    """How long a word takes to say, in letters. A comma is a short breath, and "1922" is long."""
    return len(re.sub(r"\W", "", word)) + 6 * len(re.findall(r"\d", word)) + 1.5 + (2.5 if word[-1:] in ",;:" else 0)


def _marks(sizes: list, duration: float, pauses: list, strong: set = frozenset()) -> list:
    """Where each sentence but the last ends: [(middle, length of the pause), ...].

    Every way of giving pauses to the sentence ends is weighed together, so one long sentence
    does not push the following ones out of place. strong: sentences that close a block, where
    the longest pauses are."""
    rate = duration / sum(sizes)
    ends = len(sizes) - 1
    # best[k]: cheapest way to have sentence i end at pause k. (cost, path)
    best = {-1: (0.0, [])}
    points = [(0.0, 0.0)] + pauses
    for i in range(ends):
        new: dict = {}
        for k, (cost, path) in best.items():
            begin = path[-1] if path else points[0]
            expected = sizes[i] * rate
            choices = [(j, p) for j, p in enumerate(pauses) if j > k and p[0] > begin[0] + 0.25 * expected
                       and p[0] < begin[0] + 2.2 * expected + 0.5]
            for j, p in choices + [(k, (min(begin[0] + expected, duration), 0.0))]:  # or no pause was heard here
                off = abs(p[0] - begin[0] - expected) / (expected + 0.5)
                price = cost + off * off * 4 + (1.6 if not p[1] else max(0.0, 0.5 - p[1]))
                if i in strong:
                    price += 2 * max(0.0, 0.9 - p[1])
                if j not in new or price < new[j][0]:
                    new[j] = (price, path + [p])
        best = new

    def closing(item: tuple) -> float:
        cost, path = item
        expected = sizes[-1] * rate
        off = abs(duration - (path[-1][0] if path else 0.0) - expected) / (expected + 0.5)
        return cost + off * off * 4
    return min(best.values(), key=closing)[1]


def estimate_words(text: str, duration: float, pauses: list) -> list:
    """Word timings from the text and the pauses heard in the audio."""
    sentences = _sentences(text)
    sizes = [sum(map(_size, s)) for s in sentences]
    marks = [(0.0, 0.0)] + _marks(sizes, duration, pauses) + [(duration, 0.0)]
    words = []
    for sentence, size, begin, end in zip(sentences, sizes, marks, marks[1:]):
        start = begin[0] + begin[1] / 2
        rate = max(0.1, end[0] - end[1] / 2 - start) / size
        for word in sentence:
            length = _size(word) * rate
            words.append({"word": word, "start": start, "end": start + length * 0.95})
            start += length
    return words


def _groups(texts: list) -> list:
    """Neighbouring blocks that fit in one request: [[index, ...], ...]."""
    out, size = [], 0
    for i, text in enumerate(texts):
        count = len(text.split())
        if not out or size + count > WORDS_PER_REQUEST:
            out.append([])
            size = 0
        out[-1].append(i)
        size += count
    return out


def _probe(audio: Path) -> float:
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 str(audio)], capture_output=True, text=True, check=True).stdout)


def _cut(audio: Path, begin: float, end: float, out: Path) -> None:
    trim = "silenceremove=start_periods=1:start_threshold=-45dB"
    subprocess.run(["ffmpeg", "-y", "-ss", f"{begin:.3f}", "-to", f"{end:.3f}", "-i", str(audio), "-af",
                    f"{trim},areverse,{trim},areverse", "-c:a", "libmp3lame", "-b:a", "128k", str(out)],
                   check=True, capture_output=True)


def _read(texts: list, config: dict, folder: Path) -> Path:
    """One request, checked. Returns the recording as a WAV file."""
    script, errors = "\n\n<long pause>\n\n".join(texts), []
    raw, best = folder / "reserve.raw", (USABLE, None)
    for attempt, model in enumerate(MODELS + MODELS[:1]):  # a stray reading usually comes out right the next time
        audio, small = folder / f"reserve_{attempt}.wav", folder / "reserve_check.mp3"
        try:
            data = _request(script, config, model)
            raw.write_bytes(data)
            source = [] if data[:4] == b"RIFF" else ["-f", "s16le", "-ar", "24000", "-ac", "1"]
            subprocess.run(["ffmpeg", "-y", *source, "-i", str(raw), "-ar", "24000", "-ac", "1", str(audio)],
                           check=True, capture_output=True)
            subprocess.run(["ffmpeg", "-y", "-i", str(audio), "-ar", "16000", "-b:a", "32k", str(small)],
                           check=True, capture_output=True)  # speech stays clear, and the request small
            score = _score(" ".join(texts), small, config)
            if score > best[0]:
                best = (score, audio)
            if score >= FAITHFUL:
                break
        except (requests.RequestException, RuntimeError, KeyError, IndexError, ValueError,
                subprocess.CalledProcessError) as e:
            errors.append(f"{model}: {e if type(e) is RuntimeError else type(e).__name__}")
            print(f"  Reserve voice, {errors[-1]}", flush=True)
        finally:
            raw.unlink(missing_ok=True)
            small.unlink(missing_ok=True)
    if not best[1]:
        raise RuntimeError("; ".join(errors) or "it did not follow the script")
    return best[1]


def change_speed(audio: Path, words: list, percent: int, out: Path) -> list:
    """Write audio faster or slower to out, and return the word timings for it."""
    tempo = 1 + percent / 100
    subprocess.run(["ffmpeg", "-y", "-i", str(audio), "-af", f"atempo={tempo:.3f}", "-c:a", "libmp3lame", "-b:a",
                    "128k", str(out)], check=True, capture_output=True)
    return [{**w, "start": w["start"] / tempo, "end": w["end"] / tempo} for w in words]


def speak(parts: list, config: dict) -> None:
    """parts: [(text, out_mp3, done)]. Records each one and calls done(words) with its word timings
    as soon as it is ready, so what was recorded survives a daily limit in the middle."""
    texts = [p[0] for p in parts]
    for group in _groups(texts):
        folder = parts[group[0]][1].parent
        audio = _read([texts[i] for i in group], config, folder)
        duration, pauses = _probe(audio), _pauses(audio)
        counts = [len(_sentences(texts[i])) for i in group]
        last = [sum(counts[:n + 1]) - 1 for n in range(len(counts))]  # sentence that closes each block
        sizes = [sum(map(_size, s)) for i in group for s in _sentences(texts[i])]
        marks = _marks(sizes, duration, pauses, set(last[:-1]))
        edges = [0.0] + [marks[n][0] for n in last[:-1]] + [duration]
        for i, begin, end in zip(group, edges, edges[1:]):
            text, out, done = parts[i]
            _cut(audio, begin, end, out)
            done(estimate_words(text, _probe(out), _pauses(out)))
        for leftover in folder.glob("reserve_*.wav"):
            leftover.unlink()
