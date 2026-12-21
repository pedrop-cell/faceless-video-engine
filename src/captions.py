"""Captions and title card, burned in from an .ass file or drawn by Remotion.

One look for both renderers, decided here: short phrases that break where the voice
breathes, white text with only the word being spoken in gold, and a title card that has
the screen to itself while it shows.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONT_NAME = "Archivo ExtraBold"
FONT_FILE = ROOT / "assets" / "fonts" / "Archivo-ExtraBold.ttf"
HOOK_SECONDS = 2.4
GOLD, WHITE, INK = "&H003CC8FF", "&H00FFFFFF", "&H0014100C"  # ASS colours are BGR


def style(config: dict) -> dict:
    """Sizes and colours for this canvas.

    "Arial Black" was the default of older configs, so it means "the house look", not a
    choice; any other font in config is a choice and brings its own size and colours."""
    cap = config.get("captions", {})
    vid = config.get("video", {})
    w, h = int(vid.get("width", 1080)), int(vid.get("height", 1920))
    tall = h > w
    look = {
        "width": w, "height": h,
        "font": FONT_NAME,
        "size": round(w * 0.069) if tall else round(h * 0.06),
        "hook_size": round(w * 0.098) if tall else round(h * 0.105),
        "max_chars": 21 if tall else 34,
        "margin_x": round(w * 0.075),
        # clear of the buttons and the title YouTube draws over a Short
        "bottom": round(h * (0.27 if tall else 0.085)),
        "hook_bottom": round(h * (0.29 if tall else 0.14)),
        "primary": WHITE, "highlight": GOLD,
    }
    if str(cap.get("font") or "Arial Black") != "Arial Black":
        look.update(font=cap["font"], size=int(cap.get("font_size", look["size"])),
                    primary=cap.get("primary_color", WHITE), highlight=cap.get("highlight_color", GOLD))
    return look


def phrases(words: list, max_chars: int, max_words: int = 5) -> list:
    """Group words into phrases: [[word, ...], ...]. A phrase ends at punctuation, at a
    pause in the voice, or when it is full."""
    out, line = [], []
    for i, word in enumerate(words):
        length = len(" ".join(w["word"] for w in line + [word]))
        if line and (length > max_chars or len(line) >= max_words):
            # "foi em / Estrasburgo" reads badly: a small word goes with what follows it
            carry = [line.pop()] if len(line) > 2 and len(line[-1]["word"]) <= 3 else []
            out.append(line)
            line = carry
        line.append(word)
        text = word["word"]
        pause = i + 1 < len(words) and words[i + 1]["start"] - word["end"] > 0.28
        if text[-1:] in ".!?…:;" or pause or (text[-1:] == "," and len(line) >= 3):
            out.append(line)
            line = []
    if line:
        out.append(line)
    # a lone short word flashing by is hard to read: give it to the phrase before
    merged = []
    for line in out:
        if merged and len(line) == 1 and merged[-1][-1]["word"][-1:] not in ".!?…" \
                and len(" ".join(w["word"] for w in merged[-1] + line)) <= max_chars + 4:
            merged[-1] = merged[-1] + line
        else:
            merged.append(line)
    return merged


def timeline(words: list, config: dict, hook: str | None) -> list:
    """What is on screen and when: [{"start", "end", "words": [{"text", "start"}]}].

    A phrase stays until the next one, and nothing shows under the title card."""
    lines = phrases(words, style(config)["max_chars"])
    begin = HOOK_SECONDS if show_hook(config, hook) else 0.0
    out = []
    for i, line in enumerate(lines):
        end = lines[i + 1][0]["start"] if i + 1 < len(lines) else line[-1]["end"] + 0.5
        end = min(end, line[-1]["end"] + 0.9)
        start = max(line[0]["start"], begin)
        if end - start < 0.4 and start == begin and begin:
            continue  # only its tail would flash after the card
        texts = [w["word"] for w in line]
        texts[-1] = texts[-1].rstrip(".,;:")
        out.append({"start": start, "end": end,
                    "words": [{"text": t, "start": w["start"]} for t, w in zip(texts, line)]})
    return out


def show_hook(config: dict, hook: str | None) -> bool:
    return bool(hook) and bool(config.get("captions", {}).get("hook_card", True))


def split_hook(hook: str) -> tuple:
    """'#3 Velcro' -> ('3', 'Velcro'): countdown items show a large number."""
    first, _, rest = hook.strip().partition(" ")
    if first.startswith("#") and first[1:].isdigit() and rest:
        return first[1:], rest.strip()
    return "", hook.strip()


def _ts(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _plain(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Word,{font},{ass_size},{primary},{primary},{ink},{ink},0,0,0,0,100,100,0,0,1,{outline},0,2,{margin_x},{margin_x},{bottom},1
Style: Hook,{font},{ass_hook},{white},{white},{ink},{ink},0,0,0,0,100,100,0,0,1,{outline},0,1,{margin_x},{margin_x},{hook_bottom},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def build_ass(words: list, config: dict, out_path, hook: str | None = None) -> None:
    look = style(config)
    # .ass sizes measure the font's full line height; CSS sizes, its em square
    em = 1.088 if look["font"] == FONT_NAME else 1.0
    text = HEADER.format(**look, ink=INK, white=WHITE, ass_size=round(look["size"] * em),
                         ass_hook=round(look["hook_size"] * em), outline=max(2, look["size"] // 18))
    lines = []

    def event(layer, start, end, name, body):
        lines.append(f"Dialogue: {layer},{_ts(start)},{_ts(end)},{name},,0,0,0,,{body}")

    if show_hook(config, hook):
        number, title = split_hook(hook)
        w, h = look["width"], look["height"]
        fade = r"\fad(180,260)"
        shade = f"m 0 0 l {w} 0 {w} {h} 0 {h}"  # dims the picture so the title reads on anything
        event(1, 0, HOOK_SECONDS, "Hook",
              rf"{{\an7\pos(0,0)\bord0\1c{INK}\1a&H70&{fade}\p1}}{shade}")
        bar_y = h - look["hook_bottom"] + round(look["hook_size"] * 0.35)
        bar = f"m 0 0 l {round(w * 0.14)} 0 {round(w * 0.14)} 12 0 12"
        event(2, 0, HOOK_SECONDS, "Hook",
              rf"{{\an7\pos({look['margin_x']},{bar_y})\bord0\1c{look['highlight']}{fade}\p1}}{bar}")
        big = rf"{{\fs{round(look['hook_size'] * em * 2.1)}\1c{look['highlight']}}}{number}\N{{\r}}" if number else ""
        event(3, 0, HOOK_SECONDS, "Hook", rf"{{{fade}}}{big}{_plain(title)}")

    for line in timeline(words, config, hook):
        spoken = line["words"]
        for j, word in enumerate(spoken):
            start = max(line["start"], word["start"]) if j else line["start"]
            end = spoken[j + 1]["start"] if j + 1 < len(spoken) else line["end"]
            if end <= start:
                continue
            body = " ".join(
                rf"{{\1c{look['highlight']}}}{_plain(w['text'])}{{\1c{look['primary']}}}" if k == j
                else _plain(w["text"]) for k, w in enumerate(spoken))
            event(0, start, end, "Word", (r"{\fad(80,0)}" if j == 0 else "") + body)
    out_path.write_text(text + "\n".join(lines) + "\n", encoding="utf-8")
