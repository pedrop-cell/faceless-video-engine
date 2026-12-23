"""Offline tests of the agent team: no network, no keys, no real data touched.
Run with:  python -m unittest discover -s tests -t ."""
import hashlib
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

import app as app_module
from src import llm, script_gen, visuals
from team import common, creation, fixer, guard, manager, quality, repair, research, review, sources, uninstall, writer
from team.store import Store

CONFIG = json.loads(common.CONFIG_EXAMPLE.read_text(encoding="utf-8-sig"))
CTA = CONFIG["editorial"]["cta"]
GOOD = review.report([])
BAD = review.report([review.problem("grave", "fato", "Data errada")])


def short_plan(script="Uma história real. Ela aconteceu em 1518."):
    return {"topic": "t", "title": "Título", "script": f"{script} {CTA}", "tags": [], "description": ""}


def long_plan():
    part = {"script": "Uma frase com cinco palavras."}
    return {"title": "T", "intro": dict(part), "items": [dict(part, name="A"), dict(part, name="B")],
            "outro": {"script": f"Fim. {CTA}"}}


class ProductionTest(unittest.TestCase):
    """The Gestor taking one video through every team."""

    def setUp(self):
        self.store = Store(":memory:")
        self.boss = manager.Manager(self.store)
        self.builds = 0
        patches = [
            mock.patch.object(manager, "load_config", lambda: CONFIG),
            mock.patch.object(manager.Manager, "_prepare", lambda self: None),
            mock.patch.object(manager, "log_error", lambda where: "erro de teste"),
            mock.patch.object(research, "dossier", lambda *a: {"text": "fatos", "links": []}),
            mock.patch.object(writer, "write_plan", lambda v, c, *a: short_plan()),
            mock.patch.object(writer, "rewrite", lambda plan, *a: {**plan, "fixed": True}),
            mock.patch.object(writer, "learn_pace"),
            mock.patch.object(creation, "record", lambda *a: 45.0),
            mock.patch.object(creation, "produce", self.produce),
            mock.patch.object(creation, "storyboard", lambda *a: [{"kind": "arquivo", "part": "", "index": 0}]),
            mock.patch.object(review, "check_pictures", lambda v, c: GOOD),
            mock.patch.object(quality, "_product", lambda v, c: ([], "")),
            mock.patch.object(review, "review_script", lambda v, c: GOOD),
            mock.patch.object(review, "review_video", lambda v, c: GOOD),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def produce(self, video, on_line, cancelled):
        self.builds += 1
        return {"file": "x.mp4", "plan": video["data"]["plan"], "scenes": []}

    def run_one(self, **data):
        video_id = self.boss.order("short", "tema", **data)
        self.boss._production_loop()
        return self.store.video(video_id)

    def test_happy_path_stops_at_the_person(self):
        video = self.run_one()
        self.assertEqual((video["status"], self.builds), ("waiting", 1))
        self.assertEqual(self.boss.busy, {})

    def test_bad_script_is_corrected_before_building(self):
        verdicts = iter([BAD, GOOD])
        with mock.patch.object(review, "review_script", lambda v, c: next(verdicts)):
            video = self.run_one()
        self.assertTrue(video["data"]["plan"]["fixed"])
        self.assertEqual((video["status"], self.builds), ("waiting", 1))

    def test_a_correction_that_does_not_answer_does_not_stop_the_video(self):
        with mock.patch.object(review, "review_script", lambda v, c: BAD), \
                mock.patch.object(writer, "rewrite", side_effect=RuntimeError("fora do ar")):
            self.assertEqual(self.run_one()["status"], "waiting")

    def test_hopeless_script_and_video_still_end_with_the_person(self):
        with mock.patch.object(review, "review_script", lambda v, c: BAD), \
                mock.patch.object(review, "review_video", lambda v, c: BAD):
            video = self.run_one()
        # nothing the team can repair in it, so building the same thing again would be a waste
        self.assertEqual((video["status"], self.builds), ("waiting", 1))
        self.assertFalse(video["data"]["video_review"]["passed"])

    def defect(self, severity="medio", scene=0):
        return review.report([review.problem(severity, "imagem", f"Cena {scene} errada", action="cena",
                                             scenes=[scene], search="cat")])

    def product(self, *rounds):
        """What Qualidade sees in the finished video each time it gets there."""
        rounds = iter(rounds)
        return mock.patch.object(quality, "_product", lambda v, c: (next(rounds), ""))

    def test_quality_sends_a_scene_back_to_the_video_team(self):
        bad = {**review.problem("grave", "imagem", "Foto genérica", action="cena", scenes=[0]), "team": "video"}
        with self.product([bad], []), mock.patch.object(creation, "repair", return_value=True) as repair:
            video = self.run_one()
        self.assertEqual((video["status"], self.builds, repair.call_count), ("waiting", 2, 1))
        self.assertEqual([f["where"] for f in video["data"]["fixes"]], ["qualidade"])
        self.assertTrue(video["data"]["quality"]["passed"])

    def test_quality_sends_the_text_back_and_the_video_is_made_again(self):
        bad = {**review.problem("grave", "produto", "Não cumpre o título"), "team": "roteiro"}
        with self.product([bad], []), \
                mock.patch.object(writer, "rewrite", lambda plan, *a: {**plan, "script": "Outra história real."}):
            video = self.run_one()
        self.assertEqual((video["status"], self.builds, video["data"]["plan"]["script"]),
                         ("waiting", 2, "Outra história real."))
        self.assertEqual(self.store.get("lessons"), ["Não cumpre o título"])

    def test_quality_gives_up_and_says_so(self):
        bad = {**review.problem("grave", "imagem", "Foto genérica", action="cena", scenes=[0]), "team": "video"}
        with self.product(*[[bad]] * 9), mock.patch.object(creation, "repair", return_value=True):
            video = self.run_one()
        self.assertEqual((video["status"], self.builds), ("waiting", 1 + manager.MAX_RETURNS))
        self.assertFalse(video["data"]["quality"]["passed"])

    def test_no_picture_is_built_before_the_editors_approve_it(self):
        verdicts = iter([self.defect("grave")] * manager.MAX_PICTURES)
        with mock.patch.object(review, "check_pictures", lambda v, c: next(verdicts)), \
                mock.patch.object(creation, "repair", return_value=True) as repair:
            video = self.run_one()
        self.assertEqual((video["status"], self.builds), ("waiting", 1))
        self.assertEqual([c.kwargs["give_up"] for c in repair.call_args_list], [False, False, True])

    def test_defects_are_repaired_without_asking(self):
        verdicts = iter([self.defect("leve"), GOOD])
        with mock.patch.object(review, "review_video", lambda v, c: next(verdicts)), \
                mock.patch.object(creation, "repair", return_value=True) as repair:
            video = self.run_one()
        self.assertEqual((video["status"], self.builds, repair.call_count), ("waiting", 2, 1))
        self.assertEqual([f["problem"] for f in video["data"]["fixes"]], ["Cena 0 errada"])

    def test_repairs_stop_and_only_what_was_solved_is_claimed(self):
        verdicts = iter([self.defect(scene=1)] + [self.defect(scene=2)] * 9)
        with mock.patch.object(review, "review_video", lambda v, c: next(verdicts)), \
                mock.patch.object(creation, "repair", return_value=True):
            video = self.run_one()
        self.assertEqual((video["status"], self.builds), ("waiting", 1 + manager.MAX_REPAIRS + manager.MAX_RETURNS))
        self.assertEqual([f["problem"] for f in video["data"]["fixes"]], ["Cena 1 errada"])

    def test_failed_repair_keeps_the_finished_video(self):
        def produce(video, *args):
            if video["data"].get("repairing"):
                raise creation.BuildFailed("sem internet")
            return self.produce(video, *args)
        with mock.patch.object(review, "review_video", lambda v, c: self.defect()), \
                mock.patch.object(creation, "repair", return_value=True), \
                mock.patch.object(creation, "produce", produce):
            video = self.run_one()
        self.assertEqual((video["status"], video["data"]["file"], video["data"]["fixes"]), ("waiting", "x.mp4", []))

    def test_a_correction_that_makes_the_script_worse_is_dropped(self):
        worse = review.report([review.problem("grave", "fato", "a"), review.problem("medio", "ritmo", "b")])
        verdicts = iter([BAD, worse])
        with mock.patch.object(review, "review_script", lambda v, c: next(verdicts)):
            video = self.run_one()
        self.assertNotIn("fixed", video["data"]["plan"])
        self.assertEqual((video["data"]["fixes"], len(video["data"]["script_review"]["problems"])), ([], 1))

    def test_failure_then_retry_keeps_finished_steps(self):
        with mock.patch.object(creation, "produce", side_effect=RuntimeError("sem internet")):
            video = self.run_one()
        self.assertEqual(video["status"], "failed")
        self.assertTrue(self.boss.retry(video["id"]))
        with mock.patch.object(writer, "write_plan", side_effect=AssertionError("roteiro refeito")):
            self.boss._production_loop()
        self.assertEqual(self.store.video(video["id"])["status"], "waiting")

    def test_requested_changes_rewrite_and_rebuild(self):
        video = self.run_one()
        self.assertTrue(self.boss.revise(video["id"], "mais humor"))
        self.boss._production_loop()
        video = self.store.video(video["id"])
        self.assertTrue(video["data"]["plan"]["fixed"])
        self.assertNotIn("feedback", video["data"])
        self.assertEqual((video["status"], self.builds), ("waiting", 2))

    def test_script_is_adjusted_until_the_voice_lasts_what_was_asked(self):
        lengths, checks = iter([20.0, 60.0, 44.0]), []
        with mock.patch.object(creation, "record", lambda *a: next(lengths)), \
                mock.patch.object(review, "review_script", lambda v, c: checks.append(1) or GOOD), \
                mock.patch.object(writer, "fit_length", lambda plan, *a: {**plan, "script": plan["script"] + " x"}):
            video = self.run_one()
        self.assertEqual((video["data"]["plan"]["script"][-4:], video["data"]["seconds"], self.builds), (" x x", 44.0, 1))
        self.assertEqual(len(checks), 2)  # the new sentences were checked too

    def test_the_voice_makes_up_the_last_seconds(self):
        lengths = iter([52.0, 45.0])
        with mock.patch.object(creation, "record", lambda *a: next(lengths)), \
                mock.patch.object(writer, "fit_length", lambda plan, *a: plan):  # nothing more to cut
            video = self.run_one()
        self.assertEqual((video["data"]["plan"]["rate_shift"], video["data"]["seconds"]), (12, 45.0))

    def test_waits_for_the_daily_limit_instead_of_writing_badly(self):
        limit = llm.DailyLimit(time.time() + 3600)
        with mock.patch.object(writer, "write_plan", side_effect=limit) as write:
            video = self.run_one()
            self.boss._production_loop()
        self.assertEqual((video["status"], write.call_count), ("queued", 1))
        self.assertIn("limite grátis", video["error"])
        self.store.set("paused_until", time.time() - 1)
        self.boss._production_loop()
        self.assertEqual(self.store.video(video["id"])["status"], "waiting")

    def test_remake_starts_from_the_research(self):
        video = self.run_one()
        self.assertTrue(self.boss.remake(video["id"]))
        self.assertEqual(self.store.video(video["id"])["data"], {})
        self.boss._production_loop()
        self.assertEqual((self.store.video(video["id"])["status"], self.builds), ("waiting", 2))

    def test_cancel_while_working(self):
        def cancelled_build(video, on_line, cancelled):
            self.boss.cancel(video["id"])
            self.assertTrue(cancelled.is_set())
            raise creation.Cancelled()
        with mock.patch.object(creation, "produce", cancelled_build):
            self.assertEqual(self.run_one()["status"], "cancelled")

    def test_restart_resumes_work_but_never_resends_an_upload(self):
        a, b = self.boss.order("short", "a"), self.boss.order("short", "b")
        self.store.update_video(a, status="working")
        self.store.update_video(b, status="uploading")
        manager.Manager(self.store)
        self.assertEqual(self.store.video(a)["status"], "queued")
        self.assertEqual(self.store.video(b)["status"], "approved")

    def test_approval_uploads_exactly_once(self):
        video = self.run_one()
        sent = []

        def upload_video(*args, **kwargs):
            sent.append(1)
            return "https://www.youtube.com/shorts/x"
        with mock.patch.object(manager, "upload") as up, mock.patch.object(script_gen, "mark_uploaded"):
            up.TOKEN_FILE.exists.return_value = True
            up.upload_video = upload_video
            self.assertTrue(self.boss.approve(video["id"]))
            self.assertFalse(self.boss.approve(video["id"]))
            self.assertFalse(self.boss.publish(video["id"]))
            for _ in range(100):
                if self.store.video(video["id"])["status"] == "published":
                    break
                time.sleep(0.02)
        self.assertEqual((self.store.video(video["id"])["status"], len(sent)), ("published", 1))

    def test_autopilot_respects_quota_and_review_queue(self):
        for fmt, score in (("short", 9), ("short", 5), ("long", 7)):
            self.store.add_topic(f"{fmt} {score}", fmt, score, {})
        with mock.patch.object(manager, "has_key", lambda: True):
            self.assertIsNone(self.boss.autopilot_choice())  # off by default
            self.store.set("settings", {"autopilot": True})
            kinds = []
            while (choice := self.boss.autopilot_choice()):
                kinds.append(choice[1])
                self.boss.order_topic(*choice, origin="auto")
            self.assertEqual(kinds, ["long", "short"])
            self.assertEqual(self.store.topics()[0]["score"], 5)
            self.store.set("settings", {"autopilot": True, "shorts_per_day": 3, "max_waiting": 1})
            self.assertIsNotNone(self.boss.autopilot_choice())
            self.store.update_video(1, status="waiting")
            self.assertIsNone(self.boss.autopilot_choice())


class ResearchTest(unittest.TestCase):
    def test_repeats_are_recognised(self):
        used = ["A epidemia de dança de 1518 em Estrasburgo"]
        self.assertTrue(research.is_repeat("Epidemia de dança em Estrasburgo, 1518", used))
        self.assertFalse(research.is_repeat("A Revolta da Vacina no Rio de Janeiro", used))

    def test_links_come_from_signals_and_no_signal_means_low_trend(self):
        store = Store(":memory:")
        signals = [{"source": "Google Trends", "text": "filme novo", "url": "https://a", "weight": 1}]
        answer = {"topics": [
            {"title": "Tesouro inca escondido", "format": "short", "trend": 10, "niche": 10, "curiosity": 10, "signals": [1, 99]},
            {"title": "Oito invenções acidentais", "format": "long", "trend": 10, "niche": 10, "curiosity": 10, "signals": []}]}
        with mock.patch.object(research.sources, "gather", lambda c: (list(signals), {"Google Trends": "ok"})), \
                mock.patch.object(llm, "search_web", side_effect=RuntimeError), \
                mock.patch.object(script_gen, "load_history", lambda: []), \
                mock.patch.object(llm, "generate_json", lambda *a, **k: answer):
            self.assertEqual(research.run(store, CONFIG), 2)
            self.assertEqual(research.run(store, CONFIG), 0)  # same ideas again: nothing new
        first, second = store.topics()
        self.assertEqual([e["url"] for e in first["data"]["evidence"]], ["https://a"])
        self.assertEqual((first["score"], second["data"]["scores"]["trend"]), (10.0, 3.0))


class DossierTest(unittest.TestCase):
    def test_each_chapter_brings_its_own_sources(self):
        def article(title, lang, size):
            return None if title == "Nada" else {"title": title, "url": f"http://{lang}/{title}", "lang": lang,
                                                 "text": f"fatos de {title} " * 400, "en": "Velcro"}
        plan = {"format": "lista", "chapters": [
            {"name": "Sem fonte", "wiki_pt": "Nada"}, {"name": "Velcro", "wiki_pt": "Velcro", "focus": "o cachorro"},
            {"name": "Outro", "wiki_pt": "Outro"}]}
        config = {**CONFIG, "longform": {"items_count": 2}}
        with mock.patch.object(sources, "wikipedia_article", article), \
                mock.patch.object(sources, "wikipedia_extracts", return_value=[]), \
                mock.patch.object(llm, "search_web", side_effect=RuntimeError), \
                mock.patch.object(llm, "generate_json", return_value=plan):
            found = research.dossier("Invenções", "", "long", config)
        self.assertEqual([c["name"] for c in found["chapters"]], ["Velcro", "Outro"])
        self.assertEqual((found["format"], found["chapters"][0]["wiki"]), ("lista", "Velcro"))
        self.assertIn("fatos de Outro", found["text"])


def spoken(n: int) -> str:
    return " ".join(["palavra"] * n) + "."


class ScriptTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(writer, "PACE_FILE", Path(tempfile.mkdtemp()) / "pace.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, *answers):
        replies = iter(answers)
        return mock.patch.object(llm, "generate_json", lambda *a, **k: next(replies))

    def test_one_broken_block_does_not_lose_the_good_ones(self):
        plan = long_plan()
        with self.answer({"blocks": {"2": "Seis palavras novas neste bloco aqui.", "3": "curto", "9": "x", "4": 5}}):
            new = writer.rewrite(plan, CONFIG, [review.problem("medio", "ritmo", "lento")])
        self.assertEqual([i["script"] for i in new["items"]],
                         ["Seis palavras novas neste bloco aqui.", plan["items"][1]["script"]])
        self.assertTrue(new["outro"]["script"].endswith(CTA))

    def test_correction_may_change_the_title(self):
        with self.answer({"title": "Um título bem melhor"}):
            fixed = writer.rewrite({**short_plan(), "title": "Ruim #Shorts"}, CONFIG,
                                   [review.problem("medio", "titulo", "fraco")])
        self.assertEqual(fixed["title"], "Um título bem melhor #Shorts")

    def test_pace_is_learned_from_the_recording(self):
        writer.learn_pace({"script": spoken(100)}, 50, CONFIG)
        self.assertEqual(writer.pace(CONFIG), 2.0)
        writer.learn_pace({"script": spoken(100)}, 1, CONFIG)  # a broken recording
        self.assertEqual(writer.pace(CONFIG), 2.0)
        self.assertEqual(sum(writer.word_goals(1, "short", CONFIG)), 90)

    def test_length_is_brought_to_what_was_asked(self):
        config = {**CONFIG, "longform": {"target_minutes": 4}}
        goals = writer.word_goals(4, "long", config)
        self.assertAlmostEqual(sum(goals), 4 * 60 * writer.DEFAULT_PACE, delta=2)
        plan = {**long_plan(), "intro": {"script": spoken(goals[0])}}
        # the first answer misses one block: it is measured, and asked for again
        with self.answer({"blocks": {"2": spoken(goals[1]), "3": spoken(60), "4": spoken(goals[3]), "1": "fora"}},
                         {"blocks": {"3": spoken(goals[2])}}):
            new = writer.fit_length(plan, "long", config, "")
        total = sum(len(p["script"].split()) for _, p in common.script_parts(new))
        self.assertLess(abs(total - sum(goals)), 0.05 * sum(goals))

    def test_writes_a_long_story_in_parts(self):
        chapters = [{"name": n, "focus": "f", "sources": [], "wiki": n} for n in "AB"]
        video = {"kind": "long", "topic": "Tema", "data": {"dossier": {"format": "historia", "chapters": chapters, "text": "x"}}}
        good = {"title": "T", "blocks": ["um", "dois", "três", "quatro"], "playlist": "inventada"}
        with self.answer({"blocks": ["só um"]}, good), mock.patch.object(writer, "fit_length", lambda plan, *a: plan):
            plan = writer.write_plan(video, CONFIG)
        self.assertEqual([(i["name"], i["script"], i["wiki"]) for i in plan["items"]], [("A", "dois", "A"), ("B", "três", "B")])
        self.assertEqual((plan["format"], plan["playlist"]), ("historia", CONFIG["playlists"][0]))
        self.assertEqual(plan["outro"]["script"], f"quatro {CTA}")


class QualityTest(unittest.TestCase):
    def check(self, title="Um título", **plan):
        return [p["problem"] for p in quality.check_script({"data": {"plan": {**long_plan(), "title": title, **plan}}})]

    def test_counts_what_the_title_promises(self):
        for title, count in (("15 Descobertas Arqueológicas Que Mudaram a História", 15), ("As 7 maravilhas", 7),
                             ("20 anos no deserto", 0), ("Julho de 1518", 0), ("3 mil soldados de barro", 0)):
            self.assertEqual(common.promised(title), count, title)
        self.assertIn("promete 15", self.check("15 descobertas incríveis", format="lista")[0])

    def test_english_and_symbols_never_reach_the_voice(self):
        self.assertEqual(self.check(), [])
        self.assertIn("inglês", self.check(intro={"script": "They found the tomb of the king in the valley."})[0])
        self.assertIn("símbolos", self.check(intro={"script": "Uma **grande** tumba."})[0])
        self.assertEqual(self.check(intro={"script": "Howard Carter foi ao Metropolitan Museum of Art em 1922."}), [])

    def test_too_many_stock_photos_go_back(self):
        scenes = [{"kind": "arquivo", "bank": "Pixabay" if i < 4 else "The Met"} for i in range(10)]
        video = {"data": {"plan": short_plan(), "scenes": scenes, "dossier": {"text": "x"}}}
        self.assertEqual([(p["team"], p["scenes"]) for p in quality._process(video, {})], [("video", [0, 1, 2, 3])])


class VerdictTest(unittest.TestCase):
    def scenes(self, n, severity="grave"):
        return [review.problem(severity, "imagem", "x", action="cena", scenes=[i]) for i in range(n)]

    def test_a_few_wrong_pictures_do_not_zero_a_long_video(self):
        verdict = review.report(self.scenes(5), scenes=100)
        self.assertEqual((verdict["score"], verdict["passed"]), (9.5, True))
        self.assertFalse(review.report(self.scenes(30), scenes=100)["passed"])
        self.assertEqual(review.report(self.scenes(10), scenes=10)["score"], 0)

    def test_what_ruins_the_whole_video_still_fails_it(self):
        self.assertFalse(review.report([review.problem("grave", "audio", "sem som")], scenes=100)["passed"])
        self.assertFalse(BAD["passed"])
        self.assertTrue(review.report([review.problem("leve", "x", "y")])["passed"])

    def test_only_proven_errors_are_grave(self):
        raw = {"problems": [
            {"type": "fato", "severity": "grave", "quote": "em 1518", "source": "aconteceu em julho de 1519", "problem": "a"},
            {"type": "fato", "severity": "grave", "quote": "em 1518", "source": "inventei esta fonte agora", "problem": "b"},
            {"type": "ritmo", "severity": "medio", "quote": "frase que não existe", "problem": "c"}]}
        kept = review._proven(raw, "Foi em 1518.", "Isso aconteceu em julho de 1519.")["problems"]
        self.assertEqual([(p["problem"], p["severity"]) for p in kept], [("a", "grave"), ("b", "medio")])


class RestartTest(unittest.TestCase):
    def test_finds_the_old_app_in_any_windows_language(self):
        out = ("  TCP    0.0.0.0:135            0.0.0.0:0              OUVINDO         900\n"
               "  TCP    127.0.0.1:50001        127.0.0.1:8765         ESTABELECIDO    777\n"
               "  TCP    127.0.0.1:8765         127.0.0.1:50001        ESTABELECIDO    4321\n"
               "  TCP    127.0.0.1:8765         0.0.0.0:0              OUVINDO         4321\n")
        self.assertEqual(app_module.find_listener(out, 8765), 4321)
        self.assertIsNone(app_module.find_listener(out, 876))

    def test_an_upload_is_never_interrupted(self):
        busy = mock.Mock()
        busy.json.return_value = {"videos": [{"status": "uploading"}]}
        with mock.patch.object(app_module, "requests") as web, mock.patch.object(app_module.time, "sleep"), \
                mock.patch("builtins.print"):
            web.RequestException = OSError
            web.get.return_value = busy
            self.assertFalse(app_module.replace_running("http://x", 1))
            web.post.assert_not_called()


class RepairTest(unittest.TestCase):
    """What creation.repair undoes in the kept working files."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        patcher = mock.patch.object(creation, "LIBRARY", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.part = self.dir / "1" / "work" / "item_2"
        self.part.mkdir(parents=True)
        for name in ("item_2.mp4", "words.json"):
            (self.part / name).touch()
        visuals.save_scenes([{"kind": "arquivo", "query": "a", "term": "dog", "shot": {"key": k}} for k in "xy"], self.part)
        self.video = {"id": 1, "data": {"file": str(self.dir / "1" / "video.mp4"), "scenes": [
            {"part": "intro", "index": 0}, {"part": "item_2", "index": 0}, {"part": "item_2", "index": 1}]}}

    def test_one_scene(self):
        self.assertTrue(creation.repair(self.video, [{"action": "cena", "scenes": [2], "search": "red fox"}]))
        self.assertEqual([bool(s) for s in visuals.load_scenes(self.part)], [True, False])
        self.assertEqual(visuals.load_fixes(self.part), {"rejected": ["y"], "queries": {"1": "red fox"}, "neighbour": []})
        self.assertFalse((self.part / "item_2.mp4").exists())
        self.assertTrue((self.part / "words.json").exists())

    def test_sound_alone_needs_no_rebuild(self):
        with mock.patch.object(creation, "_normalize_sound") as louder:
            self.assertFalse(creation.repair(self.video, [{"action": "volume"}]))
        louder.assert_called_once()
        self.assertTrue((self.part / "item_2.mp4").exists())


class FixerTest(unittest.TestCase):
    """The code team changing the program, in a small stand-in project."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for name in ("src", "team", "tests"):
            (self.root / name).mkdir()
            (self.root / name / "__init__.py").touch()
        (self.root / "src" / "m.py").write_bytes(b"def half(n):\r\n    return n / 0\r\n\r\n\r\nOK = 1\r\n")
        for name in ("run_daily", "run_weekly", "app"):
            (self.root / f"{name}.py").write_text("import src.m\n")
        (self.root / "tests" / "test_m.py").write_text(
            "import unittest\nfrom src import m\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
            "        self.assertEqual(m.OK, 1)\n")
        for name, value in (("ROOT", self.root), ("BACKUPS", self.root / "data" / "b")):
            patcher = mock.patch.object(fixer, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = Store(":memory:")
        self.store.report_issue("registro:k", "registro", "medio", "ZeroDivisionError", "x", "", "src/m.py")
        self.before = self.read()

    def read(self):
        return (self.root / "src" / "m.py").read_bytes()

    def run_fix(self, old, new, good=True):
        answers = iter([{"why": "Dividia por zero.", "edits": [{"old": old, "new": new}]}, {"good": good}])
        with mock.patch.object(llm, "generate_json", lambda *a, **k: next(answers)):
            return fixer.fix_all(self.store, CONFIG)

    def test_fixes_keeps_line_endings_and_undoes(self):
        self.assertEqual(self.run_fix("    return n / 0", "    return n / 2"), 1)
        self.assertEqual(self.read(), self.before.replace(b"/ 0", b"/ 2"))
        self.assertEqual(self.store.issues(), [])
        fixer.undo(self.store, fixer.patches(self.store)[0]["id"])
        self.assertEqual(self.read(), self.before)
        self.store.report_issue("registro:k", "registro", "medio", "ZeroDivisionError", "x", "", "src/m.py")
        self.assertEqual(fixer.fix_all(self.store, CONFIG), 0)  # undone by the person: not again

    def test_refuses_what_is_not_safe(self):
        for old, new, good in (("OK = 1", "OK = 2", True),  # breaks a test
                               ("    return n / 0", "    return missing", True),  # undefined name
                               ("    return n / 0", "    return n / 2", False),  # second opinion says no
                               ("    return n / 0", "    import subprocess", True),
                               ("    return n / 0", "\n".join("    n = 1" for _ in range(60)), True),
                               ("not there", "x", True)):
            self.store.set("fix_tried", {})
            self.assertEqual(self.run_fix(old, new, good), 0, new)
            self.assertEqual((self.read(), fixer.patches(self.store)), (self.before, []))

    def test_never_leaves_the_program_folder(self):
        for name in ("../x.py", "tests/test_m.py", "team/fixer.py", "src/none.py", "/etc/passwd"):
            self.assertFalse(fixer._allowed(name), name)

    def test_update_puts_back_only_what_the_new_version_did_not_touch(self):
        self.run_fix("    return n / 0", "    return n / 2")
        done = mock.Mock(returncode=0)
        (self.root / ".git").mkdir()
        with mock.patch.object(fixer, "run", return_value=done), mock.patch.object(fixer.shutil, "which", return_value="git"):
            fixer.update(self.store)
            self.assertIn(b"/ 2", self.read())

            def pull(args, **kwargs):
                if "pull" in args:
                    self.assertEqual(self.read(), self.before)  # git must find its own file
                    (self.root / "src" / "m.py").write_bytes(b"OK = 1\n")
                return done
            with mock.patch.object(fixer, "run", pull):
                fixer.update(self.store)
        self.assertEqual((self.read(), fixer.patches(self.store)[0]["status"]), (b"OK = 1\n", "replaced"))


class GuardTest(unittest.TestCase):
    def test_same_failure_is_one_issue_and_old_ones_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = ('[{}] FAILED:\nTraceback (most recent call last):\n  File "' + str(common.ROOT / "src" / "tts.py")
                     + '", line 5, in x\nRuntimeError: falha no trecho {}\n')
            (Path(tmp) / "2026-01.log").write_text(
                entry.format("2026-01-10 10:00:00", 1) + entry.format("2026-01-10 11:00:00", 2)
                + entry.format("2025-12-01 11:00:00", 3).replace("Runtime", "Value"), encoding="utf-8")
            with mock.patch.object(guard, "LOG_DIR", Path(tmp)):
                found = guard.log_errors(datetime(2026, 1, 11))
        self.assertEqual([(f[3], f[4]) for f in found], [("src/tts.py", 5)])

    def test_fixed_issues_close_and_ignored_stay_ignored(self):
        store = Store(":memory:")
        self.assertTrue(store.report_issue("a", "s", "grave", "A"))
        self.assertFalse(store.report_issue("a", "s", "grave", "A"))
        store.resolve_missing("s", set())
        self.assertEqual(store.issues(), [])
        self.assertTrue(store.report_issue("a", "s", "grave", "A"))
        store.set_issue_status(1, "ignored")
        store.report_issue("a", "s", "grave", "A")
        self.assertEqual(store.issues(), [])

    def test_new_reading_rules_drop_old_suspicions_only(self):
        store = Store(":memory:")
        store.report_issue("a", "leitura:run_daily.py", "medio", "suspeita antiga")
        store.report_issue("b", "registro", "medio", "erro real")
        with mock.patch.object(guard, "_files", lambda: []):
            guard.review_next_file(store, CONFIG)
        self.assertEqual([i["title"] for i in store.issues()], ["erro real"])

    def test_invented_bugs_are_dropped(self):
        store = Store(":memory:")
        with tempfile.TemporaryDirectory(dir=common.ROOT / "tests") as tmp:
            file = Path(tmp) / "x.py"
            file.write_text("value = compute()\n" * 20, encoding="utf-8")
            answer = {"bugs": [{"line": "value = compute()", "title": "real"},
                               {"line": "not in the file()", "title": "inventado"}]}
            replies = iter([answer, {"real": True}])
            with mock.patch.object(guard, "_files", lambda: [file]), \
                    mock.patch.object(llm, "generate_json", lambda *a, **k: next(replies)):
                self.assertEqual(guard.review_next_file(store, CONFIG)[1], 1)
                self.assertIsNone(guard.review_next_file(store, CONFIG))  # unchanged: not read again

            # a changed file is read again, and a claim the sceptic rejects closes the issue
            file.write_text("value = compute()\n" * 21, encoding="utf-8")
            replies = iter([answer, {"real": False}])
            with mock.patch.object(guard, "_files", lambda: [file]), \
                    mock.patch.object(llm, "generate_json", lambda *a, **k: next(replies)):
                self.assertEqual(guard.review_next_file(store, CONFIG)[1], 0)
            self.assertEqual(store.issues(), [])


class LlmTest(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.dict("os.environ", GEMINI_API_KEY="AIzaSecret"),
                        mock.patch.object(llm, "LIMITS_FILE", Path(tempfile.mkdtemp()) / "limits.json"),
                        mock.patch.object(llm.time, "sleep"), mock.patch.object(llm, "_pollinations", lambda p: "ok")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, reply, **options):
        def post(url, **_):
            self.asked.append(url)
            return reply(url)
        self.asked = []
        with mock.patch.object(llm.requests, "post", post):
            return llm.generate("oi", CONFIG, **options)

    @staticmethod
    def good(url):
        return mock.Mock(status_code=200, json=lambda: {"candidates": [{"content": {"parts": [{"text": url}]}}]})

    @staticmethod
    def used_up(url):
        return mock.Mock(status_code=429, text='"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"')

    def test_key_stays_out_of_urls_and_refusals_are_not_retried(self):
        self.assertEqual(self.ask(lambda url: mock.Mock(status_code=400, text="API key not valid")), "ok")
        self.assertNotIn("AIzaSecret", str(self.asked))
        self.assertEqual(len(self.asked), len(set(self.asked)))

    def test_good_models_write_and_light_ones_do_the_rest(self):
        self.assertIn(llm.WRITERS[0], self.ask(self.good, best=True))
        self.assertIn(llm.WORKERS[0], self.ask(self.good))

    def test_a_used_up_model_is_not_asked_again_today(self):
        first = llm.WRITERS[0]
        self.assertIn(llm.WRITERS[1], self.ask(
            lambda url: self.used_up(url) if first in url else self.good(url), best=True))
        self.ask(self.good, best=True)
        self.assertNotIn(first, str(self.asked))
        with self.assertRaises(llm.DailyLimit):
            self.ask(self.used_up, best=True, strict=True)
        self.assertNotIn(llm.WORKERS[0], str(self.asked))

    def test_the_minute_limit_is_waited_out(self):
        replies = iter([mock.Mock(status_code=429, text='"retryDelay": "31s"'), None])
        self.ask(lambda url: next(replies) or self.good(url))
        llm.time.sleep.assert_called_once_with(32)

    def test_reset_time(self):
        self.assertEqual([llm.next_reset(h * 3600) / 3600 for h in (0, 7.9, 8, 23)], [8, 8, 32, 32])


class UninstallTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()) / "canal açaí"
        for name in ("app.py", "run_daily.py", "run_weekly.py", "team/uninstall.py", "library/1/video.mp4", "minhas fotos/a.jpg"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("x")

    def test_shows_what_will_be_lost(self):
        info = uninstall.inventory(self.root)
        self.assertEqual((info["videos"], info["others"], info["problem"]), (1, ["minhas fotos"], ""))

    def test_deletes_the_folder_and_nothing_beside_it(self):
        beside = self.root.parent / "outro.txt"
        beside.write_text("x")
        with mock.patch.object(uninstall.time, "sleep"), mock.patch.object(uninstall, "_tell"), \
                mock.patch.object(uninstall, "_app_open", return_value=False), \
                mock.patch.object(uninstall, "_remove_from_windows"):
            self.assertEqual(uninstall.delete(self.root, 1), 0)
        self.assertEqual((self.root.exists(), beside.exists()), (False, True))

    def test_refuses_other_folders_and_an_open_app(self):
        with mock.patch.object(uninstall.time, "sleep"), mock.patch.object(uninstall, "_tell"), \
                mock.patch.object(uninstall.Path, "home", return_value=self.root):
            self.assertTrue(uninstall.problem_with(self.root))
            self.assertEqual(uninstall.delete(self.root.parent, 1), 1)
        with mock.patch.object(uninstall.time, "sleep"), mock.patch.object(uninstall, "_tell"), \
                mock.patch.object(uninstall, "_app_open", return_value=True):
            self.assertEqual(uninstall.delete(self.root, 1), 1)
        self.assertTrue((self.root / "app.py").exists())


class AppTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.boss = manager.Manager(self.store)
        self.web = app_module.create_app(self.store, self.boss).test_client()
        self.headers = {"X-App": app_module.APP_ID}

    def test_other_sites_cannot_drive_the_app(self):
        self.assertEqual(self.web.post("/api/ask/codigo").status_code, 403)
        self.assertEqual(self.web.get("/api/state", headers={"Host": "evil.example"}).status_code, 403)
        self.assertEqual(self.web.post("/api/ask/codigo", headers=self.headers).status_code, 200)

    def test_topic_becomes_one_video_even_with_a_double_click(self):
        topic = self.store.add_topic("A Revolta da Vacina", "short", 8, {"angle": "x"})
        path = f"/api/topics/{topic}/short"
        self.assertEqual(self.web.post(path, headers=self.headers).status_code, 200)
        self.assertEqual(self.web.post(path, headers=self.headers).status_code, 409)
        self.assertEqual(len(self.web.get("/api/state").json["videos"]), 1)

    def test_settings_are_limited(self):
        with mock.patch.object(common, "update_config") as update:
            self.web.post("/api/settings", headers=self.headers, json={"shorts_per_day": "50"})
            self.assertEqual(self.store.settings()["shorts_per_day"], 3)
            bad = self.web.post("/api/settings", headers=self.headers, json={"short_seconds": "9999"})
            self.assertEqual(bad.status_code, 400)
            update.assert_not_called()

    def test_privacy_is_saved_and_validated(self):
        with mock.patch.object(common, "update_config") as update:
            ok = self.web.post("/api/settings", headers=self.headers, json={"privacy": "unlisted"})
            self.assertEqual(ok.status_code, 200)
            update.assert_called_once_with({"upload.privacy": "unlisted"})
            bad = self.web.post("/api/settings", headers=self.headers, json={"privacy": "todos"})
            self.assertEqual((bad.status_code, update.call_count), (400, 1))

    def test_uninstall_needs_the_word(self):
        with mock.patch.object(uninstall, "start") as start:
            self.assertEqual(self.web.post("/api/uninstall", json={"confirm": "APAGAR"}).status_code, 403)
            self.assertEqual(self.web.post("/api/uninstall", headers=self.headers, json={}).status_code, 400)
            start.assert_not_called()
            path = "http://127.0.0.1:8765/api/uninstall"
            self.assertEqual(self.web.post(path, headers=self.headers, json={"confirm": "apagar"}).status_code, 200)
            start.assert_called_once_with(port=8765)

    def test_state_never_contains_keys(self):
        with mock.patch.dict("os.environ", GEMINI_API_KEY="AIzaSecret"):
            self.store.event("gestor", "erro com AIzaSecret")
            self.assertNotIn("AIzaSecret", self.web.get("/api/state").text)


class PrepareTest(unittest.TestCase):
    """What the code team fixes on the computer by itself."""

    def setUp(self):
        self.store = Store(":memory:")
        self.boss = manager.Manager(self.store)

    def prepare(self, music=True, remotion=True, node=True, install=None):
        with mock.patch.object(manager.music, "has_music", lambda: music), \
                mock.patch.object(manager.music, "make_all", return_value=5) as make, \
                mock.patch.object(manager.remotion_render, "available", lambda: remotion), \
                mock.patch.object(manager.repair, "find_node", lambda: node), \
                mock.patch.object(manager.repair, "install_remotion", side_effect=install) as setup:
            self.boss._prepare()
        return make.call_count, setup.call_count

    def test_each_fix_is_tried_once_by_itself(self):
        self.assertEqual(self.prepare(music=False, remotion=False), (1, 1))
        self.assertEqual(self.prepare(music=False, remotion=False), (0, 0))

    def test_the_missing_renderer_is_reported_only_after_the_app_tried_to_install_it(self):
        with mock.patch.object(guard.remotion_render, "available", lambda: False):
            keys = [[row[0] for row in guard.check_setup("", preparing)] for preparing in (True, False)]
        self.assertEqual(["remotion" in found for found in keys], [False, True])

    def node_package(self, damaged=False):
        """What nodejs.org answers: the list of checksums, then the package."""
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as bundle:
            bundle.writestr("node-v24.1.0-win-x64/npm.cmd", "npm")
        digest = "0" * 64 if damaged else hashlib.sha256(data.getvalue()).hexdigest()
        package = mock.MagicMock(iter_content=lambda size: [data.getvalue()])
        package.__enter__.return_value = package
        return [mock.Mock(text=f"{'1' * 64}  node-v24.1.0.tar.gz\n{digest}  node-v24.1.0-win-x64.zip\n"), package]

    def test_node_goes_inside_the_app_folder(self):
        folder = Path(tempfile.mkdtemp()) / "data" / "node"
        for damaged in (True, False):
            with mock.patch.object(repair, "NODE_DIR", folder), mock.patch.object(repair.platform, "machine", lambda: "AMD64"), \
                    mock.patch.object(repair.requests, "get", side_effect=self.node_package(damaged)):
                if damaged:
                    self.assertRaises(RuntimeError, repair.download_node)
                    self.assertFalse(folder.exists())
                else:
                    repair.download_node()
        self.assertEqual((folder / "npm.cmd").read_text(), "npm")
        self.assertEqual([p.name for p in folder.parent.iterdir()], ["node"])

    def test_a_failed_install_is_reported_and_the_button_tries_again(self):
        self.assertEqual(self.prepare(remotion=False, node=False, install=RuntimeError("sem internet")), (0, 1))
        self.assertEqual(self.prepare(remotion=False, node=False), (0, 0))
        self.boss.ask("remotion")
        self.assertEqual(self.prepare(remotion=False, node=False, install=RuntimeError("clique em Sim")), (0, 1))
        self.assertEqual(self.store.get("remotion_error"), "clique em Sim")
        self.assertEqual(self.boss.busy, {})


class UploadTest(unittest.TestCase):
    def test_missing_privacy_means_private(self):
        plan = {"title": "t", "description": "d"}
        youtube = mock.MagicMock()
        youtube.videos().insert().next_chunk.return_value = (None, {"id": "x"})
        with mock.patch.object(app_module.upload, "_credentials"), \
                mock.patch("googleapiclient.discovery.build", return_value=youtube), \
                mock.patch("googleapiclient.http.MediaFileUpload"):
            app_module.upload.upload_video(Path("v.mp4"), plan, {})
        body = youtube.videos().insert.call_args.kwargs["body"]
        self.assertEqual(body["status"]["privacyStatus"], "private")


class StoreTest(unittest.TestCase):
    def test_parallel_updates_do_not_lose_data(self):
        store = Store(":memory:")
        video_id = store.add_video("short", "t", "manual", {})
        threads = [threading.Thread(target=store.update_video, args=(video_id, {f"k{i}": i})) for i in range(20)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(store.video(video_id)["data"]), 20)


if __name__ == "__main__":
    unittest.main()
