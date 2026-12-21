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

from src import longform_gen, music, remotion_render, script_gen, upload

from . import creation, guard, repair, research, review
from .common import load_config, log_error
from .store import Store

MAX_SCRIPT_ROUNDS = 2  # rewrites after the first draft
MAX_BUILDS = 2         # automatic rebuilds are only worth one more try

TEAMS = {
    "gestor": "Gestor",
    "pesquisa": "Pesquisa",
    "criacao": "Criação",
    "revisao": "Revisão",
    "codigo": "Código",
}


def has_key() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


class Manager:
    def __init__(self, store: Store):
        self.store = store
        self.busy: dict = {}  # team -> what it is doing right now
        self._stop = threading.Event()
        self._cancel: dict = {}  # video id -> Event, only while it is being worked on
        self._asked = {"pesquisa": threading.Event(), "codigo": threading.Event(),
                       "remotion": threading.Event()}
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
                guard.run_checks(self.store, config)
            finally:
                self.busy.pop("codigo", None)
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
        # by itself only once and only if Node.js is there; the button can always retry
        auto = not remotion_render.available() and not self.store.get("remotion_tried") and repair.find_node()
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
                self.store.set("remotion_tried", True)
                self.busy.pop("preparo", None)
            self.ask("codigo")

    def _production_loop(self) -> None:
        self._prepare()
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
        except Exception as e:
            message = str(e) if isinstance(e, creation.BuildFailed) else log_error(f"video {video_id}")
            self.store.update_video(video_id, status="failed", step="", error=message)
            self.store.event("gestor", f"Parou com erro: {message}", "erro", video_id)
            self.ask("codigo")  # let the code team look at it right away
        finally:
            self._cancel.pop(video_id, None)
            self.store.update_video(video_id, data={"progress": None})
            for team in ("pesquisa", "criacao", "revisao"):
                if team != "pesquisa" or "apurar" in self.busy.get(team, ""):
                    self.busy.pop(team, None)

    def _advance(self, video_id: int, cancelled: threading.Event) -> None:
        config = load_config()

        def step(team: str, name: str, task: str) -> dict:
            if cancelled.is_set():
                raise creation.Cancelled()
            for other in ("criacao", "revisao"):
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
            step("pesquisa", "apuracao", f"apurar os fatos de \"{title}\"")
            facts = research.dossier(title, video["data"].get("angle", ""), video["kind"], config)
            if self.busy.get("pesquisa", "").startswith("apurar"):
                self.busy.pop("pesquisa")
            video = save(dossier=facts)
            self.store.event("pesquisa", f"{len(facts['links'])} fontes reunidas"
                             if facts["text"] else "Nenhuma fonte respondeu para este tema",
                             "ok" if facts["text"] else "aviso", video_id)

        if not video["data"].get("plan"):
            video = step("criacao", "roteiro", f"escrever o roteiro de \"{title}\"")
            plan = creation.write_plan(video, config)
            video = save(plan=plan, script_review=None, script_rounds=0)
            self.store.update_video(video_id, title=plan["title"])

        if video["data"].get("feedback"):
            video = step("criacao", "roteiro", "refazer o roteiro com o seu pedido")
            wish = {"problem": "Pedido do dono do canal: " + video["data"]["feedback"]}
            plan = creation.naturalize(video["data"]["plan"], config, [wish],
                                       video["data"]["dossier"]["text"])
            video = save(plan=plan, feedback=None, script_review=None, script_rounds=0)

        while not video["data"].get("script_review"):
            video = step("revisao", "revisao_roteiro", "procurar erros no roteiro")
            verdict = review.review_script(video, config)
            rounds = video["data"].get("script_rounds", 0)
            self._tell(verdict, "roteiro", video_id)
            fixable = [p for p in verdict["problems"] if p["severity"] != "leve"]
            if verdict["passed"] or rounds >= MAX_SCRIPT_ROUNDS or not fixable:
                video = save(script_review=verdict)
                break
            video = step("criacao", "roteiro", f"corrigir {len(fixable)} {'ponto' if len(fixable) == 1 else 'pontos'} do roteiro")
            plan = creation.naturalize(video["data"]["plan"], config, fixable,
                                       video["data"]["dossier"]["text"])
            video = save(plan=plan, script_rounds=rounds + 1)

        while not video["data"].get("video_review"):
            if not video["data"].get("file"):
                video = step("criacao", "montagem", "gravar a voz, buscar imagens e montar o vídeo")
                result = creation.produce(video, lambda ln: self._progress(video_id, ln), cancelled)
                video = save(builds=video["data"].get("builds", 0) + 1, progress=None, **result)
            video = step("revisao", "revisao_video", "assistir ao vídeo e procurar defeitos")
            verdict = review.review_video(video, config)
            self._tell(verdict, "vídeo", video_id)
            broken = [p for p in verdict["problems"] if p["severity"] == "grave"]
            if broken and video["data"]["builds"] < MAX_BUILDS:
                self.store.event("gestor", "Criação: refazer o vídeo por defeito grave", "aviso", video_id)
                video = save(file=None)
                continue
            video = save(video_review=verdict)

        self.store.update_video(video_id, status="waiting", step="")
        self.store.event("gestor", "Pronto para você assistir e decidir", "ok", video_id)

    def _tell(self, verdict: dict, what: str, video_id: int) -> None:
        n = len(verdict["problems"])
        self.store.event("revisao", f"Nota {verdict['score']:g} para o {what}, "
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

    def revise(self, video_id: int, wish: str) -> bool:
        """Send a finished video back. With a wish the script changes; without, only the build."""
        if not self.store.move_video(video_id, ("waiting", "approved", "failed", "cancelled", "rejected"), "queued"):
            return False
        reset = {"file": None, "video_review": None, "builds": 0}
        if wish:
            reset["feedback"] = wish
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
