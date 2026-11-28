"""
WC3 Save Backup - local web server.

Listens on 127.0.0.1 only, serves the web interface from ./web and exposes
the engine as a small JSON API. Every API call must carry the per-run session
token that is embedded in the page, and the Host/Origin headers are checked,
so other websites open in your browser can't drive the app.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import traceback
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import engine as eng

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
MAX_JSON = 1 << 20
MAX_UPLOAD = 8 << 30
BID = r"(?P<bid>[A-Za-z0-9_-]{1,64})"

ROUTES = [
    ("GET", r"/api/status", "status"),
    ("GET", r"/api/backups", "backups"),
    ("POST", r"/api/backups", "create"),
    ("GET", rf"/api/backups/{BID}", "detail"),
    ("GET", rf"/api/backups/{BID}/diff", "diff"),
    ("GET", rf"/api/backups/{BID}/download", "download"),
    ("POST", rf"/api/backups/{BID}/restore", "restore"),
    ("POST", rf"/api/backups/{BID}/verify", "verify"),
    ("POST", rf"/api/backups/{BID}/update", "update"),
    ("POST", rf"/api/backups/{BID}/delete", "delete"),
    ("POST", r"/api/import", "import_zip"),
    ("GET", r"/api/log", "log"),
    ("GET", r"/api/log.csv", "log_csv"),
    ("GET", r"/api/settings", "settings_get"),
    ("POST", r"/api/settings", "settings_post"),
    ("POST", r"/api/open", "open_path"),
    ("POST", r"/api/pick-folder", "pick_folder"),
    ("POST", r"/api/startup", "startup"),
    ("POST", r"/api/shutdown", "shutdown"),
    ("POST", r"/api/game/start", "game_start"),
    ("POST", r"/api/game/close", "game_close"),
    ("POST", r"/api/game/kill", "game_kill"),
    ("GET", r"/api/playtime", "playtime"),
    ("POST", r"/api/export", "export_all"),
]


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False   # on Windows SO_REUSEADDR would let two servers share a port
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class WebApp:
    def __init__(self, engine: eng.Engine, watcher: eng.AutoBackupWatcher | None,
                 script_path: Path, startup_args: str = ""):
        self.engine = engine
        self.watcher = watcher
        self.script_path = script_path
        self.startup_args = startup_args
        self.token = secrets.token_urlsafe(32)
        self.httpd: LocalServer | None = None
        self.port = 0
        self._picker_lock = threading.Lock()

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()


def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = "WC3SaveBackup"
        sys_version = ""

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        # ---- plumbing
        def _handle(self, method: str) -> None:
            try:
                url = urllib.parse.urlsplit(self.path)
                path = url.path.rstrip("/") or "/"
                query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
                if not self._host_ok():
                    return self._error(403, "Forbidden host.")
                if path == "/api/ping":
                    return self._json({"ok": True, "app": "wc3-save-backup", "version": eng.APP_VERSION})
                if path.startswith("/api/"):
                    if not self._auth_ok(query):
                        return self._error(403, "Session expired - reload the page.", "bad_token")
                    for m, rx, name in ROUTES:
                        if m != method:
                            continue
                        match = re.fullmatch(rx, path)
                        if match:
                            result = getattr(self, "h_" + name)(query, **match.groupdict())
                            if result is not None:
                                self._json({"ok": True, **result})
                            return
                    return self._error(404, "Unknown API endpoint.")
                if method == "GET" and path in STATIC_FILES:
                    return self._static(path)
                return self._error(404, "Not found.")
            except eng.UserError as ex:
                self._error(ex.status, str(ex), ex.code)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as ex:
                traceback.print_exc()
                try:
                    self._error(500, f"Unexpected error: {ex}", "internal")
                except Exception:
                    pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}

        def _auth_ok(self, query: dict) -> bool:
            origin = self.headers.get("Origin")
            if origin and origin.lower() not in {f"http://127.0.0.1:{app.port}", f"http://localhost:{app.port}"}:
                return False
            token = self.headers.get("X-Auth-Token") or (query.get("token") if self.command == "GET" else None)
            return bool(token) and secrets.compare_digest(str(token), app.token)

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, data: dict, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _error(self, status: int, message: str, code: str = "error") -> None:
            self._json({"ok": False, "error": message, "code": code}, status)

        def _static(self, path: str) -> None:
            fname, ctype = STATIC_FILES[path]
            data = (WEB_DIR / fname).read_bytes()
            if fname == "index.html":
                data = (data.decode("utf-8").replace("{{TOKEN}}", app.token)
                        .replace("{{VERSION}}", eng.APP_VERSION).encode("utf-8"))
            self._send(200, data, ctype, {"Content-Security-Policy": CSP, "X-Frame-Options": "DENY"})

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_JSON:
                raise eng.UserError("Request too large.", status=413)
            raw = self.rfile.read(n) if n else b""
            if not raw:
                return {}
            try:
                data = json.loads(raw)
            except ValueError:
                raise eng.UserError("Invalid JSON in request.")
            if not isinstance(data, dict):
                raise eng.UserError("Invalid request.")
            return data

        def _stream_file(self, path: Path, download_name: str, ctype: str) -> None:
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            quoted = urllib.parse.quote(download_name)
            self.send_header("Content-Disposition", f"attachment; filename=\"{download_name}\"; filename*=UTF-8''{quoted}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(eng.CHUNK), b""):
                    self.wfile.write(chunk)

        # ---- API handlers
        def h_status(self, q):
            s = app.engine.status()
            s["auto"] = app.watcher.snapshot() if app.watcher else None
            s["server"] = {"port": app.port, "startup": eng.startup_enabled()}
            return s

        def h_backups(self, q):
            return {"backups": app.engine.list_backups(), "this_pc": app.engine.pc["id"]}

        def h_create(self, q):
            b = self._body()
            res = app.engine.create_backup(kind="manual", note=str(b.get("note") or "")[:500],
                                           reason=str(b.get("reason") or "")[:200])
            return {"backup": res}

        def h_detail(self, q, bid):
            return app.engine.backup_detail(bid)

        def h_diff(self, q, bid):
            return {"diff": app.engine.diff(bid)}

        def h_download(self, q, bid):
            summ, zpath = app.engine.find(bid)
            self._stream_file(zpath, summ["file"], "application/zip")
            return None

        def h_restore(self, q, bid):
            b = self._body()
            paths = b.get("paths")
            if paths is not None and not isinstance(paths, list):
                raise eng.UserError("'paths' must be a list.")
            amap = b.get("account_map") if isinstance(b.get("account_map"), dict) else None
            res = app.engine.restore(bid, mode=str(b.get("mode") or "merge"), paths=paths, account_map=amap,
                                     force=bool(b.get("force")), safety_backup=b.get("safety_backup"))
            return {"result": res}

        def h_verify(self, q, bid):
            return {"result": app.engine.verify(bid)}

        def h_update(self, q, bid):
            b = self._body()
            res = app.engine.update_backup(bid, note=b.get("note") if "note" in b else None,
                                           pinned=b.get("pinned") if "pinned" in b else None)
            return {"backup": res}

        def h_delete(self, q, bid):
            return {"deleted": app.engine.delete_backup(bid)}

        def h_import_zip(self, q):
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                raise eng.UserError("No file received.")
            if n > MAX_UPLOAD:
                raise eng.UserError("File is too large.", status=413)
            name = urllib.parse.unquote(self.headers.get("X-Filename") or "backup.zip")
            name = os.path.basename(name.replace("\\", "/"))[:200] or "backup.zip"
            dest_dir = app.engine.backups_path
            dest_dir.mkdir(parents=True, exist_ok=True)
            tmp = dest_dir / f".import-{uuid.uuid4().hex[:8]}{eng.PARTIAL_SUFFIX}"
            try:
                remaining = n
                with open(tmp, "wb") as f:
                    while remaining > 0:
                        chunk = self.rfile.read(min(eng.CHUNK, remaining))
                        if not chunk:
                            raise eng.UserError("Upload was interrupted.")
                        f.write(chunk)
                        remaining -= len(chunk)
                res = app.engine.import_backup(tmp, name)
            finally:
                tmp.unlink(missing_ok=True)
            return {"bundle": res} if res.get("bundle") else {"backup": res}

        def h_game_start(self, q):
            return {"result": app.engine.start_game()}

        def h_game_close(self, q):
            return {"result": app.engine.close_game()}

        def h_game_kill(self, q):
            return {"result": app.engine.kill_game()}

        def h_playtime(self, q):
            return {"playtime": app.engine.playtime_stats()}

        def h_export_all(self, q):
            b = self._body()
            return {"result": app.engine.export_all(b.get("folder"))}

        def h_log(self, q):
            try:
                limit = max(1, min(5000, int(q.get("limit") or 500)))
            except ValueError:
                limit = 500
            return {"entries": app.engine.read_log(limit=limit, action=q.get("action") or None,
                                                   pc=q.get("pc") or None, search=q.get("q") or None),
                    "pcs": app.engine.log_pcs(), "this_pc": app.engine.pc["id"]}

        def h_log_csv(self, q):
            body = ("﻿" + app.engine.export_log_csv()).encode("utf-8")  # BOM so Excel reads UTF-8
            self._send(200, body, "text/csv; charset=utf-8",
                       {"Content-Disposition": 'attachment; filename="wc3-backup-activity-log.csv"'})
            return None

        def h_settings_get(self, q):
            return app.engine.settings_info()

        def h_settings_post(self, q):
            b = self._body()
            return app.engine.update_settings(b.get("config") or {})

        def h_open_path(self, q):
            b = self._body()
            which = b.get("which")
            if which == "backups":
                target = app.engine.backups_path
                target.mkdir(parents=True, exist_ok=True)
            elif which == "wc3":
                target = app.engine.wc3_dir
            elif which == "backup":
                _, zpath = app.engine.find(str(b.get("id") or ""))
                subprocess.Popen(["explorer", "/select,", str(zpath)])
                return {"opened": str(zpath)}
            elif which == "file":  # e.g. an export the app just wrote - only ever shows it in Explorer
                fpath = Path(str(b.get("path") or ""))
                if not fpath.is_absolute() or not fpath.is_file() or fpath.suffix.lower() != ".zip":
                    raise eng.UserError("File not found.")
                subprocess.Popen(["explorer", "/select,", str(fpath)])
                return {"opened": str(fpath)}
            else:
                raise eng.UserError("Unknown folder.")
            if not target.exists():
                raise eng.UserError(f"Folder not found: {target}")
            os.startfile(str(target))  # type: ignore[attr-defined]
            return {"opened": str(target)}

        def h_pick_folder(self, q):
            b = self._body()
            if not app._picker_lock.acquire(blocking=False):
                raise eng.UserError("A folder picker is already open (check your taskbar).", status=409)
            try:
                return {"path": pick_folder(str(b.get("initial") or ""), str(b.get("title") or "Choose a folder"))}
            finally:
                app._picker_lock.release()

        def h_startup(self, q):
            b = self._body()
            enabled = bool(b.get("enabled"))
            eng.set_startup(enabled, app.script_path, app.startup_args)
            app.engine.log("startup", message=("Enabled" if enabled else "Disabled")
                           + " starting automatically with Windows", enabled=enabled,
                           shortcut=str(eng.startup_shortcut_path()))
            return {"startup": eng.startup_enabled()}

        def h_shutdown(self, q):
            app.engine.log("app", message="Stopped from the web interface")
            threading.Timer(0.3, app.stop).start()
            return {"stopping": True}

    return Handler


def pick_folder(initial: str, title: str) -> str:
    """Native 'choose folder' dialog. Returns '' if cancelled."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        try:
            chosen = filedialog.askdirectory(parent=root, title=title, mustexist=False,
                                             initialdir=initial if initial and Path(initial).is_dir() else None)
        finally:
            root.destroy()
        return str(Path(chosen)) if chosen else ""
    except ImportError:
        pass
    ps = ("Add-Type -AssemblyName System.Windows.Forms;"
          "$d=New-Object System.Windows.Forms.FolderBrowserDialog;$d.ShowNewFolderButton=$true;"
          f"$d.Description='{title.replace(chr(39), chr(39) * 2)}';"
          f"$d.SelectedPath='{initial.replace(chr(39), chr(39) * 2)}';"
          "if($d.ShowDialog() -eq 'OK'){$d.SelectedPath}")
    res = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True,
                         timeout=900, creationflags=eng.NO_WINDOW)
    return res.stdout.strip()


def instance_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read()).get("app") == "wc3-save-backup"
    except Exception:
        return False


def run_server(engine: eng.Engine, port: int, open_browser: bool, script_path: Path, startup_args: str = "") -> int:
    for p in range(port, port + 20):
        if instance_running(p):
            url = f"http://127.0.0.1:{p}/"
            print(f"WC3 Save Backup is already running at {url}")
            if open_browser:
                webbrowser.open(url)
            return 0
        app = WebApp(engine, None, script_path, startup_args)
        try:
            httpd = LocalServer(("127.0.0.1", p), make_handler(app))
        except OSError:
            continue
        break
    else:
        print(f"Could not find a free port between {port} and {port + 19}.", file=sys.stderr)
        return 1

    app.httpd, app.port = httpd, p
    app.watcher = eng.AutoBackupWatcher(engine)
    app.watcher.start()
    url = f"http://127.0.0.1:{p}/"
    engine.log("app", message=f"Started - web interface at {url}", version=eng.APP_VERSION,
               wc3_dir=str(engine.wc3_dir), backup_dir=str(engine.backup_dir))
    print(f"{eng.APP_NAME} {eng.APP_VERSION} is running at {url}")
    print("Keep this window open for automatic backups. Press Ctrl+C (or use 'Quit' in the page) to stop.")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        engine.log("app", message="Stopped (Ctrl+C)")
    finally:
        app.watcher.stop()
        httpd.server_close()
    print("Stopped.")
    return 0
