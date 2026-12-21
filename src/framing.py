"""Turns any picture into a full frame that looks designed, not pasted.

  fill   the picture covers the frame, cropped around its subject
  panel  the picture keeps its shape and melts into a dark, blurred copy of itself

Everything gets the same light grade, so a painting, an engraving and a photo from three
different archives look like one film.
"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

Image.MAX_IMAGE_PIXELS = 400_000_000  # museum scans are huge and trusted
INK, GOLD = (12, 16, 20), (255, 200, 60)
SCALE = 1.5  # stills are larger than the video so the slow zoom stays sharp


def _crop(im: Image.Image, ratio: float, focus: tuple, zoom: float = 1.0) -> Image.Image:
    """The largest crop with this width/height ratio, centred on focus as far as possible."""
    w, h = im.size
    cw, ch = (h * ratio, h) if w / h > ratio else (w, w / ratio)
    cw, ch = cw / zoom, ch / zoom
    x = min(max(focus[0] * w - cw / 2, 0), w - cw)
    y = min(max(focus[1] * h - ch / 2, 0), h - ch)
    return im.crop((round(x), round(y), round(x + cw), round(y + ch)))


def _trim(im: Image.Image) -> Image.Image:
    """Cut the scanner bed or paper margin around a scan: a plain border says 'archive file'."""
    small = im.convert("L")
    small.thumbnail((400, 400))
    border = small.getpixel((2, 2))
    if 60 < border < 215:
        return im  # a mid tone in the corner is picture, not margin
    box = small.point(lambda v: 255 if abs(v - border) > 38 else 0).filter(ImageFilter.MedianFilter(5)).getbbox()
    if not box or (box[2] - box[0]) * (box[3] - box[1]) < 0.6 * small.width * small.height:
        return im
    scale = im.width / small.width
    inset = 0.012 * min(im.size)
    x0, y0, x1, y1 = (v * scale for v in box)
    cut = [x0 + inset if box[0] else 0, y0 + inset if box[1] else 0,
           x1 - inset if box[2] < small.width else im.width,
           y1 - inset if box[3] < small.height else im.height]
    return im.crop(tuple(round(v) for v in cut))


def _grade(im: Image.Image) -> Image.Image:
    im = ImageEnhance.Color(im).enhance(0.9)
    im = ImageEnhance.Contrast(im).enhance(1.06)
    warm = Image.new("RGB", im.size, (255, 244, 224))
    return Image.blend(im, ImageChops.multiply(im, warm), 0.6)


def _vignette(size: tuple) -> Image.Image:
    """Brightness mask: full in the middle, a little darker at the edges."""
    small = Image.new("L", (90, 90), 168)
    ImageDraw.Draw(small).ellipse((-14, -14, 104, 104), fill=255)
    return small.filter(ImageFilter.GaussianBlur(16)).resize(size, Image.BICUBIC)


def _melt(size: tuple, vertical: bool) -> Image.Image:
    """Mask that fades the panel's two free edges out."""
    length = size[1] if vertical else size[0]
    fade = max(1, int(length * 0.09))
    ramp = [min(255, int(255 * min(i, length - 1 - i) / fade)) for i in range(length)]
    line = Image.new("L", (1, length) if vertical else (length, 1))
    line.putdata(ramp)
    return line.resize(size)


def compose(image: Path, w: int, h: int, out: Path, focus: tuple = (0.5, 0.4),
            vertical_ok: bool = False, close: bool = False) -> tuple:
    """Write the frame and return where the subject ended up in it, as (x, y) from 0 to 1."""
    w, h = int(w * SCALE), int(h * SCALE)
    with Image.open(image) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((5000, 5000))
    im = _grade(_trim(im))
    frame_ratio, ratio = w / h, im.width / im.height
    kept = min(ratio, frame_ratio) / max(ratio, frame_ratio)  # share that survives a full crop
    fill = kept > 0.55 or close or (vertical_ok and h > w)
    if fill and min(im.width / w, im.height / h) * (1 / 1.6 if close else 1) > 0.28:
        frame = _crop(im, frame_ratio, focus, 1.6 if close else 1.0).resize((w, h), Image.LANCZOS)
        point = (0.5, 0.45)
    else:
        backdrop = ImageOps.fit(im, (max(1, w // 12), max(1, h // 12))).filter(ImageFilter.GaussianBlur(7))
        frame = ImageEnhance.Brightness(ImageEnhance.Color(backdrop).enhance(0.7)).enhance(0.42)
        frame = frame.resize((w, h), Image.BICUBIC)
        if ratio > frame_ratio:  # wide picture, tall frame: trim the sides to make it bigger
            panel = _crop(im, min(ratio, 1.05), focus)
            panel = panel.resize((w, round(w * panel.height / panel.width)), Image.LANCZOS)
            top = round((h - panel.height) * 0.38)  # above centre: captions live below
            frame.paste(panel, (0, top), _melt(panel.size, True))
            point = (0.5, (top + panel.height / 2) / h)
        else:  # tall picture, wide frame
            panel = _crop(im, max(ratio, 0.8), focus)
            panel = panel.resize((round(h * panel.width / panel.height), h), Image.LANCZOS)
            left = (w - panel.width) // 2
            frame.paste(panel, (left, 0), _melt(panel.size, False))
            point = (0.5, 0.45)
    dark = Image.composite(frame, ImageEnhance.Brightness(frame).enhance(0.45), _vignette((w, h)))
    dark.save(out, quality=92)
    return point


def thumbnail(image: Path, text: str, font: Path, out: Path, focus: tuple = (0.5, 0.4)) -> None:
    """YouTube thumbnail: the subject on the right, big words on the dark left side."""
    from PIL import ImageFont
    w, h = 1280, 720
    with Image.open(image) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((4000, 4000))
    im = _trim(im)
    side = 860
    picture = _crop(ImageEnhance.Color(_grade(im)).enhance(1.2), side / h, focus)
    picture = picture.resize((side, h), Image.LANCZOS)
    ramp = Image.new("L", (side, 1))
    ramp.putdata([min(255, int(255 * x / 330)) for x in range(side)])
    frame = Image.new("RGB", (w, h), INK)
    frame.paste(picture, (w - side, 0), ramp.resize((side, h)))
    draw = ImageDraw.Draw(frame)
    words = text.upper().split()
    for size in range(180, 48, -6):
        face = ImageFont.truetype(str(font), size)
        lines, line = [], ""
        for word in words:
            trial = f"{line} {word}".strip()
            if line and draw.textlength(trial, font=face) > 700:
                lines.append(line)
                trial = word
            line = trial
        lines.append(line)
        if len(lines) * size <= 560 and all(draw.textlength(ln, font=face) <= 700 for ln in lines):
            break
    y = (h - len(lines) * size) / 2 - size * 0.1
    for i, line in enumerate(lines):
        draw.text((56, y), line, font=face, fill=GOLD if i == len(lines) - 1 else "white",
                  stroke_width=4, stroke_fill=INK)
        y += size
    frame.save(out, quality=90)
