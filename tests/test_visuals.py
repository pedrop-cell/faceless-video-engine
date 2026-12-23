"""Pictures, framing and captions. No network: banks and model are stand-ins."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from src import archive_images as banks
from src import captions, framing, scenes, visuals

CONFIG = {"video": {"width": 1080, "height": 1920, "fps": 30, "archive_images": True}}


def words(text: str) -> list:
    return [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.36} for i, w in enumerate(text.split())]


def option(key: str, licence: str = "CC0", title: str = "") -> dict:
    return banks._option("Banco", key, title or key, f"http://x/{key}", "", "Ana", licence)


class ChooseTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.found = {}
        self.answers, self.asked = [], []

        def save(url, out, tries=4):
            Image.new("RGB", (900, 900), "red").save(out, "PNG")
            return True
        for target, value in (("search", self.search), ("_download", save), ("CACHE", self.dir / "cache"),
                              ("subject_images", lambda title: self.found.get(f"article {title}", []))):
            patcher = mock.patch.object(banks, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("src.llm.generate_json", side_effect=lambda *a, **k: self.answers.pop(0))
        self.model = patcher.start()
        self.addCleanup(patcher.stop)

    def search(self, query, asked):
        self.asked.append((query, banks.pixabay in asked))
        return self.found.get(query, [])

    def rank(self, *scenes):
        """An answer of the model: the pictures, by number, for each scene."""
        return {"scenes": [{"scene": n, "ranking": [{"image": f"A{i}"} for i in ranking]}
                           for n, ranking in enumerate(scenes, 1)]}

    def on_screen(self, folder, *keys):
        visuals.save_scenes([{"kind": "arquivo", "query": "", "term": "", "shot": {
            **option(k, licence), "image": "p"}} for k, licence in keys], folder)

    def choose(self, *scenes, **options):
        """scenes: a query, or (subject, query)."""
        scenes = [("", s) if isinstance(s, str) else s for s in scenes]
        with mock.patch("builtins.print"):
            return banks.choose([{"subject": subject, "query": q, "stock": "" if subject else "thing", "show": "",
                                  "text": ""} for subject, q in scenes], {}, self.dir, **options)

    def test_scenes_of_one_subject_show_different_pictures_of_it(self):
        self.found = {"article Rosetta Stone": [option(str(n)) for n in range(1, 8)]}
        self.answers = [self.rank([3, 1], [3, 1], [3, 1], [3, 1])]
        shots = self.choose(*[("Rosetta Stone", "stone")] * 4)
        self.assertEqual([s and (s["key"], s["close"]) for s in shots],
                         [("Banco:3", False), ("Banco:1", False), None, ("Banco:3", True)])
        self.assertEqual(self.asked, [])  # enough of the very thing: nothing else is searched

    def test_stock_photos_never_stand_in_for_a_named_subject(self):
        self.answers = [self.rank([]), self.rank([]), self.rank([])]
        self.choose(("Howard Carter", "howard carter"), "wooden ship")
        self.assertEqual([q for q, stock in self.asked if stock], ["thing"])

    def test_focus_and_unknown_labels(self):
        self.found = {"a": [option("1")]}
        self.answers = [{"scenes": [{"scene": 1, "ranking": [{"image": "A9"}, {"image": "A1", "focus": [0.2, 9]}]}]}]
        self.assertEqual(self.choose("a")[0]["focus"], (0.2, 1.0))

    def test_searches_again_when_nothing_is_related(self):
        self.found = {"a": [option("1")], "market": [option("2")]}
        self.answers = [{"scenes": [{"scene": 1, "ranking": [], "retry": "market"}]}, self.rank([1])]
        self.assertEqual(self.choose("a")[0]["key"], "Banco:2")

    def test_pictures_of_other_parts_are_the_last_choice(self):
        self.found = {"a": [option("1"), option("2")]}
        self.answers = [self.rank([1, 2], [1, 2])]
        self.assertEqual([s["key"] for s in self.choose("a", "a", shown={"Banco:1"})], ["Banco:2", "Banco:1"])

    def test_the_subject_is_safe_even_when_nobody_can_look(self):
        self.found = {"article Pompeii": [option("7", title="Via dell Abbondanza")]}
        self.model.side_effect = RuntimeError("quota")
        self.assertEqual(self.choose(("Pompeii", "ruins"))[0]["key"], "Banco:7")

    def test_a_title_sharing_one_word_is_not_enough(self):
        self.found = {"lisbon earthquake 1755": [option("1", title="Lisbon tram")]}
        self.model.side_effect = RuntimeError("quota")
        self.assertEqual(self.choose("lisbon earthquake 1755"), [None])

    def test_titles_decide_without_a_model(self):
        self.found = {"velcro dog": [option("1", title="A boat"), option("2", title="Velcro on a dog")]}
        self.model.side_effect = RuntimeError("quota")
        self.assertEqual(self.choose("velcro dog")[0]["key"], "Banco:2")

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
        with mock.patch("builtins.print"):
            self.assertEqual(len(ORIGINAL_SEARCH("q", [bad, good])), 1)

    def test_pictures_seen_through_wikipedia_are_told_apart(self):
        info = {"mime": "image/jpeg", "width": 900, "height": 900, "url": "http://x/a.jpg",
                "extmetadata": {"LicenseShortName": {"value": "CC0"}}}
        data = {"query": {"pages": {str(-n): {"title": f"File:{name}.jpg", "imageinfo": [info]}
                                    for n, name in enumerate(["Stone", "Fort", "UK location map"], 1)}}}
        self.assertEqual([o["key"] for o in banks._commons_options(data)],
                         ["Wikimedia Commons:Stone", "Wikimedia Commons:Fort"])

    def test_the_contact_goes_only_to_wikimedia(self):
        with mock.patch.dict("os.environ", {"WIKIMEDIA_CONTACT": "ana@example.com"}):
            self.assertIn("ana@example.com", banks._headers("https://en.wikipedia.org/w/api.php")["User-Agent"])
            for url in ("https://api.openverse.org/v1", "https://wikipedia.org.evil.com/"):
                self.assertNotIn("ana", banks._headers(url)["User-Agent"])

    def fetch(self):
        def clip(still, seconds, w, h, fps, out, focus):
            out.touch()
        with mock.patch("src.ai_images.ken_burns", clip), mock.patch("builtins.print"), \
                mock.patch.dict("os.environ", {"PEXELS_API_KEY": ""}):
            cfg = {"video": {**CONFIG["video"], "ai_image_ratio": 0}}
            shot = {"subject": "", "query": "a", "stock": "x", "show": "a thing"}
            visuals.fetch_clips([shot, shot], [{"start": 0, "end": 2, "text": ""}, {"start": 2, "end": 4, "text": ""}],
                                cfg, self.dir)
        return [(s["kind"], s["shot"]["key"]) for s in visuals.load_scenes(self.dir)]

    def test_a_repair_changes_only_the_scene_sent_back(self):
        self.found = {"a": [option("1"), option("2")], "fox": [option("2"), option("3")]}
        self.answers = [self.rank([1, 2], [1, 2])]
        self.assertEqual(self.fetch(), [("arquivo", "Banco:1"), ("arquivo", "Banco:2")])
        visuals.redo_scene(self.dir, 1, "fox")
        self.answers = [self.rank([1])]  # 2 was turned down, so 3 is the first option
        self.assertEqual(self.fetch(), [("arquivo", "Banco:1"), ("arquivo", "Banco:3")])
        self.assertEqual(self.fetch()[1][1], "Banco:3")  # nothing missing: no search, no model

    def test_a_scene_without_a_good_picture_stays_on_the_one_beside_it(self):
        self.found = {"a": [option("1"), option("2")]}
        self.answers = [self.rank([1], [2])]
        self.fetch()
        visuals.redo_scene(self.dir, 1, give_up=True)
        self.assertEqual(self.fetch(), [("arquivo", "Banco:1"), ("repetida", "Banco:1")])

    def test_timeline(self):
        self.on_screen(self.dir, ("1", "CC0"), ("2", "CC0"))
        cuts = [{"start": 0, "end": 0.8, "text": "um dois"}, {"start": 0.8, "end": 1.7, "text": "três"}]
        a, b = visuals.timeline(self.dir, cuts, "intro", 10)
        self.assertEqual((a["start"], a["end"], b["end"], a["text"], b["title"]), (10, 10.8, 11.7, "um dois", "2"))


class ScenesTest(unittest.TestCase):
    TEXT = ("Em 1518 uma mulher saiu de casa e começou a dançar. Não havia música nenhuma, e ela dançou por seis dias. "
            "Uma semana depois eram trinta pessoas na praça. O governo contratou músicos, achando que ajudaria.")

    def test_pictures_change_between_ideas(self):
        spoken = words(self.TEXT)
        cuts = scenes.split(spoken, 16, 4)
        self.assertEqual(" ".join(c["text"] for c in cuts), self.TEXT)
        self.assertEqual((cuts[0]["start"], cuts[-1]["end"]), (0, 16))
        self.assertTrue(all(a["end"] == b["start"] for a, b in zip(cuts, cuts[1:])))
        self.assertTrue(all(c["text"][-1] in ".,;" for c in cuts), [c["text"] for c in cuts])
        self.assertTrue(all(2 <= c["end"] - c["start"] <= 6.5 for c in cuts))

    def test_text_without_punctuation_and_a_single_word(self):
        self.assertGreater(len(scenes.split(words("a " * 60), 24, 4)), 3)
        self.assertEqual(len(scenes.split(words("oi"), 1, 4)), 1)

    def test_each_scene_is_directed_and_a_new_narration_starts_over(self):
        folder = Path(tempfile.mkdtemp())
        answer = {"scenes": [{"n": "1", "query": "Strasbourg", "stock": "woman dancing", "show": "a woman"}]}

        def part(text):
            return {"dir": folder, "about": "Epidemia", "words": words(text), "seconds": 16}
        with mock.patch("src.llm.generate_json", return_value=answer) as model:
            first, again = part(self.TEXT), part(self.TEXT)
            scenes.plan([first], "T", CONFIG)
            self.assertEqual({s["query"] for s in first["shots"]}, {"Strasbourg"})  # scenes it forgot follow the last
            self.assertEqual(len(first["shots"]), len(first["scenes"]))
            scenes.plan([again], "T", CONFIG)
            self.assertEqual((model.call_count, again["shots"]), (1, first["shots"]))
            visuals.save_scenes([None], folder)
            scenes.plan([part("Outro texto, bem diferente.")], "T", CONFIG)
            self.assertEqual((model.call_count, visuals.load_scenes(folder)), (2, []))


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
