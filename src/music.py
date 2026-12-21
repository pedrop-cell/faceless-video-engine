"""Original background music, synthesized with ffmpeg: no downloads, no licences,
nothing for Content ID to claim.

Two moods, matching the "music_mood" the script writer picks. Each track is a slow
chord progression (a soft pad) with sparse plucked notes on top, made to sit quietly
under a narrator. Used only when assets/music has no tracks: your own mp3s always win.

Run:  python -m src.music   ->  assets/music/{suspense,chill}/original_*.mp3
"""
import os
import subprocess
from pathlib import Path

MUSIC_DIR = Path(__file__).resolve().parent.parent / "assets" / "music"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CHORD_SECONDS = 10
OVERLAP = 2.5

# MIDI notes, low to high; one row per chord
TRACKS = {
    "suspense/original_1.mp3": [[45, 52, 57, 60], [41, 53, 57, 60], [38, 50, 57, 65], [40, 52, 56, 59]],
    "suspense/original_2.mp3": [[38, 50, 53, 57], [46, 53, 58, 62], [43, 50, 55, 58], [45, 52, 57, 61]],
    "suspense/original_3.mp3": [[40, 52, 55, 59], [36, 52, 55, 60], [45, 52, 57, 60], [47, 54, 57, 63]],
    "chill/original_1.mp3": [[48, 55, 59, 64], [45, 55, 60, 64], [41, 57, 60, 64], [43, 55, 59, 62]],
    "chill/original_2.mp3": [[50, 57, 61, 66], [47, 57, 62, 66], [43, 55, 59, 66], [45, 57, 61, 64]],
}


def _hz(note: float) -> float:
    return 440 * 2 ** ((note - 69) / 12)


def _chord(notes: list, dark: bool, detune: float) -> str:
    """One chord as an ffmpeg audio expression for one stereo side."""
    voices = []
    for i, note in enumerate(notes):
        f = _hz(note) * detune
        level = 0.16 if i == 0 else 0.10
        # each voice breathes at its own pace, so the pad never sounds like an organ
        voices.append(f"{level}*(0.75+0.25*sin(2*PI*{0.07 + 0.03 * i:.2f}*t+{i}))"
                      f"*(sin(2*PI*{f:.3f}*t)+0.35*sin(2*PI*{2 * f * 1.002:.3f}*t)"
                      f"+0.12*sin(2*PI*{3 * f:.3f}*t))")
    # plucked notes one octave up; sparse and uneven when dark, flowing when not
    step, order = (2.5, [3, 1, 2]) if dark else (1.25, [1, 2, 3, 2])
    cycle = step * len(order)
    for k, index in enumerate(order):
        f = _hz(notes[index] + 12) * detune
        since = f"mod(t+{cycle - k * step:.2f},{cycle:.2f})"
        voices.append(f"0.13*exp(-{1.6 if dark else 2.2}*{since})*min(1,{since}*60)"
                      f"*(sin(2*PI*{f:.3f}*t)+0.3*sin(2*PI*{2 * f:.3f}*t))")
    if dark:  # a slow heartbeat underneath
        voices.append("0.22*exp(-7*mod(t,2.5))*sin(2*PI*55*t)")
    return "+".join(voices)


def _render(name: str, chords: list, out: Path) -> None:
    dark = name.startswith("suspense")
    sequence = chords * 3
    args = ["ffmpeg", "-y", "-v", "error"]
    for notes in sequence:
        left, right = _chord(notes, dark, 0.9985), _chord(notes, dark, 1.0015)
        args += ["-f", "lavfi", "-i", f"aevalsrc='{left}|{right}':s=32000:d={CHORD_SECONDS}"]
    graph, last = [], "[0]"
    for i in range(1, len(sequence)):
        graph.append(f"{last}[{i}]acrossfade=d={OVERLAP}:c1=qsin:c2=qsin[x{i}]")
        last = f"[x{i}]"
    total = CHORD_SECONDS * len(sequence) - OVERLAP * (len(sequence) - 1)
    graph.append(f"{last}lowpass=f={1800 if dark else 2800},aecho=0.8:0.75:170|390|610:0.35|0.25|0.15,"
                 # mastered loud and even: the engine plays it at a small fraction of this
                 f"loudnorm=I=-12:TP=-1.5:LRA=6,afade=t=in:d=2,afade=t=out:st={total - 3:.1f}:d=3[out]")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".part")  # never leave a half-written mp3 for a video to pick up
    subprocess.run([*args, "-filter_complex", ";".join(graph), "-map", "[out]", "-t", f"{total:.1f}",
                    "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "160k", "-f", "mp3", str(part)],
                   check=True, capture_output=True, creationflags=NO_WINDOW)
    os.replace(part, out)


def has_music() -> bool:
    return MUSIC_DIR.exists() and any(MUSIC_DIR.rglob("*.mp3"))


def make_all() -> int:
    for name, chords in TRACKS.items():
        if not (MUSIC_DIR / name).exists():
            _render(name, chords, MUSIC_DIR / name)
    return len(TRACKS)


if __name__ == "__main__":
    print(f"{make_all()} tracks written to {MUSIC_DIR}")
