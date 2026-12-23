"""Gestor: the one who decides what happens next and hands it to a team.

Two workers run side by side: production (one video at a time, start to finish) and
support (topic research and code checks). Every step stores its result before the next
one starts, so closing the app mid-way costs at most the step that was running.

Video status:
  queued -> working -> waiting (for the person) -> approved -> uploading -> published
                    \\-> failed / cancelled          \\-> rejected
"""
import json
import os
import re
import threading
import time
from datetime import datetime

from src import llm, longform_gen, music, remotion_render, script_gen, upload

from . import creation, fixer, guard, quality, repair, research, review, writer
from .common import load_config, log_error
from .store import Store

MAX_SCRIPT_ROUNDS = 3  # rewrites after the first draft
MAX_TIMINGS = 3        # recordings while the script is brought to the wanted length
MAX_RATE_SHIFT = 12    # percent the voice may change its speed and still sound natural
MAX_PICTURES = 3       # times Edição may send pictures back before the video is built
MAX_RETURNS = 2        # times Qualidade may send the video back to the teams before it reaches the person
MAX_REPAIRS = 3        # times a finished video goes back to have its defects fixed

TEAMS = {
    "gestor": "Gestor",
    "pesquisa": "Pesquisa",
    "roteiro": "Roteiro",
    "revisao": "Revisão de texto",
    "video": "Vídeo",
    "edicao": "Edição",
    "qualidade": "Qualidade",
    "codigo": "Código",
}


PRODUCTION = ("roteiro", "revisao", "video", "edicao", "qualidade")  # one of them works at a time on a video


def _points(items: list) -> str:
    return f"{len(items)} {'ponto' if len(items) == 1 else 'pontos'}"


def has_key() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


class Manager:
    def __init__(self, store: Store):
        self.store = store
        self.busy: dict = {}  # team -> what it is doing right now
        self._stop = threading.Event()
        self._cancel: dict = {}  # video id -> Event, only while it is being worked on
        self._asked = {"pesquisa": threading.Event(), "codigo": threading.Event(),
                       "remotion": threading.Event(), "conserto": threading.Event(),
                       "atualizar": threading.Event()}
        self._fix_wanted: list = []  # ids of issues the person asked to fix
        self._renderer_tried = False  # the app installs Remotion by itself once each time it opens
        self._publish_lock = threading.Lock()
        self._recover()

    # ------------------------------------------------------------ lifecycle
    def _recover(self) -> None:
        """Put back in line whatever was running when the app last closed."""
        for v in self.store.videos(("working",)):
            self.store.update_video(v["id"], status="queued", step="", data={"progress": None})
            self.store.event("gestor", f"Retomando \"{v['title']}\" de onde parou", video_id=v["id"])
        for v in self.store.videos(("uploading",)):
            # it may or may not have reached YouTube: never send twice on a guess
            self.store.update_video(v["id"], status="approved", error="O envio foi interrompido. Confira no "
                                    "YouTube Studio se o vídeo já está lá antes de enviar de novo.")

    def start(self) -> None:
        for loop in (self._production_loop, self._support_loop):
            threading.Thread(target=self._forever, args=(loop,), daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        for flag in list(self._cancel.values()):
            flag.set()

    def _forever(self, step) -> None:
        while not self._stop.wait(2):
            try:
                step()
            except Exception:  # a bug in one round must not end the team
                self.store.event("gestor", f"Erro interno: {log_error(step.__name__)}", "erro")
                self._stop.wait(30)

    def is_working(self) -> bool:
        return bool(self.busy) or bool(self.store.videos(("queued", "working", "uploading")))

    def _delegate(self, team: str, task: str, video_id: int | None = None, slot: str = "") -> None:
        """slot: where to show the task when a team may be doing two things at once."""
        self.busy[slot or team] = task
        self.store.event("gestor", f"{TEAMS[team]}: {task}", video_id=video_id)

    # ------------------------------------------------------------ support: research and code
    def ask(self, team: str) -> None:
        self._asked[team].set()

    def _due(self, name: str, hours: float) -> bool:
        return time.time() - self.store.get(f"last_{name}", 0) >= hours * 3600

    def _support_loop(self) -> None:
        settings = self.store.settings()
        asked = self._asked["codigo"].is_set()
        if asked or self._due("codigo", settings["code_hours"]):
            self._asked["codigo"].clear()
            self.store.set("last_codigo", time.time())
            self._delegate("codigo", "procurar bugs no código e nos registros")
            try:
                try:
                    config = load_config()
                except json.JSONDecodeError:
                    config = None  # reported by the setup check
                guard.run_checks(self.store, config, preparing=not self._renderer_tried)
            finally:
                self.busy.pop("codigo", None)
            self.ask("conserto")
        asked = self._asked["pesquisa"].is_set()
        if asked or (has_key() and self._due("pesquisa", settings["research_hours"])):
            self._asked["pesquisa"].clear()
            self.store.set("last_pesquisa", time.time())
            self._delegate("pesquisa", "buscar o que está em alta no nicho")
            try:
                research.run(self.store, load_config())
            except Exception:
                self.store.event("pesquisa", f"A pesquisa falhou: {log_error('research')}", "erro")
            finally:
                self.busy.pop("pesquisa", None)

    # ------------------------------------------------------------ production
    def order(self, kind: str, topic: str, origin: str = "manual", **data) -> int:
        video_id = self.store.add_video(kind, topic, origin, data)
        label = "vídeo longo" if kind == "long" else "Short"
        self.store.event("gestor", f"Novo {label} na fila: {topic}", video_id=video_id)
        return video_id

    def order_topic(self, topic_id: int, kind: str, origin: str = "manual") -> int | None:
        if not self.store.claim_topic(topic_id):
            return None
        topic = self.store.topic(topic_id)
        return self.order(kind, topic["title"], origin, topic_id=topic_id,
                          angle=topic["data"].get("angle", ""))

    def autopilot_choice(self) -> tuple[int, str] | None:
        """(topic id, kind) the autopilot should start now, if any."""
        s = self.store.settings()
        if not s["autopilot"] or not has_key():
            return None
        if len(self.store.videos(("waiting",))) >= s["max_waiting"]:
            return None  # no point in piling up more than the person can review
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        wanted = []
        if self.store.count_videos("long", "auto", time.time() - 7 * 86400) < s["longs_per_week"]:
            wanted.append("long")
        if self.store.count_videos("short", "auto", midnight) < s["shorts_per_day"]:
            wanted.append("short")
        topics = self.store.topics()
        for kind in wanted:
            best = next((t for t in topics if t["format"] == kind), None)
            if best:
                return best["id"], kind
        return None

    def _prepare(self) -> None:
        """Fix what this computer is missing. Runs between videos, never during one:
        a half-installed renderer would break the render in progress."""
        if not music.has_music() and not self.store.get("music_tried"):
            self._delegate("codigo", "criar trilhas sonoras originais, porque a pasta de músicas está vazia", slot="preparo")
            try:
                self.store.event("codigo", f"{music.make_all()} trilhas criadas em assets/music", "ok")
            except Exception:
                self.store.event("codigo", f"As trilhas não foram criadas: {log_error('music')}", "erro")
            finally:
                self.store.set("music_tried", True)
                self.busy.pop("preparo", None)
            self.ask("codigo")
        # by itself once each time the app opens; the button can always retry
        auto = not self._renderer_tried and not remotion_render.available()
        self._renderer_tried = self._renderer_tried or not auto
        if auto or self._asked["remotion"].is_set():
            self._asked["remotion"].clear()
            self._delegate("codigo", "instalar o renderizador Remotion, que pode levar alguns minutos", slot="preparo")
            try:
                repair.install_remotion()
                self.store.set("remotion_error", "")
                self.store.event("codigo", "Remotion instalado", "ok")
            except Exception as e:
                message = str(e) if isinstance(e, RuntimeError) else log_error("remotion")
                self.store.set("remotion_error", message)
                self.store.event("codigo", f"O Remotion não foi instalado: {message}", "erro")
            finally:
                self._renderer_tried = True
                self.busy.pop("preparo", None)
            self.ask("codigo")

    def fix_issue(self, issue_id: int) -> None:
        self._fix_wanted.append(issue_id)

    def _maintain(self) -> None:
        """Change the program itself. Also between videos, for the same reason."""
        if self._asked["atualizar"].is_set():
            self._asked["atualizar"].clear()
            self._delegate("codigo", "instalar a versão nova do programa", slot="preparo")
            try:
                self.store.event("codigo", fixer.update(self.store), "ok")
            except Exception as e:
                message = str(e) if isinstance(e, RuntimeError) else log_error("update")
                self.store.event("codigo", f"A atualização não terminou. {message}", "erro")
            finally:
                self.busy.pop("preparo", None)
            self.ask("codigo")
        if not has_key() or not (self._fix_wanted or self._asked["conserto"].is_set()):
            return
        self._delegate("codigo", "corrigir os erros confirmados do programa", slot="preparo")
        try:
            config = load_config()
            while self._fix_wanted:
                issue = next((i for i in self.store.issues() if i["id"] == self._fix_wanted[0]), None)
                self._fix_wanted.pop(0)
                if issue:
                    fixer.attempt(self.store, issue, config)
            if self._asked["conserto"].is_set():
                self._asked["conserto"].clear()
                fixer.fix_all(self.store, config)
        except json.JSONDecodeError:
            pass  # a broken config.json is reported by the setup check
        finally:
            self.busy.pop("preparo", None)

    def _production_loop(self) -> None:
        self._prepare()
        self._maintain()
        if self.store.get("paused_until", 0) > time.time():
            return
        queue = self.store.videos(("queued",))
        if queue:
            self._work_on(queue[0])
            return
        choice = self.autopilot_choice()
        if choice:
            self.order_topic(*choice, origin="auto")

    def _work_on(self, video: dict) -> None:
        video_id = video["id"]
        cancelled = self._cancel[video_id] = threading.Event()
        try:
            if not self.store.move_video(video_id, ("queued",), "working"):
                return
            self.store.update_video(video_id, error="")
            self._advance(video_id, cancelled)
        except creation.Cancelled:
            if not self._stop.is_set():  # closing the app is not a cancellation
                self.store.update_video(video_id, status="cancelled", step="")
                self.store.event("gestor", "Produção cancelada", "aviso", video_id)
        except llm.DailyLimit as e:
            # a script by the weaker models would only be thrown away: wait for the good ones
            at = datetime.fromtimestamp(e.until)
            self.store.set("paused_until", e.until)
            self.store.update_video(video_id, status="queued", step="", error="O limite grátis de hoje do Gemini "
                                    f"acabou. O vídeo continua sozinho a partir das {at:%H:%M}, com o app aberto.")
            self.store.event("gestor", f"Limite grátis do Gemini no fim. A produção volta às {at:%H:%M}", "aviso", video_id)
        except Exception as e:
            message = str(e) if isinstance(e, creation.BuildFailed) else log_error(f"video {video_id}")
            self.store.update_video(video_id, status="failed", step="", error=message)
            self.store.event("gestor", f"Parou com erro: {message}", "erro", video_id)
            self.ask("codigo")  # let the code team look at it right away
        finally:
            self._cancel.pop(video_id, None)
            self.store.update_video(video_id, data={"progress": None})
            for team in PRODUCTION:
                self.busy.pop(team, None)

    def _advance(self, video_id: int, cancelled: threading.Event) -> None:
        config = load_config()

        def step(team: str, name: str, task: str) -> dict:
            if cancelled.is_set():
                raise creation.Cancelled()
            for other in PRODUCTION:
                self.busy.pop(other, None)
            self.store.update_video(video_id, step=name)
            self._delegate(team, task, video_id)
            return self.store.video(video_id)

        def save(**data) -> dict:
            self.store.update_video(video_id, data=data)
            return self.store.video(video_id)

        video = self.store.video(video_id)
        title = video["topic"]

        if "dossier" not in video["data"]:
            step("roteiro", "apuracao", f"apurar os fatos de \"{title}\"")
            facts = research.dossier(title, video["data"].get("angle", ""), video["kind"], config)
            video = save(dossier=facts)
            self.store.event("roteiro", f"{len(facts['links'])} fontes reunidas"
                             if facts["text"] else "Nenhuma fonte respondeu para este tema",
                             "ok" if facts["text"] else "aviso", video_id)

        if not video["data"].get("plan"):
            video = step("roteiro", "roteiro", f"escrever o roteiro de \"{title}\"")
            plan = writer.write_plan(video, config, self.store.get("lessons", []))
            video = save(plan=plan, script_review=None, script_rounds=0)
            self.store.update_video(video_id, title=plan["title"])

        if video["data"].get("feedback"):
            video = step("roteiro", "roteiro", "refazer o roteiro com o seu pedido")
            wish = {"problem": "Pedido do dono do canal: " + video["data"]["feedback"]}
            plan = writer.rewrite(video["data"]["plan"], config, [wish], video["data"]["dossier"]["text"])
            video = save(plan=plan, feedback=None, script_review=None, script_rounds=0, seconds=None)

        best = None  # (plan, verdict) before the last correction
        while not video["data"].get("script_review"):
            video = step("revisao", "revisao_roteiro", "procurar erros no roteiro")
            verdict = review.review_script(video, config)
            rounds = video["data"].get("script_rounds", 0)
            self._tell(verdict, "roteiro", video_id)
            if best and verdict["score"] < best[1]["score"]:
                self.store.event("gestor", "A correção piorou o roteiro, então ficou a versão anterior",
                                 "aviso", video_id)
                video = save(plan=best[0], script_review=best[1], fixes=video["data"]["fixes"][:-best[2]])
                break
            todo = self._worth_fixing(verdict["problems"], rounds)
            if not todo or rounds >= MAX_SCRIPT_ROUNDS:
                video = save(script_review=verdict)
                break
            video = step("roteiro", "roteiro", f"corrigir {_points(todo)} do roteiro")
            old = video["data"]["plan"]
            try:
                plan = writer.rewrite(old, config, todo, video["data"]["dossier"]["text"])
            except llm.DailyLimit:
                raise
            except Exception:  # the script before the correction is still good to use
                self.store.event("roteiro", f"A correção do roteiro não respondeu: {log_error('rewrite')}", "aviso", video_id)
                plan = old
            if plan == old:  # no usable rewrite came back
                video = save(script_review=verdict)
                break
            best = (old, verdict, len(todo))
            video = save(plan=plan, script_rounds=rounds + 1,
                         fixes=video["data"].get("fixes", []) + [{**p, "where": "roteiro"} for p in todo])
        self.store.update_video(video_id, title=video["data"]["plan"]["title"])

        if not video["data"].get("seconds"):
            video = self._gate_script(video_id, config, step, save)
            before = video["data"]["plan"]
            video = self._fit_time(video_id, config, cancelled, step, save)
            if writer.changed(before, video["data"]["plan"]):  # new sentences came in after the review
                step("revisao", "revisao_roteiro", "conferir o que mudou no roteiro")
                verdict = review.review_script(video, config)
                self._tell(verdict, "roteiro ajustado ao tempo", video_id)
                wrong = [p for p in verdict["problems"] if p["severity"] == "grave"]
                if wrong:
                    step("roteiro", "roteiro", f"corrigir {_points(wrong)} do roteiro")
                    plan = writer.rewrite(video["data"]["plan"], config, wrong, video["data"]["dossier"]["text"])
                    video = save(plan=plan)
                    verdict = review.review_script(video, config)
                video = save(script_review=verdict)

        while True:
            video = self._build(video_id, config, cancelled, step, save)
            if video["data"].get("quality") or not self._send_back(video_id, config, cancelled, step, save):
                break
        creation.clear_work(video_id)
        self._drop_unfixed(video_id)

        self.store.update_video(video_id, status="waiting", step="")
        self.store.event("gestor", "Pronto para você assistir e decidir", "ok", video_id)

    def _rewrite(self, video: dict, config: dict, problems: list) -> dict:
        """The corrected script, or the same one when the correction does not answer."""
        plan = video["data"]["plan"]
        try:
            return writer.rewrite(plan, config, problems, video["data"]["dossier"]["text"])
        except llm.DailyLimit:
            raise
        except Exception:
            self.store.event("roteiro", f"A correção do roteiro não respondeu: {log_error('rewrite')}", "aviso", video["id"])
            return plan

    def _gate_script(self, video_id: int, config: dict, step, save) -> dict:
        """Qualidade reads the script before it is recorded: what the voice says wrong costs a new
        recording, new pictures and a new video."""
        video = step("qualidade", "qualidade_roteiro", "liberar o roteiro para a gravação")
        for _ in range(MAX_RETURNS):
            bad = quality.check_script(video)
            if not bad:
                self.store.event("qualidade", "Roteiro liberado", "ok", video_id)
                break
            quality.learn(self.store, bad)
            self.store.event("qualidade", f"Roteiro devolvido à equipe de Roteiro: {bad[0]['problem']}", "aviso", video_id)
            video = step("roteiro", "roteiro", f"consertar {_points(bad)} que a Qualidade devolveu")
            plan = self._rewrite(video, config, bad)
            video = save(plan=plan)
            self.store.update_video(video_id, title=plan["title"])
        return video

    def _send_back(self, video_id: int, config: dict, cancelled: threading.Event, step, save) -> bool:
        """The last gate. True when a team has something to redo, and the video goes through again."""
        video = step("qualidade", "qualidade", "conferir o vídeo inteiro antes de liberar")
        verdict = quality.check_video(video, config)
        data = video["data"]
        returns, earlier = data.get("returns", 0), data.get("returned", [])
        fixes = data.get("fixes", []) + [{**p, "where": "qualidade"} for p in quality.solved(earlier, verdict["problems"])]
        # the script is only reopened once: it means a new voice and new pictures
        text = [p for p in verdict["problems"] if p["team"] == "roteiro" and p["severity"] == "grave" and not p.get("tried")] if not returns else []
        scenes = [p for p in verdict["problems"] if p["team"] == "video" and p.get("action")]
        if returns >= MAX_RETURNS or not (text or scenes):
            save(quality=verdict, fixes=fixes, returned=None)
            self.store.event("qualidade", "Vídeo liberado" if verdict["passed"] else
                             f"Vídeo entregue com {_points(verdict['problems'])} que as equipes não conseguiram resolver",
                             "ok" if verdict["passed"] else "aviso", video_id)
            return False
        again = dict(returns=returns + 1, returned=text + scenes, fixes=fixes, video_review=None,
                     repairs=MAX_REPAIRS)  # Edição had its rounds: now it only checks what comes back
        quality.learn(self.store, text)
        for team, bad in (("roteiro", text), ("video", scenes)):
            if bad:
                self.store.event("qualidade", f"Devolvido à equipe de {TEAMS[team]}: {bad[0]['problem']}"
                                 + (f" E mais {len(bad) - 1}." if len(bad) > 1 else ""), "aviso", video_id)
        if text:
            video = step("roteiro", "roteiro", f"consertar {_points(text)} que a Qualidade devolveu")
            plan = self._rewrite(video, config, text)
            if writer.changed(data["plan"], plan):
                save(**again, plan=plan, seconds=None, storyboard=None, file=None, repairing=None)
                self.store.update_video(video_id, title=plan["title"])
                self._fit_time(video_id, config, cancelled, step, save)
                return True  # the scenes sent back belong to the old narration
            again["plan"] = plan  # only the title changed
            self.store.update_video(video_id, title=plan["title"])
        if scenes:
            step("video", "montagem", f"consertar {_points(scenes)} que a Qualidade devolveu")
            creation.repair(video, scenes, give_up=returns == MAX_RETURNS - 1)
            again["repairing"] = data["video_review"]
        save(**again)
        return True

    def _build(self, video_id: int, config: dict, cancelled: threading.Event, step, save) -> dict:
        """Pictures, editing and the review of the finished file, until Edição is satisfied."""
        video = self.store.video(video_id)
        if not video["data"].get("storyboard"):
            video = self._choose_pictures(video_id, config, cancelled, step, save)

        while not video["data"].get("video_review"):
            repairing = video["data"].get("repairing")  # the verdict that sent it back
            if repairing or not video["data"].get("file"):
                video = step("video", "montagem", "trocar as partes com defeito e montar de novo" if repairing
                             else "montar o vídeo com as imagens aprovadas")
                try:
                    result = creation.produce(video, lambda ln: self._progress(video_id, ln), cancelled)
                except creation.BuildFailed as e:
                    if not repairing:
                        raise
                    # the version from before the repair is still there and can be watched
                    self.store.event("gestor", f"A correção não deu certo, ficou a versão anterior. {e}",
                                     "aviso", video_id)
                    video = save(repairing=None, video_review=repairing, progress=None, fixes=[
                        p for p in video["data"].get("fixes", []) if p["where"] == "roteiro"])
                    break
                video = save(repairing=None, progress=None, **result)
            video = step("edicao", "revisao_video", "assistir ao vídeo e procurar defeitos")
            verdict = review.review_video(video, config)
            self._tell(verdict, "vídeo", video_id, "edicao")
            repairs = video["data"].get("repairs", 0)
            todo = [p for p in self._worth_fixing(verdict["problems"], repairs) if p.get("action")]
            if not todo or repairs >= MAX_REPAIRS:
                video = save(video_review=verdict)
                break
            video = step("video", "montagem", f"corrigir {_points(todo)} do vídeo")
            rebuild = creation.repair(video, todo)
            video = save(repairs=repairs + 1, repairing=verdict if rebuild else None,
                         fixes=video["data"].get("fixes", []) + [{**p, "where": "vídeo"} for p in todo])
        return video

    def _fit_time(self, video_id: int, config: dict, cancelled: threading.Event, step, save) -> dict:
        """Record the narration and correct the script until it lasts what the person asked,
        before spending time on pictures. What little is left over, the voice makes up by
        speaking slightly faster or slower."""
        attempt = 0
        while True:
            video = step("video", "voz", "gravar a voz e conferir o tempo")
            plan, kind = video["data"]["plan"], video["kind"]
            seconds = creation.record(video, lambda ln: self._progress(video_id, ln), cancelled)
            wanted = writer.wanted_seconds(kind, config)
            clock = f"{seconds // 60:.0f}:{seconds % 60:02.0f} de {wanted // 60:.0f}:{wanted % 60:02.0f}"
            if "rate_shift" not in plan:
                writer.learn_pace(plan, seconds, config)
            if writer.on_time(seconds, kind, config) or "rate_shift" in plan:
                break
            attempt += 1
            new = plan
            if attempt < MAX_TIMINGS:
                step("roteiro", "roteiro", f"ajustar o roteiro ao tempo ({clock} pedidos)")
                new = writer.fit_length(plan, kind, config, video["data"]["dossier"]["text"])
            if new == plan:
                shift = round(100 * (seconds / wanted - 1))
                new = {**plan, "rate_shift": max(-MAX_RATE_SHIFT, min(MAX_RATE_SHIFT, shift))}
            video = save(plan=new)
        good = writer.on_time(seconds, kind, config)
        self.store.event("video", f"Tempo da narração: {clock} pedidos", "ok" if good else "aviso", video_id)
        return save(seconds=seconds)

    def _choose_pictures(self, video_id: int, config: dict, cancelled: threading.Event, step, save) -> dict:
        """The picture of every scene, chosen by Vídeo and approved by Edição before anything is built."""
        video = self.store.video(video_id)
        for attempt in range(MAX_PICTURES + 1):
            video = step("video", "imagens", "trocar as imagens recusadas" if attempt else
                         "escolher uma imagem real para cada cena")
            video = save(scenes=creation.storyboard(video, lambda ln: self._progress(video_id, ln), cancelled),
                         progress=None)
            if attempt == MAX_PICTURES:
                break
            step("edicao", "conferir_imagens", "conferir cada imagem antes da montagem")
            verdict = review.check_pictures(video, config)
            bad = [p for p in verdict["problems"] if p.get("action") == "cena"]
            scenes = sorted({n for p in bad for n in p["scenes"]})
            self.store.event("edicao", f"{len(scenes)} de {len(video['data']['scenes'])} imagens recusadas" if bad
                             else verdict["notes"][0] if verdict["notes"] else "Todas as imagens aprovadas",
                             "aviso" if bad or verdict["notes"] else "ok", video_id)
            if not bad:
                break
            # nothing better was found twice: the approved picture beside it says more than a wrong one
            creation.repair(video, bad, give_up=attempt == MAX_PICTURES - 1)
        return save(storyboard=True)

    def _drop_unfixed(self, video_id: int) -> None:
        """Leave in "fixes" only what the last review no longer complains about."""
        data = self.store.video(video_id)["data"]
        left = {"roteiro": (data.get("script_review") or {}).get("problems", []),
                "vídeo": data["video_review"]["problems"], "qualidade": (data.get("quality") or {}).get("problems", [])}

        def same(a: dict, b: dict) -> bool:
            return bool(set(a.get("scenes", [])) & set(b.get("scenes", []))) \
                or bool(a["quote"]) and a["quote"] == b["quote"] or a["problem"] == b["problem"]
        self.store.update_video(video_id, data={"fixes": [
            f for f in data.get("fixes", []) if not any(same(f, p) for p in left[f["where"]])]})

    @staticmethod
    def _worth_fixing(problems: list, rounds: int) -> list:
        """Everything the first time; after that, details are not worth another round."""
        return [p for p in problems if rounds == 0 or p["severity"] != "leve"]

    def _tell(self, verdict: dict, what: str, video_id: int, team: str = "revisao") -> None:
        n = len(verdict["problems"])
        self.store.event(team, f"Nota {verdict['score']:g} para o {what}, "
                         + (f"{n} {'ponto' if n == 1 else 'pontos'} a melhorar" if n else "sem erros"),
                         "ok" if verdict["passed"] else "aviso", video_id)

    def _progress(self, video_id: int, line: str) -> None:
        match = re.search(r"\b([1-6])/6 ", line) or re.search(r"segment done: (.+)", line)
        if match:
            names = {"1": "Preparando", "2": "Gravando a voz", "3": "Criando as legendas",
                     "4": "Buscando imagens", "5": "Montando o vídeo", "6": "Finalizando"}
            if "[LONG]" in line:
                names = {"1": "Preparando", "2": "Montando os blocos", "3": "Juntando os blocos",
                         "4": "Criando a miniatura", "5": "Finalizando", "6": "Finalizando"}
            text = names.get(match.group(1)) or f"Bloco pronto: {match.group(1)}"
            self.store.update_video(video_id, data={"progress": text})

    # ------------------------------------------------------------ the person's decisions
    def approve(self, video_id: int) -> bool:
        if not self.store.move_video(video_id, ("waiting",), "approved"):
            return False
        self.store.event("gestor", "Você aprovou o vídeo", "ok", video_id)
        if upload.TOKEN_FILE.exists():
            self.publish(video_id)
        return True

    def publish(self, video_id: int) -> bool:
        if not self.store.move_video(video_id, ("approved",), "uploading"):
            return False
        threading.Thread(target=self._publish, args=(video_id,), daemon=True).start()
        return True

    def _publish(self, video_id: int) -> None:
        with self._publish_lock:
            self._delegate("gestor", "enviar o vídeo aprovado ao YouTube", video_id)
            video, config = self.store.video(video_id), load_config()
            data, plan, short = video["data"], video["data"]["plan"], video["kind"] == "short"
            try:
                url = upload.upload_video(creation.video_dir(video_id) / "video.mp4", plan, config,
                                          is_short=short)
            except Exception as e:
                message = log_error(f"upload {video_id}")
                if "invalid_grant" in str(e):
                    message = "A conexão com o YouTube venceu. Conecte de novo em Ajustes e envie outra vez."
                self.store.update_video(video_id, status="approved", error=message)
                self.store.event("gestor", f"O envio falhou: {message}", "erro", video_id)
                return
            finally:
                self.busy.pop("gestor", None)
            # from here on the video IS on YouTube: extras may fail, the status may not
            self.store.update_video(video_id, status="published", error="", data={"url": url})
            self.store.event("gestor", "Vídeo enviado ao YouTube", "ok", video_id)
            try:
                (script_gen if short else longform_gen).mark_uploaded(data.get("engine_file"), url)
                if plan.get("playlist"):
                    upload.add_to_playlist(url, plan["playlist"])
                if data.get("thumb_custom"):
                    upload.set_thumbnail(url, creation.video_dir(video_id) / "thumb_custom.jpg")
            except Exception:
                self.store.event("gestor", f"Playlist ou miniatura não aplicada: {log_error('extras')}",
                                 "aviso", video_id)

    def reject(self, video_id: int) -> bool:
        done = self.store.move_video(video_id, ("waiting", "approved", "failed", "cancelled"), "rejected")
        if done:
            self.store.event("gestor", "Você descartou o vídeo", video_id=video_id)
        return done

    def remake(self, video_id: int) -> bool:
        """Start the same topic over: new research, new script, new video."""
        if not self.store.move_video(video_id, ("waiting", "approved", "failed", "cancelled", "rejected"), "queued"):
            return False
        creation.clear_work(video_id)
        self.store.update_video(video_id, error="", data=dict.fromkeys((
            "dossier", "plan", "script_review", "script_rounds", "fixes", "feedback", "seconds", "file", "scenes",
            "video_review", "repairing", "repairs", "thumb_custom", "reserve_voice", "storyboard",
            "quality", "returns", "returned")))
        self.store.event("gestor", "Você pediu para refazer do zero", video_id=video_id)
        return True

    def revise(self, video_id: int, wish: str) -> bool:
        """Send a finished video back. With a wish the script changes; without, only the build."""
        if not self.store.move_video(video_id, ("waiting", "approved", "failed", "cancelled", "rejected"), "queued"):
            return False
        creation.clear_work(video_id)
        reset = {"file": None, "video_review": None, "repairing": None, "repairs": 0, "seconds": None, "storyboard": None,
                 "quality": None, "returns": 0, "returned": None}
        if wish:
            reset.update(feedback=wish, fixes=None)
        else:
            reset["fixes"] = [p for p in self.store.video(video_id)["data"].get("fixes", []) if p["where"] == "roteiro"]
        self.store.update_video(video_id, error="", data=reset)
        self.store.event("gestor", f"Você pediu mudanças: {wish}" if wish else "Você pediu para montar de novo",
                         video_id=video_id)
        return True

    def retry(self, video_id: int) -> bool:
        """Continue a stopped video from the step that failed."""
        return self.store.move_video(video_id, ("failed", "cancelled"), "queued")

    def cancel(self, video_id: int) -> bool:
        if self.store.move_video(video_id, ("queued",), "cancelled"):
            return True
        flag = self._cancel.get(video_id)
        if flag:
            flag.set()
        return bool(flag)
