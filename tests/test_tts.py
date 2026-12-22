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
        self.edge_voiceover.return_value = ["edge"]
        self.speak.side_effect = self.read
        self.reserve = [{"word": "Oi.", "start": 0.0, "end": 1.1}]
        patcher = mock.patch.object(reserve_voice, "change_speed", side_effect=self.stretch)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, parts, config):
        for _, out, done in parts:
            out.write_bytes(b"voice")
            done(self.reserve)

    @staticmethod
    def stretch(audio, words, percent, out):
        out.write_bytes(audio.read_bytes())
        return [{**w, "end": w["end"] / (1 + percent / 100)} for w in words]

    def test_reserve_takes_over_and_stays_for_the_whole_video(self):
        self.edge_voiceover.side_effect = tts.VoiceUnavailable("x")
        self.assertEqual(tts.make_voiceover(*self.args), self.reserve)
        self.edge_voiceover.side_effect = None
        self.assertEqual(tts.make_voiceover("Outra.", *self.args[1:]), self.reserve)

    def test_a_new_speed_does_not_spend_another_reading(self):
        self.edge_voiceover.side_effect = tts.VoiceUnavailable("x")
        tts.make_voiceover(*self.args)
        words = tts.make_voiceover("Oi.", tts.with_rate_shift({}, {"rate_shift": 10}), *self.args[2:])
        self.assertAlmostEqual(words[0]["end"], 1.0)
        self.speak.assert_called_once()

    def test_what_was_read_before_the_limit_is_kept(self):
        folder = self.args[2].parent
        parts = []
        for name in "ab":
            (folder / name).mkdir()
            parts.append((name, folder / name / "voice.mp3"))
        self.edge_voiceover.side_effect = tts.VoiceUnavailable("x")

        def one_only(todo, config):
            self.read(todo[:1], config)
            raise RuntimeError("HTTP 429")
        self.speak.side_effect = one_only
        with self.assertRaisesRegex(tts.VoiceUnavailable, "guardado"):
            tts.make_voiceovers(parts, {}, self.args[3])
        self.speak.side_effect = self.read
        tts.make_voiceovers(parts, {}, self.args[3])
        self.assertEqual([p[0] for p in self.speak.call_args[0][0]], ["b"])

    def test_portuguese_never_gets_a_voice_that_changes_language(self):
        def name(voice):
            return tts._voice_name({"language": "Brazilian Portuguese", "tts": {"voice": voice}})
        self.assertEqual(name("pt-BR-ThalitaMultilingualNeural"), "pt-BR-FranciscaNeural")
        self.assertEqual(name("en-US-AndrewMultilingualNeural"), "pt-BR-AntonioNeural")
        self.assertEqual(name("pt-BR-FranciscaNeural"), "pt-BR-FranciscaNeural")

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

    def test_a_missing_pause_does_not_push_the_next_sentences(self):
        text = "Um dois três quatro. Cinco seis sete oito. Nove dez onze doze. Treze quatorze quinze."
        words = reserve_voice.estimate_words(text, 16, [(3.9, 0.4), (6.0, 0.2), (11.9, 0.4)])
        self.assertAlmostEqual(words[4]["start"], 4.1)
        self.assertAlmostEqual(words[12]["start"], 12.1)


class ReserveTest(unittest.TestCase):
    SCRIPT = ("Em 1922, Howard Carter abre um buraco na porta, aproxima uma vela e vê ouro por todo lado. "
              "Eram mais de cinco mil objetos dentro da tumba, entre eles a máscara do rei Tutancâmon.")

    def test_hears_when_the_voice_leaves_the_script(self):
        same = self.SCRIPT.replace("1922", "mil novecentos e vinte e dois").replace("cinco mil", "5000")
        good = reserve_voice.FAITHFUL
        self.assertGreaterEqual(reserve_voice.faithfulness(self.SCRIPT, same), good)
        for heard in ("Read aloud in Brazilian Portuguese. " + same, same[:90],
                      same.replace("aproxima uma vela e vê ouro por", "holds up a candle and sees gold")):
            self.assertLess(reserve_voice.faithfulness(self.SCRIPT, heard), good, heard)

    def test_only_the_script_is_sent_to_be_read(self):
        answer = mock.Mock(ok=True, json=lambda: {"candidates": [{"content": {"parts": [
            {"inlineData": {"data": "UklGRg=="}}]}}]})
        with mock.patch.object(reserve_voice.requests, "post", return_value=answer) as post:
            reserve_voice._request("Oi.", {"language": "Brazilian Portuguese"}, "m")
        part = post.call_args.kwargs["json"]["contents"][0]["parts"][0]
        self.assertEqual(part["text"], "Oi.")
        self.assertIn("português", part["speech_metadata"]["style"])

    def test_blocks_share_requests(self):
        self.assertEqual(reserve_voice._groups(["a " * 100] * 5), [[0, 1], [2, 3], [4]])


if __name__ == "__main__":
    unittest.main()
