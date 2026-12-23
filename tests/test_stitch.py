"""Joining the parts of a long video, with real (tiny) files."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import mkdtemp
from unittest import mock

import run_weekly
from src import assemble


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class StitchTest(unittest.TestCase):
    CFG = {"video": {"width": 160, "height": 90, "fps": 30}}

    def setUp(self):
        self.dir = Path(mkdtemp())

    def part(self, name: str, clock: int, rate: int) -> Path:
        out = self.dir / name
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=2", "-f", "lavfi", "-i",
                        "sine=d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-video_track_timescale", str(clock),
                        "-c:a", "aac", "-ar", str(rate), str(out)], check=True, capture_output=True)
        return out

    def join(self, *parts) -> float:
        with mock.patch.object(run_weekly, "log"):
            run_weekly._stitch(list(parts), self.CFG, self.dir, self.dir / "out.mp4")
        return run_weekly._probe(self.dir / "out.mp4")

    def test_parts_from_two_renderers_keep_their_length(self):
        self.assertAlmostEqual(self.join(self.part("a.mp4", 15360, 24000), self.part("b.mp4", 90000, 48000)), 4, delta=0.2)

    def test_equal_parts_are_joined_as_they_are(self):
        self.assertAlmostEqual(self.join(self.part("a.mp4", 15360, 48000), self.part("b.mp4", 15360, 48000)), 4, delta=0.2)

    def test_the_finished_video_plays_at_the_loudness_of_youtube(self):
        quiet = self.dir / "quiet.mp4"
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=4", "-f", "lavfi", "-i",
                        "sine=d=4,volume=0.2", "-c:v", "libx264", "-c:a", "aac", str(quiet)], check=True, capture_output=True)
        assemble.level(quiet)
        heard = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(quiet), "-af", "ebur128", "-f", "null", "-"],
                               capture_output=True, text=True).stderr
        self.assertAlmostEqual(float(re.findall(r"I:\s+(-?[\d.]+) LUFS", heard)[-1]), assemble.LOUDNESS, delta=1)
        self.assertAlmostEqual(run_weekly._probe(quiet), 4, delta=0.2)


if __name__ == "__main__":
    unittest.main()
