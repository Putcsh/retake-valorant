"""Application de bureau « Retake » : glisser une VOD ou un lien, lancer l'analyse, ouvrir le 2D replay.

Usage: python app.py            fenêtre de bureau
       python app.py --serveur  serveur seul sur http://127.0.0.1:8765 (tests dans un navigateur)
"""
import glob
import json
import multiprocessing
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, "frozen", False)  # .exe Windows (PyInstaller) : pages et outils sont embarqués
RES = getattr(sys, "_MEIPASS", HERE)  # pages, thème, lecteur, icône, bin/ (ffmpeg, deno)
# Données (vidéos, analyses, cache) : à côté du code en développement, dans le profil de l'utilisateur pour le .exe
DATA = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Retake") if FROZEN else HERE
os.environ["VALORANT_DATA"] = DATA  # lu par analyse_vod (cache), y compris dans ses processus de calcul
sys.path.insert(0, HERE)
# Lancée depuis le Finder, l'app hérite d'un PATH minimal : ffmpeg et node viennent de Homebrew. Sous Windows, bin/.
os.environ["PATH"] = os.pathsep.join([os.path.join(RES, "bin"), "/opt/homebrew/bin", "/usr/local/bin", os.environ.get("PATH", "")])
import analyse_vod  # noqa: E402

PORT = 8765
ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
VODS, ANALYSES = os.path.join(DATA, "vods"), os.path.join(DATA, "analyses")
FOLDERS = os.path.join(DATA, "dossiers.json")
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".webm", ".m4v"}
FORMAT = "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/b[height<=1080]/b"  # H.264 : lisible par la fenêtre WebKit

jobs, todo = {}, queue.Queue()


SEPARATORS = re.compile(r"\s+[—–|-]\s+")
EVENT = re.compile(r"\b(VALORANT|VCT|Champions|Masters|Challengers|Game Changers|Ascension)\b", re.I)


def parse_title(title):
    """« NRG vs. FNC — VALORANT Champions Paris — Grand Finals — Map 01 » -> équipes, compétition, phase, n° de map."""
    info, rest = {}, []
    parts = SEPARATORS.split((title or "").strip())
    for part in parts:
        teams = re.split(r"\s+vs\.?\s+", part, flags=re.I)
        if len(teams) == 2 and "teams" not in info:
            a, b = teams[0].split(), teams[1].split()
            # titre sans séparateurs (« NRG vs FNC VCT Champions… ») : on ne garde que le mot collé au « vs »
            info["teams"] = [" ".join(a if len(a) <= 3 else a[-1:]), " ".join(b if len(b) <= 3 else b[:1])]
        elif m := re.fullmatch(r"(?:Map|Game)\s*0*(\d+)", part.strip(), re.I):
            info["game"] = int(m[1])
        elif EVENT.search(part) and "event" not in info:
            info["event"] = re.sub(r"^VALORANT\s+", "", part.strip(), flags=re.I)
        elif part.strip():
            rest.append(part.strip())
    if "game" not in info and (m := re.search(r"\b(?:Map|Game)\s*0*(\d+)\b", title or "", re.I)):
        info["game"] = int(m[1])
    if rest and len(parts) > 1:  # un titre d'un seul bloc (« ma vod ») n'a pas de phase
        info["stage"] = " · ".join(rest)
    return info


def video_title(name):
    base, ext = os.path.splitext(name)
    return base if ext.lower() in VIDEO_EXT else name  # « NRG vs. FNC » : le point n'est pas une extension


def parse_teams(text):
    names = re.split(r"\s+(?:vs\.?\s+)?|\s*[/,-]\s*", (text or "").strip())
    return names if len(names) == 2 and all(names) else None


def save(job):
    os.makedirs(os.path.join(ANALYSES, job["id"]), exist_ok=True)
    with open(os.path.join(ANALYSES, job["id"], "meta.json"), "w") as f:
        json.dump(job, f, ensure_ascii=False)


def set_title(job, title):
    job["title"], job["match"] = title, parse_title(title)
    if not job.get("teams_user"):  # les équipes saisies à la main priment sur le titre
        job["teams"] = job["match"].get("teams")


def new_job(title, source, teams=None):
    job = {"id": uuid.uuid4().hex[:8], "source": source, "teams": teams, "teams_user": bool(teams),
           "status": "attente", "label": "En attente", "progress": 0, "created": time.time()}
    set_title(job, title)
    jobs[job["id"]] = job
    return job


def delete_job(jid):
    job = jobs[jid]
    if job["status"] in ("telechargement", "analyse"):
        raise ValueError("Analysis in progress: wait until it ends to delete it.")
    del jobs[jid]
    shutil.rmtree(os.path.join(ANALYSES, jid), ignore_errors=True)
    # Fichiers créés par l'app (téléchargement, envoi, lien vers un fichier glissé). Le fichier d'origine n'est jamais touché.
    for f in glob.glob(os.path.join(VODS, glob.escape(jid) + "*")):
        os.remove(f)


def save_annotations(jid, rnd, items, map_index=None):
    """Annotations d'un round du replay (dessins du lecteur), dans analyses/<id>/maps/<n°>/annotations.json
    (analyses/<id>/annotations.json pour les analyses d'avant le découpage par map)."""
    if jid not in jobs or not isinstance(items, list):
        raise ValueError("Invalid annotation.")
    folder = os.path.join(ANALYSES, jid) if map_index is None else os.path.join(ANALYSES, jid, "maps", str(int(map_index)))
    if not os.path.isdir(folder):
        raise ValueError("Unknown map.")
    path = os.path.join(folder, "annotations.json")
    notes = json.load(open(path)) if os.path.exists(path) else {}
    notes[str(rnd)] = items
    with open(path, "w") as f:
        json.dump(notes, f, ensure_ascii=False)
    return {"ok": True}


def load_folders():
    return json.load(open(FOLDERS)) if os.path.exists(FOLDERS) else []


def edit_folders(action, name):
    """Dossiers de rangement de la bibliothèque. Supprimer un dossier ne supprime pas ses analyses."""
    folders, name = load_folders(), name.strip()
    if action == "creer":
        if not 0 < len(name) <= 40:
            raise ValueError("Folder name: 1 to 40 characters.")
        if name not in folders:
            folders.append(name)
    elif action == "supprimer":
        folders = [f for f in folders if f != name]
        for job in jobs.values():
            if job.get("folder") == name:
                job["folder"] = None
                save(job)
    else:
        raise ValueError("Unknown action.")
    with open(FOLDERS, "w") as f:
        json.dump(folders, f, ensure_ascii=False)
    return folders


def queue_job(job, video=None):
    job["video"] = video
    save(job)
    todo.put(job["id"])
    return job


def start_from_path(path, teams=None):
    path = os.path.abspath(os.path.expanduser(path))
    ext = os.path.splitext(path)[1].lower()
    if not os.path.isfile(path) or ext not in VIDEO_EXT:
        raise ValueError("Video file not found or format not supported (mp4, mkv, mov, webm).")
    job = new_job(video_title(os.path.basename(path)), path, teams)
    if os.path.dirname(path) != VODS:  # lien symbolique : la vidéo reste où elle est, le lecteur la trouve dans vods/
        link = os.path.join(VODS, job["id"] + ext)
        try:
            os.symlink(path, link)
            path = link
        except OSError:
            pass  # Windows sans droits de lien : le serveur retrouve la vidéo d'origine par son nom (cf. translate_path)
    return queue_job(job, path)


def start_from_url(url, teams=None):
    if not re.match(r"https?://\S+$", url or ""):
        raise ValueError("Invalid link: paste a full YouTube or Twitch address.")
    return queue_job(new_job(url, url, teams))


def download(job):
    # reprises espacées de 5 s : tient environ 2 min de coupure réseau ; « Relancer » reprend le fichier .part
    # .exe : sys.executable est l'app elle-même, relancée en mode yt-dlp (cf. main)
    cmd = [sys.executable, *(["--yt-dlp"] if FROZEN else ["-m", "yt_dlp"]), "--js-runtimes", "node", "--newline",
           "--progress", "--no-simulate",
           "--retries", "30", "--fragment-retries", "30", "--retry-sleep", "5",
           "-O", "before_dl:TITLE %(title)s", "-O", "after_move:FILE %(filepath)s",
           "-f", FORMAT, "--merge-output-format", "mp4", "-o", os.path.join(VODS, job["id"] + ".%(ext)s"),
           "--", job["source"]]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", **analyse_vod.NO_WINDOW)
    path, tail, part = None, [], 0
    for line in proc.stdout:
        tail = (tail + [line.strip()])[-4:]
        if line.startswith("TITLE "):
            set_title(job, line[6:].strip())
            save(job)
        elif line.startswith("FILE "):
            path = line[5:].strip()
        elif "Destination:" in line:
            part += 1  # vidéo puis audio
        elif m := re.search(r"\[download\]\s+([\d.]+)%", line):
            job["progress"] = float(m[1]) / 100
            job["label"] = "Downloading " + ("audio" if part > 1 else "video")
    if proc.wait() != 0 or not path:
        msg = " ".join(tail)
        if re.search(r"resolve|Errno 8|timed out|Connection|Network", msg, re.I):
            raise RuntimeError("Connection lost during the download. Retry resumes where it stopped.")
        raise RuntimeError("Download failed: " + msg[-200:])
    return path


def worker():
    while True:
        job = jobs.get(todo.get())
        if job is None:
            continue  # supprimée pendant qu'elle attendait
        try:
            if not job.get("video"):
                job.update(status="telechargement", label="Downloading", progress=0)
                job["video"] = download(job)
            job.update(status="analyse", label="Analysing the video", progress=0)
            save(job)
            summary = analyse_vod.run(job["video"], os.path.join(ANALYSES, job["id"]), job["teams"],
                                      progress=lambda f, label: job.update(progress=min(f, 1), label=label))
            job.update(summary, status="termine", label="Done", progress=1)
        except Exception as e:  # l'erreur s'affiche dans la bibliothèque, l'app continue
            job.update(status="erreur", label=str(e)[:400])
        save(job)


def load_library():
    for jid in os.listdir(ANALYSES):
        try:
            job = json.load(open(os.path.join(ANALYSES, jid, "meta.json")))
        except (OSError, ValueError):
            continue
        if job["status"] not in ("termine", "erreur"):
            job.update(status="erreur", label="Interrupted: the app was closed during the analysis.")
        job.setdefault("match", parse_title(video_title(job["title"])))  # analyses créées avant la lecture du titre
        jobs[jid] = job


class Handler(SimpleHTTPRequestHandler):
    """Fichiers statiques (avec Range, indispensable pour naviguer dans la vidéo) + petite API JSON."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=RES, **kwargs)

    def translate_path(self, path):
        """Pages depuis RES, vidéos et analyses depuis DATA (identiques en développement)."""
        self.directory = DATA if path.startswith(("/vods/", "/analyses/")) else RES
        local = super().translate_path(path)
        if path.startswith("/vods/") and not os.path.exists(local):  # vidéo glissée sans lien symbolique (Windows)
            name = os.path.basename(local)
            local = next((j["video"] for j in jobs.values() if j.get("video") and os.path.basename(j["video"]) == name), local)
        return local

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")  # après une mise à jour de l'app, jamais d'ancienne page en cache
        super().end_headers()

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/jobs":
            return self.send_json(sorted(jobs.values(), key=lambda j: -j["created"]))
        if self.path == "/api/ping":
            return self.send_json({"ok": True})
        if self.path == "/api/dossiers":
            return self.send_json(load_folders())
        self.remaining = None
        super().do_GET()

    def send_head(self):
        path, rng = self.translate_path(self.path), self.headers.get("Range")
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
        if not m or not os.path.isfile(path) or not (m[1] or m[2]):
            return super().send_head()
        size = os.path.getsize(path)
        start = int(m[1]) if m[1] else max(size - int(m[2]), 0)
        end = min(int(m[2]) if m[1] and m[2] else size - 1, size - 1)
        if start > end:
            self.send_error(416)
            return None
        f = open(path, "rb")
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.remaining = end - start + 1
        return f

    def copyfile(self, source, outputfile):
        try:
            if self.remaining is None:
                return super().copyfile(source, outputfile)
            while self.remaining > 0 and (chunk := source.read(min(self.remaining, 1 << 20))):
                outputfile.write(chunk)
                self.remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # le lecteur vidéo coupe souvent ses requêtes en cours de route

    def do_POST(self):
        if self.headers.get("Origin") not in ORIGINS | {None}:
            return self.send_json({"error": "Origin refused"}, 403)  # une page web tierce ne pilote pas l'app
        route = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(route.query).items()}
        try:
            if route.path == "/api/upload":
                return self.send_json(self.upload(query))
            length = int(self.headers.get("Content-Length") or 0)
            if length > 2_000_000:
                return self.send_json({"error": "Request too large"}, 413)
            body = self.rfile.read(length).decode()
            data = json.loads(body) if "json" in self.headers.get("Content-Type", "") else \
                {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
            if route.path == "/api/analyse":
                teams = parse_teams(data.get("teams"))
                job = start_from_url(data["url"], teams) if data.get("url") else start_from_path(data.get("path", ""), teams)
                return self.send_json(job)
            if route.path == "/api/supprimer":
                delete_job(data["id"])
                return self.send_json({"ok": True})
            if route.path == "/api/relancer":
                job = jobs[data["id"]]
                if job["status"] != "erreur":
                    raise ValueError("Only a failed analysis can be retried.")
                job.update(status="attente", label="Waiting", progress=0)
                save(job)
                todo.put(job["id"])
                return self.send_json(job)
            if route.path == "/api/annotations":
                return self.send_json(save_annotations(data["id"], int(data["round"]), data["items"], data.get("map")))
            if route.path == "/api/dossiers":
                return self.send_json(edit_folders(data["action"], str(data["nom"])))
            if route.path == "/api/classer":
                folder = data.get("dossier") or None
                if folder is not None and folder not in load_folders():
                    raise ValueError("Unknown folder.")
                jobs[data["id"]]["folder"] = folder
                save(jobs[data["id"]])
                return self.send_json({"ok": True})
            self.send_json({"error": "Unknown route"}, 404)
        except (ValueError, KeyError) as e:
            self.send_json({"error": str(e)}, 400)

    def upload(self, query):
        """Fichier envoyé par le navigateur (mode --serveur). Dans la fenêtre de bureau, on passe par le chemin."""
        name = os.path.basename(query.get("name", ""))
        ext = os.path.splitext(name)[1].lower()
        if ext not in VIDEO_EXT:
            raise ValueError("Format not supported (mp4, mkv, mov, webm).")
        job = new_job(video_title(name), "upload", parse_teams(query.get("teams")))
        dst, left = os.path.join(VODS, job["id"] + ext), int(self.headers.get("Content-Length") or 0)
        with open(dst, "wb") as f:
            while left > 0 and (chunk := self.rfile.read(min(left, 1 << 20))):
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(dst)
            del jobs[job["id"]]
            raise ValueError("Upload interrupted.")
        return queue_job(job, dst)


def desktop_window():
    import webview
    from webview.dom import DOMEventHandler

    if sys.platform == "darwin":  # le processus est le Python du système : on lui donne le nom et l'icône de l'app
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle
        NSBundle.mainBundle().infoDictionary()["CFBundleName"] = "Retake"
        if os.path.exists(icon := os.path.join(RES, "icon.png")):
            NSApplication.sharedApplication().setApplicationIconImage_(NSImage.alloc().initWithContentsOfFile_(icon))

    class Api:
        def choisir_fichier(self):
            res = window.create_file_dialog(webview.FileDialog.OPEN, file_types=(
                "Videos (*.mp4;*.mkv;*.mov;*.webm;*.m4v)",))
            return res[0] if res else None

    def on_drop(event):
        teams = parse_teams(window.evaluate_js("document.getElementById('teams')?.value || ''"))
        for f in event["dataTransfer"].get("files", []):
            if path := f.get("pywebviewFullPath"):
                try:
                    start_from_path(path, teams)
                except ValueError as e:
                    window.evaluate_js(f"window.showError({json.dumps(str(e))})")

    def on_loaded():
        zone = window.dom.get_element("#drop")  # seulement sur l'écran d'accueil
        if zone:
            zone.on("drop", DOMEventHandler(on_drop, prevent_default=True))

    window = webview.create_window("Retake", f"http://127.0.0.1:{PORT}/", js_api=Api(),
                                   width=1440, height=900, min_size=(1000, 680), background_color="#07090d")
    window.events.loaded += on_loaded
    webview.start()


def selftest():
    assert parse_title("NRG vs. FNC — VALORANT Champions Paris — Grand Finals — Map 01") == {
        "teams": ["NRG", "FNC"], "event": "Champions Paris", "stage": "Grand Finals", "game": 1}
    assert parse_title("Team Heretics vs. EDG - VALORANT Champions Seoul - Grand Final - Map 3") == {
        "teams": ["Team Heretics", "EDG"], "event": "Champions Seoul", "stage": "Grand Final", "game": 3}
    assert parse_title("G2 vs. T1 - VALORANT Masters Bangkok - Grand Final")["event"] == "Masters Bangkok"
    assert parse_title("NRG vs FNC VCT Champions Grand Final Map 2") == {"teams": ["NRG", "FNC"], "game": 2}
    assert parse_title("map1") == {"game": 1} and parse_title("ma vod") == {}
    assert video_title("NRG vs. FNC — Map 01.mp4") == "NRG vs. FNC — Map 01"
    assert video_title("NRG vs. FNC — Map 01") == "NRG vs. FNC — Map 01"
    assert parse_teams("NRG FNC") == ["NRG", "FNC"] and parse_teams("NRG vs FNC") == ["NRG", "FNC"]
    analyse_vod.selftest()
    # OCR (Vision sur Mac, RapidOCR sous Windows) : vérifie aussi que le .exe embarque bien ses modèles
    img = analyse_vod.np.zeros((40, 240, 3), analyse_vod.np.uint8)
    analyse_vod.cv2.putText(img, "ROUND 12", (8, 30), analyse_vod.cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
    assert "12" in analyse_vod.hud.ocr(img), analyse_vod.hud.ocr(img)
    print("selftest ok")


def main():
    os.makedirs(VODS, exist_ok=True)
    os.makedirs(ANALYSES, exist_ok=True)
    load_library()
    threading.Thread(target=worker, daemon=True).start()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    except OSError:
        print(f"Port {PORT} already in use: the window uses the server already running.", flush=True)
    if "--serveur" in sys.argv:
        print(f"http://127.0.0.1:{PORT}", flush=True)
        threading.Event().wait()
    else:
        desktop_window()  # fermer la fenêtre quitte l'app (serveur et analyse en cours compris)


if __name__ == "__main__":
    multiprocessing.freeze_support()  # .exe : les processus de calcul relancent l'app, ils s'arrêtent ici
    if sys.argv[1:2] == ["--yt-dlp"]:  # .exe : téléchargement par yt-dlp embarqué (cf. download)
        import yt_dlp
        sys.exit(yt_dlp.main(sys.argv[2:]))
    if "--selftest" in sys.argv:
        try:
            selftest()
        except Exception:  # .exe sans console : un code de sortie plutôt qu'une boîte d'erreur qui bloquerait la CI
            import traceback
            traceback.print_exc()
            sys.exit(1)
    else:
        main()
