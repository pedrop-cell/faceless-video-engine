"""The voice service dropping. No network and no real waiting."""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from unittest import mock

import aiohttp

from src import reserve_voice, tts
from team import guard

DROPPED = aiohttp.ClientConnectionError("Cannot connect to host speech.platform.bing.com:443")


class VoiceRetryTest(unittest.TestCase):
    def speak(self, outcomes):
        with mock.patch.object(tts, "_synth", new=mock.AsyncMock(side_effect=outcomes)) as synth, \
                mock.patch.object(tts.time, "sleep") as sleep, mock.patch("builtins.print"):
            try:
                return tts._synth_with_retry("oi", "v", "+0%", "+0Hz", Path("x"), 300), sleep, synth
            except Exception as e:
                return e, sleep, synth

    def test_survives_a_drop_longer_than_a_glitch(self):
        result, *_ = self.speak([DROPPED] * 6 + [["ok"]])
        self.assertEqual(result, ["ok"])

    def test_gives_up_with_a_clear_message(self):
        result, sleep, _ = self.speak([DROPPED] * 50)
        self.assertIsInstance(result, tts.VoiceUnavailable)
        self.assertLess(sum(c.args[0] for c in sleep.call_args_list), 400)

    def test_other_errors_stop_after_four_tries(self):
        result, _, synth = self.speak([ValueError("x")] * 9)
        self.assertIsInstance(result, ValueError)
        self.assertEqual(synth.call_count, 4)

    def test_a_drop_is_not_reported_as_a_code_problem(self):
        folder, now = Path(mkdtemp()), datetime.now()
        stamp = f"[{now:%Y-%m-%d %H:%M:%S}] FAILED:\nTraceback (most recent call last):\n"
        (folder / "a.log").write_text(
            stamp + "aiohttp.client_exceptions.ClientConnectorError: Cannot connect to host\n"
            + stamp + "ValueError: bug\n", encoding="utf-8")
        with mock.patch.object(guard, "LOG_DIR", folder):
            self.assertEqual([e[1] for e in guard.log_errors(now)], ["ValueError: bug"])


class NarratorTest(unittest.TestCase):
    def setUp(self):
        folder = Path(mkdtemp())
        self.args = ("Oi.", {}, folder / "v.mp3", folder / "narrator.txt")
        for target, name in ((tts, "_edge_voiceover"), (reserve_voice, "speak"), (reserve_voice, "available")):
            patcher = mock.patch.object(target, name)
            setattr(self, name.strip("_"), patcher.start())
            self.addCleanup(patcher.stop)
        patcher = mock.patch("builtins.print")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.available.return_value = True
        self.edge_voiceover.return_value, self.speak.return_value = ["edge"], ["reserve"]

    def test_reserve_takes_over_and_stays_for_the_whole_video(self):
        self.edge_voiceover.side_effect = tts.VoiceUnavailable("x")
        self.assertEqual(tts.make_voiceover(*self.args), ["reserve"])
        self.edge_voiceover.side_effect = None
        self.assertEqual(tts.make_voiceover(*self.args), ["reserve"])

    def test_never_switches_in_the_middle(self):
        tts.make_voiceover(*self.args)
        self.edge_voiceover.side_effect = tts.VoiceUnavailable("x")
        with self.assertRaises(tts.VoiceUnavailable):
            tts.make_voiceover(*self.args)
        self.speak.assert_not_called()

    def test_both_down_reports_the_first_cause(self):
        self.edge_voiceover.side_effect = tts.VoiceUnavailable("sem conexão")
        self.speak.side_effect = RuntimeError("HTTP 429")
        with self.assertRaisesRegex(tts.VoiceUnavailable, "sem conexão"):
            tts.make_voiceover(*self.args)

    def test_estimated_words_start_at_the_real_pauses(self):
        words = reserve_voice.estimate_words(
            "Um dois três. Quatro cinco seis. Sete oito nove.", 10, [(1.0, 0.1), (3.9, 0.6), (7.0, 0.5)])
        self.assertAlmostEqual(words[3]["start"], 4.2)
        self.assertAlmostEqual(words[6]["start"], 7.25)
        self.assertLessEqual(words[-1]["end"], 10)
        self.assertTrue(all(a["end"] <= b["start"] + 1e-9 for a, b in zip(words, words[1:])))


if __name__ == "__main__":
    unittest.main()
