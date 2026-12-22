"""Canal Dark, the desktop app: the agent team with a face.

  python app.py              open the app in its own window
  python app.py --no-window  only the local server (http://127.0.0.1:8765)

Everything runs on this computer. The server listens on 127.0.0.1 only and the window is
Edge or Chrome in app mode, so nothing extra has to be installed.
"""
import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
load_dotenv(ROOT / ".env", encoding="utf-8-sig")

from src import llm, upload  # noqa: E402
from team import common, creation, fixer, repair, uninstall  # noqa: E402
from team.manager import TEAMS, Manager, has_key  # noqa: E402
from team.store import DEFAULT_SETTINGS, Store  # noqa: E402

PORT = 8765
APP_ID = "canal-dark"
LONG_WAIT = 20 * 60  # seconds the launcher waits for a YouTube upload before replacing the app
IDLE_LIMIT = 30  # 10-second ticks without a window before the app closes itself

# setting shown in the app -> (key in config.json, type, min, max)
CONFIG_FIELDS = {
    "niche": ("niche", str, 10, 2000),
    "persona": ("channel_persona", str, 10, 2000),
    "voice": ("tts.voice", str, 5, 80),
    "short_seconds": ("video.target_seconds", int, 20, 170),
    "music_volume": ("video.music_volume", float, 0, 0.5),
    "long_items": ("longform.items_count", int, 3, 15),
    "long_minutes": ("longform.target_minutes", int, 3, 30),
}
TEAM_LIMITS = {"shorts_per_day": (0, 3), "longs_per_week": (0, 7), "research_hours": (1, 72),
               "code_hours": (1, 168), "max_waiting": (1, 20)}


def config_values() -> dict:
    config, out = common.load_config(), {}
    for name, (dotted, *_) in CONFIG_FIELDS.items():
        node = config
        for part in dotted.split("."):
            node = node.get(part, "") if isinstance(node, dict) else ""
        out[name] = node
    out["long_minutes"] = common.long_minutes(config)  # configs from before this setting
    out["privacy"] = config.get("upload", {}).get("privacy", "private")
    return out


def video_summary(v: dict) -> dict:
    data = v["data"]
    folder = creation.video_dir(v["id"])
    verdict = data.get("quality") or data.get("video_review") or data.get("script_review") or {}
    return {**{k: v[k] for k in ("id", "kind", "topic", "title", "status", "step", "error", "origin",
                                 "created", "updated")},
            "progress": data.get("progress"), "url": data.get("url"), "score": verdict.get("score"),
            "problems": len((data.get("script_review") or {}).get("problems", []))
            + len((data.get("video_review") or {}).get("problems", [])) if not data.get("quality")
            else len(data["quality"]["problems"]),
            "duration": (data.get("video_review") or {}).get("duration"),
            "has_file": bool(data.get("file")) and (folder / "video.mp4").exists(),
            "has_thumb": (folder / "thumb.jpg").exists()}


def code_version() -> str:
    """Changes whenever the program on disk does (an update, a fix or an undone fix)."""
    digest = hashlib.sha256()
    for folder in (ROOT, ROOT / "src", ROOT / "team", ROOT / "web"):
        for path in sorted(folder.iterdir()):
            if path.suffix in (".py", ".js", ".css", ".html"):
                digest.update(path.name.encode() + path.read_bytes())
    return digest.hexdigest()[:16]


def create_app(store: Store, manager: Manager) -> Flask:
    app = Flask(__name__, static_folder=None)
    version = code_version()  # what is running, whatever happens to the files later
    app.config["MAX_CONTENT_LENGTH"] = 1 << 20
    app.last_seen = 0
    app.quit = threading.Event()
    connecting = threading.Lock()

    @app.before_request
    def only_this_window():
        """Other websites open in the browser must not be able to drive the app: the
        Host check stops DNS rebinding, the header forces a CORS preflight we never grant."""
        if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
            abort(403)
        if request.method not in ("GET", "HEAD") and request.headers.get("X-App") != APP_ID:
            abort(403)

    @app.errorhandler(ValueError)
    def bad_value(e):
        return jsonify(error=str(e)), 400

    def body() -> dict:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def done(ok, message="Essa ação não é mais possível: o vídeo já mudou de etapa."):
        return jsonify(ok=True) if ok else (jsonify(error=message), 409)

    @app.get("/")
    def index():
        return send_from_directory(ROOT / "web", "index.html", max_age=0)

    @app.get("/web/<path:name>")
    def web_file(name):
        return send_from_directory(ROOT / "web", name, max_age=0)

    @app.get("/api/ping")
    def ping():
        return jsonify(app=APP_ID, version=version)

    @app.get("/api/state")
    def state():
        app.last_seen = time.monotonic()
        try:
            config, config_error = config_values(), ""
        except json.JSONDecodeError:
            config, config_error = {}, "O config.json está com erro de formatação. Veja a aba Código."
        return jsonify(
            version=version, outdated=code_version() != version,
            teams=TEAMS, busy=manager.busy, settings=store.settings(), config=config,
            config_error=config_error, events=store.events(), topics=store.topics(),
            videos=[video_summary(v) for v in store.videos()], issues=store.issues(), patches=fixer.patches(store)[:10],
            sources=store.get("source_status", {}),
            last={name: store.get(f"last_{name}", 0) for name in ("pesquisa", "codigo")},
            keys={"gemini": has_key(), "pixabay": bool(os.getenv("PIXABAY_API_KEY", "").strip()),
                  "wikimedia": bool(os.getenv("WIKIMEDIA_CONTACT", "").strip()),
                  "youtube_api": bool(os.getenv("YOUTUBE_API_KEY", "").strip())},
            youtube={"secret": upload.CLIENT_SECRET.exists(), "connected": upload.TOKEN_FILE.exists(),
                     "connecting": connecting.locked()})

    # --- teams
    @app.post("/api/ask/<team>")
    def ask(team):
        if team not in ("pesquisa", "codigo", "remotion", "atualizar"):
            abort(404)
        manager.ask(team)
        return done(True)

    @app.post("/api/restart")
    def restart():
        if store.videos(("uploading",)):
            raise ValueError("Um vídeo está sendo enviado ao YouTube. Reinicie quando terminar.")
        start_hidden("--same-window")
        return done(True)

    @app.post("/api/quit")
    def leave():
        app.quit.set()
        return done(True)

    @app.get("/api/uninstall")
    def what_goes():
        return jsonify(uninstall.inventory())

    @app.post("/api/uninstall")
    def remove_everything():
        if str(body().get("confirm") or "").strip().upper() != uninstall.CONFIRMATION:
            raise ValueError(f"Para confirmar, digite {uninstall.CONFIRMATION}.")
        if store.videos(("uploading",)):
            raise ValueError("Um vídeo está sendo enviado ao YouTube. Tente quando terminar.")
        uninstall.start(port=int(request.host.rpartition(":")[2]))
        app.quit.set()
        return done(True)

    @app.post("/api/settings")
    def settings():
        data, changes = body(), {}
        current = store.settings()
        for name, value in data.items():
            if name == "autopilot":
                current[name] = bool(value)
            elif name in TEAM_LIMITS:
                low, high = TEAM_LIMITS[name]
                current[name] = min(high, max(low, int(value)))
            elif name == "privacy":
                if value not in ("private", "unlisted", "public"):
                    raise ValueError("Escolha privado, não listado ou público.")
                changes["upload.privacy"] = value
            elif name in CONFIG_FIELDS:
                dotted, kind, low, high = CONFIG_FIELDS[name]
                value = str(value).strip() if kind is str else kind(value)
                size = len(value) if kind is str else value
                if not low <= size <= high:
                    unit = "caracteres" if kind is str else ""
                    raise ValueError(f"Valor fora do limite: use de {low} a {high} {unit}".strip())
                changes[dotted] = value
        if changes:
            common.update_config(changes)
        store.set("settings", {k: current[k] for k in DEFAULT_SETTINGS})
        if "autopilot" in data:
            store.event("gestor", "Piloto automático " + ("ligado" if data["autopilot"] else "desligado"))
        return done(True)

    @app.post("/api/keys")
    def keys():
        data = body()
        for field, name in (("gemini", "GEMINI_API_KEY"), ("pixabay", "PIXABAY_API_KEY"),
                            ("youtube_api", "YOUTUBE_API_KEY")):
            if str(data.get(field) or "").strip():
                common.set_env_key(name, str(data[field]))
                if field == "gemini":
                    llm.forget_limits()
                    store.set("paused_until", 0)
        contact = str(data.get("wikimedia") or "").strip()
        if contact:
            if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", contact, re.ASCII):
                raise ValueError("Confira o e-mail de contato.")
            common.set_env_key("WIKIMEDIA_CONTACT", contact)
        manager.ask("codigo")
        return done(True)

    # --- topics
    @app.post("/api/topics")
    def add_topic():
        title = str(body().get("title") or "").strip()[:300]
        kind = body().get("kind")
        if len(title) < 5 or kind not in ("short", "long"):
            raise ValueError("Escreva o tema com um pouco mais de detalhe.")
        return jsonify(id=manager.order(kind, title))

    @app.post("/api/topics/<int:topic_id>/<action>")
    def topic_action(topic_id, action):
        if action == "discard":
            store.set_topic_status(topic_id, "discarded")
            return done(True)
        if action not in ("short", "long"):
            abort(404)
        return done(manager.order_topic(topic_id, action), "Esse tema já foi usado.")

    # --- videos
    @app.get("/api/videos/<int:video_id>")
    def video(video_id):
        v = store.video(video_id)
        if not v:
            abort(404)
        data = v["data"]
        plan = data.get("plan") or {}
        return jsonify(**video_summary(v), script=common.full_script(plan) if plan else "",
                       description=plan.get("description", ""), tags=plan.get("tags", []),
                       links=(data.get("dossier") or {}).get("links", []), angle=data.get("angle", ""),
                       script_review=data.get("script_review"), video_review=data.get("video_review"),
                       quality=data.get("quality"),
                       fixes=data.get("fixes", []))

    @app.post("/api/videos/<int:video_id>/<action>")
    def video_action(video_id, action):
        if not store.video(video_id):
            abort(404)
        if action == "revise":
            return done(manager.revise(video_id, str(body().get("wish") or "").strip()[:1500]))
        if action == "publish" and not upload.TOKEN_FILE.exists():
            raise ValueError("Conecte o YouTube em Ajustes antes de enviar.")
        actions = {"approve": manager.approve, "publish": manager.publish, "reject": manager.reject, "remake": manager.remake,
                   "retry": manager.retry, "cancel": manager.cancel}
        if action == "folder":
            folder = creation.video_dir(video_id)
            if not folder.exists():
                raise ValueError("Este vídeo ainda não tem pasta.")
            open_folder(folder)
            return done(True)
        if action not in actions:
            abort(404)
        return done(actions[action](video_id))

    @app.get("/media/<int:video_id>/<name>")
    def media(video_id, name):
        if name not in ("video.mp4", "thumb.jpg"):
            abort(404)
        path = creation.video_dir(video_id) / name
        if not path.exists():
            abort(404)
        return send_file(path, conditional=True, max_age=0)

    # --- code issues
    @app.post("/api/issues/<int:issue_id>/ignore")
    def ignore_issue(issue_id):
        store.set_issue_status(issue_id, "ignored")
        return done(True)

    @app.post("/api/issues/<int:issue_id>/fix")
    def fix_issue(issue_id):
        if not has_key():
            raise ValueError("Cole a chave do Gemini em Ajustes para a equipe poder corrigir.")
        manager.fix_issue(issue_id)
        return done(True)

    @app.post("/api/patches/<patch_id>/undo")
    def undo_patch(patch_id):
        if store.videos(("working",)):
            raise ValueError("Há um vídeo sendo feito. Desfaça quando ele terminar.")
        fixer.undo(store, patch_id)
        store.event("codigo", "Você desfez uma correção do programa")
        return done(True)

    # --- YouTube
    @app.post("/api/youtube/secret")
    def youtube_secret():
        data = body()
        if "client_id" not in (data.get("installed") or {}):
            raise ValueError("Esse não é o arquivo certo. No Google Cloud, crie um ID do cliente OAuth do "
                             "tipo \"App para computador\" e baixe o JSON.")
        common.write_atomic(upload.CLIENT_SECRET, json.dumps(data))
        return done(True)

    @app.post("/api/youtube/connect")
    def youtube_connect():
        if not upload.CLIENT_SECRET.exists():
            raise ValueError("Escolha primeiro o arquivo client_secret.json.")
        if not connecting.acquire(blocking=False):
            return done(False, "A janela do Google já está aberta no navegador.")

        def connect():
            old = upload.TOKEN_FILE.with_name("token.json.old")
            try:
                # authorize.py skips the login while a token exists, even an expired one
                if upload.TOKEN_FILE.exists():
                    os.replace(upload.TOKEN_FILE, old)
                result = common.run([common.python_exe(), "authorize.py"], timeout=300)
                if not upload.TOKEN_FILE.exists():
                    raise RuntimeError((result.stderr.strip().splitlines() or ["login não concluído"])[-1])
                store.event("gestor", "YouTube conectado", "ok")
            except Exception:
                store.event("gestor", f"O YouTube não foi conectado: {common.log_error('youtube')}", "erro")
                if old.exists() and not upload.TOKEN_FILE.exists():
                    os.replace(old, upload.TOKEN_FILE)
            finally:
                old.unlink(missing_ok=True)
                connecting.release()

        threading.Thread(target=connect, daemon=True).start()
        return done(True)

    return app


def open_folder(folder: Path) -> None:
    if os.name == "nt":
        os.startfile(folder)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])


def open_window(url: str) -> None:
    """Edge ships with Windows and Chrome behaves the same: --app gives a clean window."""
    names = [shutil.which(n) for n in ("msedge", "chrome", "google-chrome", "chromium")]
    for base in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        if os.getenv(base):
            names += [Path(os.environ[base]) / "Microsoft/Edge/Application/msedge.exe",
                      Path(os.environ[base]) / "Google/Chrome/Application/chrome.exe"]
    for exe in names:
        if exe and Path(exe).exists():
            subprocess.Popen([str(exe), f"--app={url}", "--window-size=1280,860"])
            return
    webbrowser.open(url)


def already_running(url: str) -> dict | None:
    """What the app answering at this address says about itself, if there is one."""
    try:
        answer = requests.get(f"{url}/api/ping", timeout=2).json()
        return answer if answer.get("app") == APP_ID else None
    except (requests.RequestException, ValueError, AttributeError):
        return None


def _listener(port: int) -> int | None:
    """Process id behind a port, for versions that could not be asked to leave (Windows)."""
    if os.name != "nt":
        return None
    return find_listener(subprocess.run(
        ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="replace",
        creationflags=common.NO_WINDOW).stdout, port)


def find_listener(out: str, port: int) -> int | None:
    # the state column is translated by Windows; a listener is the one with no remote port
    found = re.search(rf"^\s*TCP\s+127\.0\.0\.1:{port}\s+\S+:0\s+\S+\s+(\d+)\s*$", out, flags=re.M)
    return int(found.group(1)) if found else None


def replace_running(url: str, port: int) -> bool:
    """Close an app left open from before an update. Videos in progress resume by themselves
    in the new one; an upload does not, so that is waited for."""
    for _ in range(LONG_WAIT // 5):
        try:
            state = requests.get(f"{url}/api/state", timeout=5).json()
        except (requests.RequestException, ValueError):
            break
        if not any(v["status"] == "uploading" for v in state.get("videos", [])):
            break
        print("Esperando terminar o envio de um vídeo ao YouTube...")
        time.sleep(5)
    else:
        return False
    try:
        asked = requests.post(f"{url}/api/quit", headers={"X-App": APP_ID}, timeout=5).ok
    except requests.RequestException:
        asked = False
    if not asked:
        pid = _listener(port)
        if not pid:
            return False
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=common.NO_WINDOW)
    for _ in range(60):
        if not already_running(url):
            return True
        time.sleep(0.5)
    return False


def start_hidden(*args: str) -> None:
    """Start app.py without a console, outside the process tree of whoever asked."""
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if os.name == "nt" else 0
    subprocess.Popen([str(windowless if windowless.exists() else exe), str(ROOT / "app.py"), *args], cwd=ROOT,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, start_new_session=True)


def launch_detached(url: str) -> int:
    """Start the app without a console and wait until it answers, so a failure to
    start is shown in the launcher's window instead of vanishing."""
    start_hidden()
    for _ in range(40):
        if already_running(url):
            return 0
        time.sleep(0.5)
    print("O app não abriu. O motivo está no arquivo mais recente da pasta logs.")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-window", action="store_true")
    parser.add_argument("--detach", action="store_true", help="start without a console (ABRIR_APP.bat)")
    parser.add_argument("--same-window", action="store_true", help="restart behind a window already open")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"

    running = already_running(url)
    if running and running.get("version") != code_version():
        print("Trocando o programa antigo, que ainda estava aberto, pelo novo...")
        if not replace_running(url, args.port):
            print("Não consegui fechar o programa antigo. Reinicie o computador e abra o app de novo.")
            return 1
        running = None
    if running:
        if not args.same_window:
            open_window(url)
        return 0
    if args.detach:
        return launch_detached(url)
    if not common.CONFIG_FILE.exists():
        shutil.copyfile(common.CONFIG_EXAMPLE, common.CONFIG_FILE)

    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # the window polls every 2 s
    store = Store()
    manager = Manager(store)
    app = create_app(store, manager)
    repair.find_node()
    repair.find_ffmpeg()
    server = make_server("127.0.0.1", args.port, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    manager.start()
    if not (args.no_window or args.same_window):
        open_window(url)

    # Closing the window ends the app, but never in the middle of a video, and not
    # while the autopilot is on. Counting ticks (not clock time) ignores PC sleep.
    idle, seen = 0, 0
    try:
        while (args.no_window or idle < IDLE_LIMIT) and not app.quit.wait(10):
            active = app.last_seen != seen or manager.is_working() or store.settings()["autopilot"]
            idle, seen = 0 if active else idle + 1, app.last_seen
    except KeyboardInterrupt:
        pass
    manager.stop()
    server.shutdown()
    server.server_close()
    for _ in range(20):  # let a video in progress close its programs; the next app resumes it
        if not manager.busy:
            break
        time.sleep(0.5)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        common.log_error("app")
        raise
