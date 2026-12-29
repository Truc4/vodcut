"""The local web server behind the editor page. Only reachable from this computer."""

import json
import mimetypes
import re
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import effects, render, transcript
from .media import Cancelled, MediaError
from .project import Store, check, check_settings

WEB = Path(__file__).parent / "web"
STATIC = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}


class Job:
    """One slow thing at a time: an export, a preview, or a transcription."""

    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.cancel = threading.Event()
        self.status = {"state": "idle"}

    def start(self, kind, target, work):
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("Still busy with something else. Wait for it, or cancel it.")
            self.cancel = threading.Event()
            self.status = {"state": "running", "kind": kind, "progress": 0}
            self.thread = threading.Thread(target=self._run, args=(kind, target, work), daemon=True)
            self.thread.start()

    def _run(self, kind, target, work):
        try:
            work(lambda p: self.status.update(progress=p), self.cancel)
            self.status = {"state": "done", "kind": kind, "path": str(target)}
        except Cancelled:
            self.status = {"state": "cancelled", "kind": kind}
        except MediaError as error:
            self.status = {"state": "failed", "kind": kind, "error": str(error)}
        except Exception as error:
            traceback.print_exc()
            self.status = {"state": "failed", "kind": kind, "error": f"{type(error).__name__}: {error}"}

    def stop(self):
        self.cancel.set()
        if self.thread:
            self.thread.join(10)


class App:
    def __init__(self, store: Store, probabilities, peaks, playable: Path, encoder: str, whisper: str):
        self.store, self.media = store, store.media
        self.probabilities, self.peaks = probabilities, peaks
        self.playable, self.encoder, self.whisper = playable, encoder, whisper
        self.words = transcript.load(store.transcript)
        self.preview_file = store.folder / "preview.mp4"
        self.job, self.save_lock = Job(), threading.Lock()

    def state(self):
        m = self.media
        return {"name": m.path.name, "duration": m.duration, "width": m.width, "height": m.height,
                "fps": float(m.fps), "peakStep": 0.032, "project": (project := self.store.load()),
                "words": self.words, "cues": self.cues(project), **effects.describe()}

    def cues(self, project):
        fps = self.media.fps
        spans = [(float(a / fps), float(b / fps)) for a, b in render.kept_frames(self.media, project)]
        return transcript.cues(self.words or [], project["corrections"], spans)

    def save(self, body):
        with self.save_lock:
            return {"cues": self.cues(self.store.save(body))}

    def transcribe(self, body):
        def work(progress, cancel):
            words = transcript.transcribe(self.media, self.probabilities, self.whisper, progress, cancel)
            with self.save_lock:
                transcript.save(self.store.transcript, words)
                self.words = words
                project = self.store.load()
                if project["corrections"]:  # they refer to the old words by number
                    self.store.save({**project, "corrections": {}})
        self.job.start("transcribe", self.store.transcript, work)
        return {}

    def words_and_cues(self):
        return {"words": self.words, "cues": self.cues(self.store.load())}

    def detect(self, body):
        settings = check_settings(body)
        return {"settings": settings, "sections": self.store.detect(self.probabilities, settings)}

    def export(self, body):
        project = check(body, self.media.duration)
        stem, n = self.media.path.stem, 1
        while True:
            target = self.media.path.with_name(f"{stem}_cut{'' if n == 1 else f'-{n}'}.mp4")
            if not target.exists() and not target.with_suffix(".srt").exists():
                break
            n += 1
        self.job.start("export", target, lambda progress, cancel: render.export(
            self.media, project, self.cues(project), target, self.store.folder, self.encoder, progress, cancel))
        return {}

    def preview(self, body):
        project = check(body["project"], self.media.duration)
        start, end = float(body["start"]), float(body["end"])
        # For a long stretch, the first part is enough to judge an effect.
        clips = render.clips_of(self.media, project, (start, min(end, start + 20)))
        cues = self.cues(project) if project["subtitles"] else ()
        self.job.start("preview", self.preview_file, lambda progress, cancel: render.render(
            self.media, clips, project["layouts"], self.preview_file, self.store.folder, "quick", progress, cancel, 540, cues))
        return {}

    def cancel(self, body):
        self.job.cancel.set()
        return {}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, code, body: bytes, kind):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code=200):
            self._send(code, json.dumps(data).encode(), "application/json")

        def _local(self):
            # Stops other websites from reaching this server through a DNS trick.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host in ("127.0.0.1", "localhost"):
                return True
            self.close_connection = True
            self._json({"error": "local access only"}, 403)
            return False

        def do_GET(self):
            if not self._local():
                return
            path = self.path.split("?")[0]
            try:
                if path in STATIC:
                    file = WEB / STATIC[path]
                    self._send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] + "; charset=utf-8")
                elif path == "/api/state":
                    self._json(app.state())
                elif path == "/api/job":
                    self._json(app.job.status)
                elif path == "/api/words":
                    self._json(app.words_and_cues())
                elif path == "/api/peaks":
                    self._send(200, app.peaks.tobytes(), "application/octet-stream")
                elif path == "/video":
                    self._file(app.playable)
                elif path == "/preview" and app.preview_file.exists():
                    self._file(app.preview_file)
                else:
                    self._json({"error": "not found"}, 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True  # the browser moved on, e.g. by seeking
            except MediaError as error:
                self._json({"error": str(error)}, 500)

        def _file(self, file: Path):
            size = file.stat().st_size
            first, last, code = 0, size - 1, 200
            if match := re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "")):
                a, b = match.groups()
                if a:
                    first, last = int(a), min(int(b), last) if b else last
                elif b:
                    first = max(0, size - int(b))
                if first > last:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", "video/webm" if file.suffix.lower() == ".webm" else "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Cache-Control", "no-store")
            if code == 206:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            with file.open("rb") as f:
                f.seek(first)
                left = last - first + 1
                while left and (chunk := f.read(min(left, 1 << 18))):
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def do_POST(self):
            if not self._local():
                return
            # Browsers won't let another site send this type without asking us first.
            if self.headers.get("Content-Type") != "application/json":
                self.close_connection = True
                self._json({"error": "expected JSON"}, 415)
                return
            actions = {"/api/save": app.save, "/api/detect": app.detect, "/api/export": app.export,
                       "/api/preview": app.preview, "/api/cancel": app.cancel,
                       "/api/transcribe": app.transcribe}
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            action = actions.get(self.path)
            if not action:
                self._json({"error": "not found"}, 404)
                return
            try:
                self._json(action(json.loads(raw)))
            except (ValueError, KeyError, TypeError, AttributeError, MediaError) as error:
                self._json({"error": str(error)}, 400)
            except OSError as error:
                self._json({"error": f"Couldn't write: {error}"}, 500)

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Browsers drop video connections all the time.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)

    allow_reuse_address = sys.platform != "win32"  # on Windows this would share a busy port


def serve(store, probabilities, peaks, playable, encoder, whisper, port, open_browser):
    app = App(store, probabilities, peaks, playable, encoder, whisper)
    try:
        httpd = Server(("127.0.0.1", port), make_handler(app))
    except OSError:
        httpd = Server(("127.0.0.1", 0), make_handler(app))
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Editor: {url}   (Ctrl+C to quit; edits are saved as you go)")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    finally:
        app.job.stop()
        httpd.server_close()
