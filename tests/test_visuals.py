"""Pictures, framing and captions. No network: banks and model are stand-ins."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from src import archive_images as banks
from src import captions, framing, visuals

CONFIG = {"video": {"width": 1080, "height": 1920, "fps": 30, "archive_images": True}}


def words(text: str) -> list:
    return [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.36} for i, w in enumerate(text.split())]


def option(key: str, licence: str = "CC0", title: str = "") -> dict:
    return banks._option("Banco", key, title or key, f"http://x/{key}", "", "Ana", licence)


class ChooseTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.found = {}
        self.answers = []

        def save(url, out, retry=True):
            Image.new("RGB", (900, 900), "red").save(out, "PNG")
            return True
        for target, value in (("search", lambda q, stock="": self.found.get(q, [])), ("_download", save)):
            patcher = mock.patch.object(banks, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("src.llm.generate_json", side_effect=lambda *a, **k: self.answers.pop(0))
        self.model = patcher.start()
        self.addCleanup(patcher.stop)

    def on_screen(self, folder, *keys):
        visuals.save_scenes([{"kind": "arquivo", "query": "", "term": "", "shot": {
            **option(k, licence), "image": "p"}} for k, licence in keys], folder)

    def choose(self, *queries, stock="thing"):
        return banks.choose([{"query": q, "stock": stock, "brief": ""} for q in queries], "s", {}, self.dir)

    def test_follows_the_editor_and_repeats_as_close_up(self):
        self.found = {"a": [option("1"), option("2"), option("3")]}
        self.answers = [{"groups": [{"group": 1, "ranking": [
            {"image": "1C", "focus": [0.2, 9]}, {"image": "1A"}, {"image": "1Z"}]}]}]
        shots = self.choose("a", "a", "a")
        self.assertEqual([s["key"] for s in shots], ["Banco:3", "Banco:1", "Banco:3"])
        self.assertEqual([s["close"] for s in shots], [False, False, True])
        self.assertEqual(shots[0]["focus"], (0.2, 1.0))

    def test_searches_again_when_nothing_is_related(self):
        self.found = {"a": [option("1")], "market": [option("2")]}
        self.answers = [{"groups": [{"group": 1, "ranking": [], "retry": "market"}]},
                        {"groups": [{"group": 1, "ranking": [{"image": "1A"}]}]}]
        self.assertEqual(self.choose("a")[0]["key"], "Banco:2")

    def test_titles_decide_without_a_model(self):
        self.found = {"velcro dog": [option("1", title="A boat"), option("2", title="Velcro strip")]}
        self.model.side_effect = RuntimeError("quota")
        self.assertEqual(self.choose("velcro dog", stock="")[0]["key"], "Banco:2")

    def test_credits_only_when_the_licence_asks(self):
        for name, licence in (("um", "CC BY-SA 4.0"), ("dois", "Public domain")):
            (self.dir / name).mkdir()
            self.on_screen(self.dir / name, (name, licence))
        plan = {"description": "Oi"}
        for _ in range(2):  # a resumed build must not repeat them
            banks.add_credits(plan, [self.dir / "um", self.dir / "dois", self.dir / "nada"])
        self.assertEqual(plan["description"], "Oi\n\nImagens:\num, Ana (CC BY-SA 4.0), Banco")

    def test_a_failing_bank_does_not_stop_the_others(self):
        mock.patch.stopall()
        good, bad = mock.Mock(return_value=[option("1")]), mock.Mock(side_effect=RuntimeError("x"))
        good.__name__ = bad.__name__ = "bank"
        with mock.patch.object(banks, "BANKS", [bad, good]):
            self.assertEqual(len(ORIGINAL_SEARCH("q")), 1)

    def fetch(self):
        def clip(still, seconds, w, h, fps, out, focus):
            out.touch()
        with mock.patch("src.ai_images.ken_burns", clip), mock.patch("builtins.print"), \
                mock.patch.dict("os.environ", {"PEXELS_API_KEY": ""}), \
                mock.patch.object(visuals, "_cache_clip", return_value=False):
            cfg = {"video": {**CONFIG["video"], "ai_image_ratio": 0}}
            visuals.fetch_clips(["x", "y"], 2, cfg, self.dir, archive_queries=["a", "a"])
        return [(s["kind"], s["shot"]["key"]) for s in visuals.load_scenes(self.dir)]

    def test_a_repair_changes_only_the_scene_sent_back(self):
        self.found = {"a": [option("1"), option("2")], "fox": [option("2"), option("3")]}
        self.answers = [{"groups": [{"group": 1, "ranking": [{"image": "1A"}, {"image": "1B"}]}]}]
        self.assertEqual(self.fetch(), [("arquivo", "Banco:1"), ("arquivo", "Banco:2")])
        visuals.redo_scene(self.dir, 1, "fox")
        self.answers = [{"groups": [{"group": 1, "ranking": [{"image": "1A"}]}]}]
        self.assertEqual(self.fetch(), [("arquivo", "Banco:1"), ("arquivo", "Banco:3")])
        self.assertEqual(self.fetch()[1][1], "Banco:3")  # nothing missing: no search, no model

    def test_timeline(self):
        self.on_screen(self.dir, ("1", "CC0"), ("2", "CC0"))
        a, b = visuals.timeline(self.dir, words("um dois três quatro"), 1.7, 0.1, "intro", 10)
        self.assertEqual((a["start"], a["end"], b["end"], a["text"], b["text"]),
                         (10, 10.8, 11.6, "um dois", "três quatro"))


ORIGINAL_SEARCH = banks.search


class FramingTest(unittest.TestCase):
    def test_fills_the_canvas_for_any_shape(self):
        folder = Path(tempfile.mkdtemp())
        for size in ((3000, 900), (700, 2000), (640, 640)):
            Image.new("RGB", size, "teal").save(folder / "in.png")
            for w, h in ((1080, 1920), (1920, 1080)):
                x, y = framing.compose(folder / "in.png", w, h, folder / "o.jpg", focus=(1, 0), close=size[0] == 640)
                with Image.open(folder / "o.jpg") as im:
                    self.assertEqual(im.size, (int(w * framing.SCALE), int(h * framing.SCALE)))
                self.assertTrue(0 < x < 1 and 0 < y < 1)

    def test_trims_a_scan_border(self):
        im = Image.new("RGB", (1000, 1000), "white")
        im.paste(Image.effect_noise((900, 900), 40).convert("RGB"), (50, 50))
        self.assertLess(framing._trim(im).width, 905)


class CaptionsTest(unittest.TestCase):
    def test_phrases_respect_punctuation_and_small_words(self):
        lines = [" ".join(w["word"] for w in p) for p in captions.phrases(
            words("Isso foi mesmo em Estrasburgo, na França. Depois ninguém dançou."), 21)]
        self.assertEqual(lines, ["Isso foi mesmo", "em Estrasburgo,", "na França.", "Depois ninguém dançou."])

    def test_nothing_under_the_title_card(self):
        lines = captions.timeline(words("um dois três quatro cinco seis sete oito nove dez"), CONFIG, "Título")
        self.assertGreaterEqual(lines[0]["start"], captions.HOOK_SECONDS)

    def test_old_config_gets_the_new_look_and_a_chosen_font_stays(self):
        old = {**CONFIG, "captions": {"font": "Arial Black", "font_size": 88}}
        self.assertEqual(captions.style(old)["font"], captions.FONT_NAME)
        chosen = captions.style({**CONFIG, "captions": {"font": "Georgia", "font_size": 50}})
        self.assertEqual((chosen["font"], chosen["size"]), ("Georgia", 50))

    def test_countdown_number(self):
        self.assertEqual(captions.split_hook("#3 Velcro"), ("3", "Velcro"))
        self.assertEqual(captions.split_hook("#Shorts"), ("", "#Shorts"))


if __name__ == "__main__":
    unittest.main()
