"""
WC3 Save Backup - core engine (Python standard library only).

Finds the Warcraft III user folder, creates self-describing ZIP backups,
restores them safely, keeps an activity log per PC, applies retention and
runs the automatic-backup watcher.

Backup folder layout:

    <backup folder>/
        backups/WC3_0007_2026-11-27_22-15-03_MYPC.zip   <- the backup (contains a manifest)
        backups/WC3_0007_2026-11-27_22-15-03_MYPC.json  <- quick-load summary, note, pinned flag
        logs/MYPC_3F9A12BC77D0.jsonl                    <- activity log, one file per PC
        repository.json                                 <- serial-number counter
"""
from __future__ import annotations

import csv
import fnmatch
import getpass
import hashlib
import io
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

try:
    import winreg
except ImportError:  # pragma: no cover - lets the engine import on non-Windows for development
    winreg = None

APP_NAME = "WC3 Save Backup"
APP_VERSION = "1.0.0"
FORMAT_VERSION = 1
MANIFEST_NAME = "_wc3backup_manifest.json"
TEMP_SUFFIX = ".wc3tmp"
PARTIAL_SUFFIX = ".partial"
CHUNK = 1 << 20
ZIP64_LIMIT = (1 << 31) - 1
GAME_PROCESSES = {"warcraft iii.exe", "war3.exe", "frozen throne.exe"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

KIND_LABELS = {
    "manual": "Manual",
    "auto": "Automatic",
    "pre-restore": "Safety copy",
    "imported": "Imported",
}

# Top-level names that identify the root of a Warcraft III user folder inside a foreign zip.
WC3_TOP_LEVEL = {
    "battlenet", "maps", "custommapdata", "customkeybindings", "war3preferences.txt", "replay",
    "logs", "errors", "screenshots", "movies", "blizzardbrowser", "save", "saved games", "campaigns",
}

# Every file is put in the first category whose pattern matches its (lower-case) relative path.
CATEGORIES = [
    {"key": "progress", "label": "Campaign progress & saved games", "default": True, "locked": True,
     "hint": "Everything under BattleNet/<account>/Campaigns: campaign unlocks (.w3p, .w3v) and saved games (.w3z).",
     "patterns": ["battlenet/*/campaigns/*", "battlenet/*/saved games/*", "battlenet/*/save/*",
                  "saved games/*", "save/*", "campaigns/*"]},
    {"key": "replays", "label": "Replays", "default": True,
     "hint": "Recorded games (.w3g).",
     "patterns": ["battlenet/*/replays/*", "replay/*", "replays/*"]},
    {"key": "mapdata", "label": "Custom map save data", "default": True,
     "hint": "Save codes and progress that custom / RPG maps write to disk.",
     "patterns": ["custommapdata/*"]},
    {"key": "settings", "label": "Game settings & hotkeys", "default": True,
     "hint": "War3Preferences.txt and custom key bindings.",
     "patterns": ["war3preferences.txt", "customkeybindings/*", "customkeys.txt"]},
    {"key": "ladder", "label": "Downloaded ladder maps", "default": False,
     "hint": "Maps/Download - the game downloads these again by itself.",
     "patterns": ["maps/download/*"]},
    {"key": "maps", "label": "Your own maps", "default": True,
     "hint": "Maps you created or copied into the Maps folder.",
     "patterns": ["maps/*"]},
    {"key": "screenshots", "label": "Screenshots", "default": False,
     "hint": "Can get large.", "patterns": ["screenshots/*"]},
    {"key": "movies", "label": "Movies", "default": False, "hint": "", "patterns": ["movies/*"]},
    {"key": "logs", "label": "Logs & crash reports", "default": False,
     "hint": "Logs and Errors folders - only useful for troubleshooting.", "patterns": ["logs/*", "errors/*"]},
    {"key": "cache", "label": "Browser cache", "default": False,
     "hint": "BlizzardBrowser - temporary data.", "patterns": ["blizzardbrowser/*"]},
    {"key": "other", "label": "Everything else", "default": True,
     "hint": "Files that don't fit the groups above (e.g. new folders a future patch or campaign adds).",
     "patterns": []},
]
CATEGORY_KEYS = [c["key"] for c in CATEGORIES]

DEFAULT_CONFIG = {
    "wc3_dir": "",                  # empty = auto-detect Documents\Warcraft III
    "backup_dir": "",               # empty = "Backups" folder inside the program folder (portable);
                                    # relative paths are relative to the program folder
    "categories": {c["key"]: c["default"] for c in CATEGORIES},
    "extra_excludes": [],           # extra glob patterns, relative to the Warcraft III folder
    "auto_on_change": True,         # back up shortly after save files change
    "auto_on_game_exit": True,      # back up when Warcraft III closes
    "auto_interval_minutes": 0,     # 0 = off
    "auto_quiet_seconds": 45,       # wait until files stop changing for this long
    "auto_min_gap_minutes": 10,     # at most one change-triggered backup per this many minutes
    "keep_auto": 25,                # retention per kind, 0 = keep all (pinned are always kept)
    "keep_pre_restore": 10,
    "keep_manual": 0,
    "safety_backup_before_restore": True,
    "verify_after_backup": True,
    "port": 8765,
    "open_browser": True,
}
BOOL_FIELDS = ("auto_on_change", "auto_on_game_exit", "safety_backup_before_restore",
               "verify_after_backup", "open_browser")
INT_FIELDS = {
    "keep_auto": (0, 1000), "keep_pre_restore": (0, 1000), "keep_manual": (0, 100000),
    "auto_interval_minutes": (0, 10080), "auto_quiet_seconds": (10, 3600),
    "auto_min_gap_minutes": (0, 1440), "port": (1024, 65535),
}


class UserError(Exception):
    """An expected problem whose message is shown to the user as-is."""

    def __init__(self, message: str, code: str = "error", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


# --------------------------------------------------------------------------- small helpers

def _now() -> datetime:
    return datetime.now().astimezone()


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_iso(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _safe_part(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", s or "").strip("-.")[:40] or "PC"


def _zip_time(mtime: float) -> tuple:
    t = time.localtime(min(max(mtime, 315619200), 4102444800))  # clamp to 1980-01-02 .. 2100
    return t[:6]


def atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}{TEMP_SUFFIX}")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def categorize(rel_lower: str) -> str:
    for cat in CATEGORIES:
        for pat in cat["patterns"]:
            if fnmatch.fnmatchcase(rel_lower, pat):
                return cat["key"]
    return "other"


def check_rel_path(rel: str) -> str:
    """Reject anything that could escape the target folder (zip-slip, drive letters, streams)."""
    if not rel or "\\" in rel or ":" in rel or "\x00" in rel or rel.startswith("/"):
        raise UserError(f"Unsafe path in backup archive: {rel!r}")
    if any(part in ("", ".", "..") for part in rel.split("/")):
        raise UserError(f"Unsafe path in backup archive: {rel!r}")
    return rel


def safe_join(root: Path, rel: str) -> Path:
    check_rel_path(rel)
    dest = root / rel
    r_root, r_dest = root.resolve(), dest.resolve()
    if r_dest != r_root and r_root not in r_dest.parents:
        raise UserError(f"Unsafe path in backup archive: {rel!r}")
    return dest


def path_selected(path: str, selection: list[str] | None) -> bool:
    """selection=None means everything. 'dir/' selects a folder with all subfolders,
    'dir/*' selects only the files directly inside that folder, anything else is an exact file."""
    if selection is None:
        return True
    low = path.lower()
    for s in selection:
        s = s.lower()
        if s.endswith("/*"):
            prefix = s[:-1]
            if low.startswith(prefix) and "/" not in low[len(prefix):]:
                return True
        elif (s.endswith("/") and low.startswith(s)) or low == s:
            return True
    return False


def remap_path(path: str, account_map: dict[str, str]) -> str:
    parts = path.split("/")
    if account_map and len(parts) > 2 and parts[0].lower() == "battlenet" and parts[1] in account_map:
        parts[1] = account_map[parts[1]]
    return "/".join(parts)


def accounts_in(paths) -> list[str]:
    found = set()
    for p in paths:
        parts = p.split("/")
        if len(parts) > 2 and parts[0].lower() == "battlenet":
            found.add(parts[1])
    return sorted(found)


def _fingerprint(pairs) -> str:
    """Content fingerprint of a set of files: sha256 over sorted (path, sha256)."""
    h = hashlib.sha256()
    for path, sha in sorted((p.lower(), s) for p, s in pairs):
        h.update(f"{path}\t{sha}\n".encode("utf-8"))
    return h.hexdigest()


def _save_info(f: dict | None) -> dict | None:
    if not f:
        return None
    p = PurePosixPath(f["path"])
    return {"name": p.stem, "folder": p.parent.name, "path": f["path"], "mtime": f.get("mtime")}


def detect_root_prefix(names: list[str]) -> str:
    """For zips made by hand: strip wrapper folders like 'Warcraft III/' until WC3 content is at the root."""
    prefix = ""
    for _ in range(4):
        rest = [n[len(prefix):] for n in names if n.startswith(prefix)]
        if not rest:
            return prefix
        tops = {r.split("/", 1)[0] for r in rest}
        if any(t.lower() in WC3_TOP_LEVEL for t in tops):
            return prefix
        if len(tops) == 1 and all("/" in r for r in rest):
            prefix += rest[0].split("/", 1)[0] + "/"
        else:
            return prefix
    return prefix


# --------------------------------------------------------------------------- Windows specifics

def _reg_value(root, subkey: str, name: str):
    if winreg is None:
        return None
    for view in (getattr(winreg, "KEY_WOW64_64KEY", 0), getattr(winreg, "KEY_WOW64_32KEY", 0)):
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ | view) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            continue
    return None


def documents_dir() -> Path:
    """The real Documents folder, also when it was moved (e.g. redirected to OneDrive)."""
    if winreg is not None:
        v = _reg_value(winreg.HKEY_CURRENT_USER,
                       r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders", "Personal")
        if v:
            p = Path(os.path.expandvars(v))
            if p.is_dir():
                return p
    return Path.home() / "Documents"


def detect_wc3_dir() -> Path:
    candidates = [documents_dir() / "Warcraft III",
                  Path.home() / "OneDrive" / "Documents" / "Warcraft III",
                  Path.home() / "Documents" / "Warcraft III"]
    for c in candidates:
        if c.is_dir():
            return c
    return candidates[0]


def default_backup_dir(app_dir: Path) -> Path:
    """Backups live next to the program, so copying the program folder takes them along."""
    return app_dir / "Backups"


_PC: dict | None = None


def pc_identity() -> dict:
    """Computer name, Windows user and a stable PC ID (hash of the Windows MachineGuid)."""
    global _PC
    if _PC is None:
        name = os.environ.get("COMPUTERNAME") or platform.node() or "PC"
        try:
            user = getpass.getuser()
        except Exception:
            user = "unknown"
        guid = None
        if winreg is not None:
            guid = _reg_value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", "MachineGuid")
        seed = guid or f"{name}|{uuid.getnode()}"
        digest = hashlib.sha256(f"wc3-save-backup|{seed}".encode()).hexdigest()[:12].upper()
        _PC = {"name": name, "user": user, "id": "-".join(digest[i:i + 4] for i in range(0, 12, 4)),
               "os": f"{platform.system()} {platform.release()} (build {platform.version()})"}
    return dict(_PC)


_GAME_CACHE: dict = {"t": 0.0, "v": None}


def game_info() -> dict:
    """Install folder and game version (read from the Battle.net .build.info file)."""
    if _GAME_CACHE["v"] is not None and time.time() - _GAME_CACHE["t"] < 300:
        return dict(_GAME_CACHE["v"])
    install, version = None, None
    if winreg is not None:
        install = _reg_value(winreg.HKEY_LOCAL_MACHINE,
                             r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Warcraft III", "InstallLocation")
    if install:
        try:
            lines = (Path(install) / ".build.info").read_text(encoding="utf-8", errors="replace").splitlines()
            header = [h.split("!")[0] for h in lines[0].split("|")]
            for line in lines[1:]:
                row = dict(zip(header, line.split("|")))
                if row.get("Version") and row.get("Active", "1") == "1":
                    version = row["Version"]
                    break
        except (OSError, IndexError):
            pass
    info = {"install_dir": install, "version": version}
    _GAME_CACHE.update(t=time.time(), v=info)
    return dict(info)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]


def _process_names() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            raise OSError("snapshot failed")
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            names = []
            ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                names.append(entry.szExeFile)
                ok = _k32.Process32NextW(snap, ctypes.byref(entry))
            return names
        finally:
            _k32.CloseHandle(snap)
    except Exception:
        try:
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                 errors="replace", timeout=15, creationflags=NO_WINDOW).stdout
            return [line.split('","', 1)[0].strip('"') for line in out.splitlines() if line.startswith('"')]
        except Exception:
            return []


def running_game_processes() -> list[str]:
    return sorted({n for n in _process_names() if n.lower() in GAME_PROCESSES})


def startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "WC3 Save Backup.lnk"


def startup_enabled() -> bool:
    return startup_shortcut_path().exists()


def set_startup(enabled: bool, script: Path, extra_args: str = "") -> None:
    """Create/remove a Startup-folder shortcut that runs the app silently at Windows sign-in."""
    lnk = startup_shortcut_path()
    if not enabled:
        lnk.unlink(missing_ok=True)
        return
    exe = Path(sys.executable)
    target = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe

    def q(v) -> str:
        return str(v).replace("'", "''")

    args = f'"{script}" --no-browser {extra_args}'.strip()
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
          f"$s.TargetPath='{q(target)}';$s.Arguments='{q(args)}';"
          f"$s.WorkingDirectory='{q(script.parent)}';"
          "$s.Description='WC3 Save Backup - automatic Warcraft III save backups';$s.Save()")
    res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                         capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    if res.returncode != 0 or not lnk.exists():
        raise UserError(f"Could not create the startup shortcut: {res.stderr.strip() or 'unknown error'}")


# --------------------------------------------------------------------------- config

def load_config(path: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if k == "categories" and isinstance(v, dict):
                    cfg["categories"].update({kk: bool(vv) for kk, vv in v.items() if kk in CATEGORY_KEYS})
                elif k in cfg:
                    cfg[k] = v
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as ex:
        print(f"Warning: could not read {path} ({ex}); using defaults.", file=sys.stderr)
    cfg["categories"]["progress"] = True
    return cfg


# --------------------------------------------------------------------------- scanning

class Scope:
    """Which files of the Warcraft III folder are part of a backup."""

    def __init__(self, categories: dict | None = None, extra_excludes: list | None = None):
        cats = categories or {}
        self.categories = {c["key"]: bool(cats.get(c["key"], c["default"])) for c in CATEGORIES}
        self.categories["progress"] = True
        self.extra = [str(p).strip().replace("\\", "/").lower() for p in (extra_excludes or []) if str(p).strip()]
        # Folders that can be skipped entirely while walking (e.g. the browser cache).
        enabled_literals = [p for c in CATEGORIES if self.categories[c["key"]] for p in c["patterns"]]
        self.prune = []
        for c in CATEGORIES:
            if self.categories[c["key"]]:
                continue
            for p in c["patterns"]:
                if p.endswith("/*") and not any(ch in p[:-2] for ch in "*?["):
                    prefix = p[:-1]
                    if not any(e.startswith(prefix) and e != p for e in enabled_literals):
                        self.prune.append(prefix)

    def check(self, rel: str) -> tuple[bool, str]:
        low = rel.lower()
        cat = categorize(low)
        if not self.categories.get(cat, True):
            return False, cat
        for p in self.extra:
            if fnmatch.fnmatchcase(low, p) or fnmatch.fnmatchcase(low, p.rstrip("/") + "/*"):
                return False, cat
        return True, cat

    def to_dict(self) -> dict:
        return {"categories": dict(self.categories), "extra_excludes": list(self.extra)}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Scope":
        d = d or {}
        return cls(d.get("categories"), d.get("extra_excludes"))


def scan_folder(root: Path, scope: Scope | None = None, included_only: bool = False) -> list[dict]:
    out: list[dict] = []
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        if included_only and scope is not None:
            dirnames[:] = [d for d in dirnames
                           if not any((rel_dir + d + "/").lower().startswith(p) for p in scope.prune)]
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.endswith(TEMP_SUFFIX):
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = rel_dir + fn
            included, cat = scope.check(rel) if scope else (True, categorize(rel.lower()))
            if included_only and not included:
                continue
            out.append({"path": rel, "size": st.st_size, "mtime": st.st_mtime, "mtime_ns": st.st_mtime_ns,
                        "category": cat, "included": included})
    return out


def quick_signature(entries: list[dict]) -> str:
    h = hashlib.sha1()
    for e in sorted(entries, key=lambda e: e["path"].lower()):
        h.update(f"{e['path'].lower()}|{e['size']}|{e['mtime_ns']}\n".encode("utf-8"))
    return h.hexdigest()


def account_summary(wc3: Path) -> list[dict]:
    root = wc3 / "BattleNet"
    out = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        saves, progress = [], 0
        for p in d.rglob("*"):
            ext = p.suffix.lower()
            try:
                if ext == ".w3z" and p.is_file():
                    saves.append((p.stat().st_mtime, p))
                elif ext in (".w3p", ".w3v") and p.is_file():
                    progress += 1
            except OSError:
                continue
        latest = max(saves, default=None, key=lambda t: t[0])
        out.append({"id": d.name, "save_count": len(saves), "progress_files": progress,
                    "latest_save": ({"name": latest[1].stem, "folder": latest[1].parent.name, "mtime": latest[0]}
                                    if latest else None)})
    return out


class HashCache:
    """sha256 of files, cached by (path, size, mtime) so repeated checks are cheap."""

    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()

    def sha256(self, path: Path, size: int, mtime_ns: int) -> str:
        key = (str(path).lower(), size, mtime_ns)
        with self._lock:
            v = self._d.get(key)
        if v:
            return v
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
        v = h.hexdigest()
        self.put(path, size, mtime_ns, v)
        return v

    def put(self, path: Path, size: int, mtime_ns: int, sha: str) -> None:
        with self._lock:
            if len(self._d) > 50000:
                self._d.clear()
            self._d[(str(path).lower(), size, mtime_ns)] = sha


def summarize_manifest(m: dict) -> dict:
    files = m.get("files", [])
    saves = [f for f in files if f["path"].lower().endswith(".w3z")]
    cats: dict = {}
    for f in files:
        c = cats.setdefault(f.get("category") or categorize(f["path"].lower()), {"count": 0, "size": 0})
        c["count"] += 1
        c["size"] += f.get("size", 0)
    s = {k: v for k, v in m.items() if k != "files"}
    s.update(file_count=len(files), total_size=sum(f.get("size", 0) for f in files), save_count=len(saves),
             latest_save=_save_info(max(saves, key=lambda f: f.get("mtime") or 0, default=None)),
             categories=cats)
    return s


def brief(b: dict | None) -> dict | None:
    if not b:
        return None
    return {"id": b.get("id"), "serial": b.get("serial"), "created_at": b.get("created_at"),
            "kind": b.get("kind"), "pc": (b.get("pc") or {}).get("name")}


def _retry(fn, attempts: int = 5, delay: float = 0.4):
    for i in range(attempts):
        try:
            return fn()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay)


# --------------------------------------------------------------------------- engine

class Engine:
    def __init__(self, config_path: Path):
        self.config_path = Path(config_path).resolve()
        self.app_dir = self.config_path.parent      # relative backup paths are resolved from here
        self.config = load_config(self.config_path)
        self.pc = pc_identity()
        self.hashes = HashCache()
        self.lock = threading.RLock()          # one backup/restore/import/delete at a time
        self._log_lock = threading.Lock()
        self.busy: str | None = None
        self.generation = 0                    # bumps whenever the set of backups changes
        self._summary_cache: dict = {}
        self._manifest_cache: dict = {}
        self._fallback_log = self.config_path.parent / "local-activity-log.jsonl"
        self._cleanup_partials()

    # ---- paths
    @property
    def wc3_dir(self) -> Path:
        return self._wc3_from(self.config)

    @property
    def backup_dir(self) -> Path:
        return self._bdir_from(self.config)

    @staticmethod
    def _wc3_from(cfg: dict) -> Path:
        v = (cfg.get("wc3_dir") or "").strip()
        return Path(os.path.expandvars(v)).expanduser() if v else detect_wc3_dir()

    def _bdir_from(self, cfg: dict) -> Path:
        v = (cfg.get("backup_dir") or "").strip()
        if not v:
            return default_backup_dir(self.app_dir)
        p = Path(os.path.expandvars(v)).expanduser()
        return p if p.is_absolute() else self.app_dir / p

    def _portable_backup_setting(self, v: str) -> str:
        """Store folders inside the program folder as relative paths so the setting survives a move."""
        if not v:
            return v
        p = Path(os.path.expandvars(v)).expanduser()
        if not p.is_absolute():
            return v
        try:
            rel = p.resolve().relative_to(self.app_dir)
        except ValueError:
            return v  # somewhere else (another drive, USB, cloud folder) - keep as typed
        return "" if rel == Path("Backups") else str(rel)

    @property
    def backups_path(self) -> Path:
        return self.backup_dir / "backups"

    @property
    def logs_path(self) -> Path:
        return self.backup_dir / "logs"

    def scope(self) -> Scope:
        return Scope(self.config.get("categories"), self.config.get("extra_excludes"))

    @staticmethod
    def _check_dirs(wc3: Path, bdir: Path) -> None:
        w, b = wc3.resolve(), bdir.resolve()
        if b == w or w in b.parents:
            raise UserError("The backup folder can't be inside the Warcraft III folder "
                            "(the backups would end up backing up themselves). Pick another folder.")

    def _cleanup_partials(self) -> None:
        try:
            for p in self.backups_path.glob("*" + PARTIAL_SUFFIX):
                if time.time() - p.stat().st_mtime > 3600:
                    p.unlink(missing_ok=True)
        except OSError:
            pass

    # ---- activity log
    def _log_file(self) -> Path:
        return self.logs_path / f"{_safe_part(self.pc['name'])}_{self.pc['id'].replace('-', '')}.jsonl"

    def log(self, action: str, result: str = "ok", message: str = "", backup: dict | None = None, **details) -> dict:
        now = _now()
        entry = {"id": uuid.uuid4().hex, "ts": _iso(now), "ts_utc": _utc_iso(now), "t": round(time.time(), 6),
                 "action": action,
                 "result": result, "message": message,
                 "pc": {"name": self.pc["name"], "user": self.pc["user"], "id": self.pc["id"]},
                 "backup": {"id": backup.get("id"), "serial": backup.get("serial")} if backup else None,
                 "details": details}
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with self._log_lock:
            for target in (self._log_file(), self._fallback_log):
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                    break
                except OSError:
                    continue
        return entry

    def _log_sources(self) -> list[Path]:
        files = []
        try:
            files += sorted(self.logs_path.glob("*.jsonl"))
        except OSError:
            pass
        if self._fallback_log.exists():
            files.append(self._fallback_log)
        return files

    def read_log(self, limit: int = 500, action: str | None = None, pc: str | None = None,
                 search: str | None = None) -> list[dict]:
        entries, seen = [], set()
        for path in self._log_sources():
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(e, dict) or e.get("id") in seen:
                            continue
                        seen.add(e.get("id"))
                        entries.append(e)
            except OSError:
                continue
        actions = {"backups": {"backup"}, "restores": {"restore"}, "cleanup": {"delete", "prune"},
                   "imports": {"import"}, "verify": {"verify"}, "settings": {"settings", "edit", "startup"},
                   "app": {"app"}}
        if action == "problems":
            entries = [e for e in entries if e.get("result") not in ("ok", "skipped")]
        elif action in actions:
            entries = [e for e in entries if e.get("action") in actions[action]]
        elif action:
            entries = [e for e in entries if e.get("action") == action]
        if pc:
            entries = [e for e in entries if (e.get("pc") or {}).get("id") == pc]
        if search:
            s = search.lower()
            entries = [e for e in entries if s in json.dumps(e, ensure_ascii=False).lower()]
        def when(e):
            t = e.get("t")
            if isinstance(t, (int, float)):
                return float(t)
            dt = _parse_iso(e.get("ts_utc"))
            return dt.timestamp() if dt else 0.0

        entries.sort(key=when, reverse=True)
        return entries[:max(1, limit)]

    def log_pcs(self) -> list[dict]:
        pcs = {}
        for e in self.read_log(limit=100000):
            p = e.get("pc") or {}
            if p.get("id"):
                pcs.setdefault(p["id"], {"id": p["id"], "name": p.get("name"), "this_pc": p["id"] == self.pc["id"]})
        return sorted(pcs.values(), key=lambda p: (not p["this_pc"], p["name"] or ""))

    def export_log_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["time", "action", "result", "message", "backup_serial", "backup_id",
                    "pc_name", "windows_user", "pc_id", "details"])
        for e in self.read_log(limit=1000000):
            b, p = e.get("backup") or {}, e.get("pc") or {}
            w.writerow([e.get("ts"), e.get("action"), e.get("result"), e.get("message"),
                        b.get("serial") or "", b.get("id") or "", p.get("name"), p.get("user"), p.get("id"),
                        json.dumps(e.get("details") or {}, ensure_ascii=False)])
        return buf.getvalue()

    # ---- catalog
    def list_backups(self) -> list[dict]:
        d = self.backups_path
        if not d.is_dir():
            return []
        out = []
        for z in d.glob("*.zip"):
            try:
                out.append(self._load_summary(z))
            except Exception as ex:  # damaged or foreign zip in the folder
                try:
                    st = z.stat()
                    mt = datetime.fromtimestamp(st.st_mtime).astimezone()
                    size = st.st_size
                except OSError:
                    mt, size = _now(), 0
                out.append({"id": "x" + hashlib.sha1(z.name.encode()).hexdigest()[:9], "serial": 0,
                            "file": z.name, "broken": True, "error": str(ex), "kind": "unknown",
                            "created_at": _iso(mt), "created_at_utc": _utc_iso(mt), "zip_size": size,
                            "pc": {}, "note": "", "pinned": False})
        out.sort(key=lambda b: (b.get("created_at_utc") or "", b.get("serial") or 0), reverse=True)
        return out

    def _load_summary(self, zpath: Path) -> dict:
        st = zpath.stat()
        side = zpath.with_suffix(".json")
        try:
            side_mtime = side.stat().st_mtime_ns
        except OSError:
            side_mtime = None
        key = (st.st_size, st.st_mtime_ns, side_mtime)
        cached = self._summary_cache.get(str(zpath))
        if cached and cached[0] == key:
            return dict(cached[1])
        old = None
        if side_mtime is not None:
            try:
                old = json.loads(side.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old = None
        if old and old.get("zip_size") == st.st_size and old.get("id"):
            summ = old
        else:
            manifest = self.read_manifest(zpath)
            summ = summarize_manifest(manifest)
            summ["note"] = (old or {}).get("note", manifest.get("note", ""))
            summ["pinned"] = bool((old or {}).get("pinned", False))
            summ["zip_size"] = st.st_size
            summ["file"] = zpath.name
            atomic_write_json(side, summ)
            key = (st.st_size, st.st_mtime_ns, side.stat().st_mtime_ns)
        summ["file"] = zpath.name
        self._summary_cache[str(zpath)] = (key, summ)
        return dict(summ)

    @staticmethod
    def read_manifest(zpath: Path) -> dict:
        with zipfile.ZipFile(zpath) as zf:
            try:
                data = zf.read(MANIFEST_NAME)
            except KeyError:
                raise UserError("Not a WC3 Save Backup archive (no manifest inside). "
                                "Use 'Import' to add ordinary zip files.")
        m = json.loads(data)
        if not isinstance(m, dict) or "files" not in m:
            raise UserError("Backup manifest is damaged.")
        return m

    def get_manifest(self, zpath: Path) -> dict:
        st = zpath.stat()
        key = (st.st_size, st.st_mtime_ns)
        c = self._manifest_cache.get(str(zpath))
        if c and c[0] == key:
            return c[1]
        m = self.read_manifest(zpath)
        if len(self._manifest_cache) > 30:
            self._manifest_cache.clear()
        self._manifest_cache[str(zpath)] = (key, m)
        return m

    def find(self, ref: str) -> tuple[dict, Path]:
        """Find a backup by id, id prefix or serial number."""
        ref = str(ref).strip().lstrip("#")
        backups = self.list_backups()
        hits = [b for b in backups if b["id"] == ref]
        if not hits and ref.isdigit():
            hits = [b for b in backups if b.get("serial") == int(ref)]
        if not hits and len(ref) >= 3:
            hits = [b for b in backups if b["id"].startswith(ref)]
        if not hits:
            raise UserError(f"Backup {ref!r} was not found (it may have been deleted).", code="not_found", status=404)
        if len(hits) > 1:
            raise UserError(f"{ref!r} matches several backups - use the backup ID instead.")
        return hits[0], self.backups_path / hits[0]["file"]

    def find_by_fingerprint(self, fp: str | None) -> dict | None:
        if not fp:
            return None
        return next((b for b in self.list_backups() if b.get("fingerprint") == fp and not b.get("broken")), None)

    def backup_detail(self, ref: str) -> dict:
        summ, zpath = self.find(ref)
        files = [] if summ.get("broken") else self.get_manifest(zpath)["files"]
        return {"backup": summ, "files": files}

    def _next_serial(self) -> int:
        repo_file = self.backup_dir / "repository.json"
        try:
            data = json.loads(repo_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        existing = max((b.get("serial") or 0 for b in self.list_backups()), default=0)
        n = max(int(data.get("next_serial", 1) or 1), existing + 1)
        data.update(next_serial=n + 1, app=APP_NAME)
        data.setdefault("created_at", _iso(_now()))
        try:
            atomic_write_json(repo_file, data)
        except OSError:
            pass
        return n

    # ---- current state
    def current_entries(self) -> list[dict]:
        return scan_folder(self.wc3_dir, self.scope(), included_only=True)

    def fingerprint(self, root: Path, entries: list[dict]) -> str:
        return _fingerprint((e["path"], self.hashes.sha256(root / e["path"], e["size"], e["mtime_ns"]))
                            for e in entries)

    def _compare(self, manifest: dict, wc3: Path) -> dict:
        scope = Scope.from_dict(manifest.get("scope"))
        cur = {e["path"].lower(): e for e in scan_folder(wc3, scope, included_only=True)}
        bk = {f["path"].lower(): f for f in manifest.get("files", [])}
        same, changed, only_b, only_c = [], [], [], []
        for low, f in bk.items():
            e = cur.get(low)
            if not e:
                only_b.append({"path": f["path"], "size": f.get("size"), "mtime": f.get("mtime")})
                continue
            try:
                sha = self.hashes.sha256(wc3 / e["path"], e["size"], e["mtime_ns"])
            except OSError:
                sha = None
            if sha and sha == f.get("sha256"):
                same.append(f["path"])
            else:
                changed.append({"path": f["path"], "backup_size": f.get("size"), "current_size": e["size"],
                                "backup_mtime": f.get("mtime"), "current_mtime": e["mtime"]})
        for low, e in cur.items():
            if low not in bk:
                only_c.append({"path": e["path"], "size": e["size"], "mtime": e["mtime"]})
        return {"same": same, "changed": changed, "only_in_backup": only_b, "only_in_current": only_c}

    def diff(self, ref: str) -> dict:
        summ, zpath = self.find(ref)
        if summ.get("broken"):
            raise UserError("This backup archive is damaged.")
        result = self._compare(self.get_manifest(zpath), self.wc3_dir)
        result.update(backup=brief(summ), wc3_dir=str(self.wc3_dir))
        return result

    def status(self) -> dict:
        wc3 = self.wc3_dir
        exists = wc3.is_dir()
        entries, fp = [], None
        if exists:
            entries = self.current_entries()
            try:
                fp = self.fingerprint(wc3, entries) if entries else None
            except OSError:
                fp = None
        backups = self.list_backups()
        good = [b for b in backups if not b.get("broken")]
        latest = good[0] if good else None
        matching = next((b for b in good if fp and b.get("fingerprint") == fp), None)
        changes = None
        if latest and exists:
            try:
                c = self._compare(self.get_manifest(self.backups_path / latest["file"]), wc3)
                changes = {"changed": len(c["changed"]), "new": len(c["only_in_current"]),
                           "removed": len(c["only_in_backup"]),
                           "paths": ([x["path"] for x in c["changed"]] + [x["path"] for x in c["only_in_current"]]
                                     + [x["path"] for x in c["only_in_backup"]])[:12]}
            except Exception:
                changes = None
        bdir = self.backup_dir
        probe = bdir
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            free = None
        return {
            "app": {"name": APP_NAME, "version": APP_VERSION},
            "pc": self.pc,
            "busy": self.busy,
            "generation": self.generation,
            "wc3": {"dir": str(wc3), "exists": exists, "auto_detected": not self.config.get("wc3_dir"),
                    "accounts": account_summary(wc3) if exists else [], "file_count": len(entries),
                    "total_size": sum(e["size"] for e in entries)},
            "game": {**game_info(), "running": running_game_processes()},
            "sync": {"backed_up": matching is not None, "matching": brief(matching), "changes_vs_latest": changes},
            "latest_backup": latest,
            "storage": {"dir": str(bdir), "exists": bdir.is_dir(), "count": len(good),
                        "broken": len(backups) - len(good), "total_size": sum(b.get("zip_size") or 0 for b in good),
                        "free": free, "pcs": sorted({(b.get("pc") or {}).get("name") or "?" for b in good})},
        }

    # ---- backup
    def create_backup(self, kind: str = "manual", note: str = "", reason: str = "",
                      skip_if_unchanged: bool = False) -> dict:
        with self.lock:
            self.busy = "Creating backup"
            try:
                return self._create_backup(kind, note, reason, skip_if_unchanged)
            except Exception as ex:
                self.log("backup", "failed", f"Backup failed: {ex}", kind=kind, reason=reason)
                raise
            finally:
                self.busy = None

    def _create_backup(self, kind: str, note: str, reason: str, skip_if_unchanged: bool) -> dict:
        started = time.time()
        src = self.wc3_dir
        if not src.is_dir():
            raise UserError(f"Warcraft III folder not found: {src}. Start the game once, or set the folder in Settings.",
                            code="no_wc3_dir")
        self._check_dirs(src, self.backup_dir)
        scope = self.scope()
        entries = scan_folder(src, scope, included_only=True)
        if not entries:
            raise UserError("There are no files to back up in the Warcraft III folder.", code="empty")
        if skip_if_unchanged:
            try:
                dup = self.find_by_fingerprint(self.fingerprint(src, entries))
            except OSError:
                dup = None
            if dup:
                return {"skipped": True, "duplicate_of": brief(dup)}

        dest_dir = self.backups_path
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as ex:
            raise UserError(f"Can't open the backup folder {self.backup_dir}: {ex}", code="no_backup_dir")
        serial = self._next_serial()
        bid = uuid.uuid4().hex[:8]
        created = _now()
        name = f"WC3_{serial:04d}_{created:%Y-%m-%d_%H-%M-%S}_{_safe_part(self.pc['name'])}.zip"
        final = dest_dir / name
        tmp = dest_dir / (name + PARTIAL_SUFFIX)
        files_meta, warnings = [], []
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for e in entries:
                    try:
                        files_meta.append(_retry(lambda e=e: self._add_file(zf, src, e)))
                    except FileNotFoundError:
                        continue  # deleted while we were working
                    except OSError as ex:
                        warnings.append(f"Skipped {e['path']}: {ex.strerror or ex}")
                if not files_meta:
                    raise UserError("None of the files could be read - is the game holding them open?")
                manifest = {
                    "format": FORMAT_VERSION, "app": APP_NAME, "app_version": APP_VERSION,
                    "id": bid, "serial": serial, "kind": kind, "reason": reason, "note": note.strip()[:500],
                    "created_at": _iso(created), "created_at_utc": _utc_iso(created),
                    "pc": self.pc, "source_dir": str(src), "game": game_info(),
                    "accounts": accounts_in(f["path"] for f in files_meta),
                    "scope": scope.to_dict(),
                    "fingerprint": _fingerprint((f["path"], f["sha256"]) for f in files_meta),
                    "warnings": warnings, "files": files_meta,
                }
                zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=1, ensure_ascii=False))
            if self.config.get("verify_after_backup", True):
                with zipfile.ZipFile(tmp) as zf:
                    bad = zf.testzip()
                if bad:
                    raise UserError(f"The new backup failed its integrity check ({bad}). Nothing was saved.")
            os.replace(tmp, final)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

        summ = summarize_manifest(manifest)
        summ.update(note=manifest["note"], pinned=False, zip_size=final.stat().st_size, file=final.name)
        atomic_write_json(final.with_suffix(".json"), summ)
        self.generation += 1
        latest = summ.get("latest_save") or {}
        self.log("backup", "ok" if not warnings else "warning",
                 f"{KIND_LABELS.get(kind, kind)} backup #{serial:04d} created"
                 + (f" ({reason})" if reason else "") + (f" - {len(warnings)} file(s) skipped" if warnings else ""),
                 backup=summ, kind=kind, reason=reason, note=manifest["note"], files=summ["file_count"],
                 size=summ["total_size"], zip_size=summ["zip_size"], archive=final.name,
                 accounts=manifest["accounts"], latest_save=latest.get("name"),
                 game_version=manifest["game"].get("version"), duration_ms=int((time.time() - started) * 1000),
                 warnings=warnings[:20])
        pruned = self._prune()
        result = dict(summ)
        result["pruned"] = [brief(b) for b in pruned]
        return result

    def _add_file(self, zf: zipfile.ZipFile, src: Path, e: dict) -> dict:
        full = src / e["path"]
        st = full.stat()
        zi = zipfile.ZipInfo(e["path"], date_time=_zip_time(st.st_mtime))
        zi.compress_type = zipfile.ZIP_DEFLATED
        zi.external_attr = 0o644 << 16
        zi.file_size = st.st_size
        h = hashlib.sha256()
        with open(full, "rb") as f, zf.open(zi, "w", force_zip64=st.st_size > ZIP64_LIMIT) as out:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
                out.write(chunk)
        sha = h.hexdigest()
        self.hashes.put(full, st.st_size, st.st_mtime_ns, sha)
        return {"path": e["path"], "size": st.st_size, "mtime": st.st_mtime, "sha256": sha,
                "category": e["category"]}

    # ---- restore
    def restore(self, ref: str, mode: str = "merge", paths: list[str] | None = None,
                account_map: dict | None = None, force: bool = False, safety_backup: bool | None = None) -> dict:
        with self.lock:
            self.busy = "Restoring backup"
            try:
                return self._restore(ref, mode, paths, account_map, force, safety_backup)
            except UserError as ex:
                if ex.code not in ("game_running",):
                    self.log("restore", "failed", f"Restore failed: {ex}", ref=str(ref))
                raise
            except Exception as ex:
                self.log("restore", "failed", f"Restore failed: {ex}", ref=str(ref))
                raise
            finally:
                self.busy = None

    def _restore(self, ref, mode, paths, account_map, force, safety_backup) -> dict:
        started = time.time()
        if mode not in ("merge", "exact"):
            raise UserError("Unknown restore mode.")
        summ, zpath = self.find(ref)
        if summ.get("broken"):
            raise UserError("This backup archive is damaged and can't be restored.")
        manifest = self.get_manifest(zpath)
        running = running_game_processes()
        if running and not force:
            raise UserError("Warcraft III is running. Close the game first - otherwise it can overwrite "
                            "the restored files when it saves or exits.", code="game_running", status=409)
        target = self.wc3_dir
        self._check_dirs(target, self.backup_dir)
        amap = {str(k): str(v) for k, v in (account_map or {}).items()
                if str(k).isdigit() and str(v).isdigit() and str(k) != str(v)}
        selection = None if paths is None else [str(p) for p in paths if str(p).strip()]
        plan = [(f, remap_path(f["path"], amap)) for f in manifest["files"] if path_selected(f["path"], selection)]
        if not plan:
            raise UserError("Nothing selected to restore.")
        for _, dest_rel in plan:          # validate everything before touching the disk
            safe_join(target, dest_rel)

        safety = None
        do_safety = self.config.get("safety_backup_before_restore", True) if safety_backup is None else bool(safety_backup)
        if do_safety and target.is_dir() and self.current_entries():
            safety = self._create_backup("pre-restore", f"Automatic safety copy before restoring #{summ['serial']:04d}",
                                         f"Before restoring #{summ['serial']:04d}", skip_if_unchanged=True)

        target.mkdir(parents=True, exist_ok=True)
        restored, errors, deleted = [], [], []
        with zipfile.ZipFile(zpath) as zf:
            for f, dest_rel in plan:
                try:
                    self._extract_member(zf, f, safe_join(target, dest_rel))
                    restored.append(dest_rel)
                except (OSError, zipfile.BadZipFile, KeyError) as ex:
                    errors.append({"path": dest_rel, "error": str(ex)})

        if mode == "exact":
            bscope = Scope.from_dict(manifest.get("scope"))
            keep = {d.lower() for _, d in plan}
            sel_remapped = None if selection is None else [remap_path(p, amap) for p in selection]
            b_accounts = {amap.get(a, a) for a in manifest.get("accounts") or accounts_in(f["path"] for f in manifest["files"])}
            for e in scan_folder(target, bscope, included_only=True):
                low = e["path"].lower()
                if low in keep or not path_selected(e["path"], sel_remapped):
                    continue
                parts = e["path"].split("/")
                if len(parts) > 2 and parts[0].lower() == "battlenet" and parts[1] not in b_accounts:
                    continue  # never touch other Battle.net accounts' files
                try:
                    p = target / e["path"]
                    _retry(lambda p=p: os.remove(p))
                    deleted.append(e["path"])
                except OSError as ex:
                    errors.append({"path": e["path"], "error": f"could not remove: {ex}"})

        self.generation += 1
        result = {"backup": brief(summ), "mode": mode, "target": str(target), "restored": len(restored),
                  "deleted": deleted, "errors": errors, "forced_while_running": bool(running),
                  "safety_backup": (brief(safety) if safety and not safety.get("skipped") else None),
                  "safety_skipped_duplicate_of": (safety or {}).get("duplicate_of"),
                  "duration_ms": int((time.time() - started) * 1000)}
        src_pc = summ.get("pc") or {}
        self.log("restore", "ok" if not errors else "partial",
                 f"Restored backup #{summ['serial']:04d} ({len(restored)} file(s)"
                 + (f", {len(deleted)} removed" if deleted else "") + ")"
                 + (f" - {len(errors)} problem(s)" if errors else ""),
                 backup=summ, mode=mode, restored=len(restored), deleted=deleted[:50], errors=errors[:20],
                 selection=(len(selection) if selection is not None else "all"), account_map=amap,
                 backup_made_on=src_pc.get("name"), backup_pc_id=src_pc.get("id"),
                 backup_created_at=summ.get("created_at"), target=str(target),
                 safety_backup=(result["safety_backup"] or {}).get("serial"),
                 forced_while_running=bool(running), duration_ms=result["duration_ms"])
        return result

    @staticmethod
    def _extract_member(zf: zipfile.ZipFile, f: dict, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + TEMP_SUFFIX)
        h = hashlib.sha256()
        try:
            with zf.open(f["path"]) as src, open(tmp, "wb") as out:
                for chunk in iter(lambda: src.read(CHUNK), b""):
                    h.update(chunk)
                    out.write(chunk)
            if f.get("sha256") and h.hexdigest() != f["sha256"]:
                raise OSError("checksum mismatch - this file is damaged inside the backup")
            if f.get("mtime"):
                os.utime(tmp, (f["mtime"], f["mtime"]))

            def replace():
                try:
                    os.replace(tmp, dest)
                except PermissionError:
                    if dest.exists():
                        os.chmod(dest, stat.S_IWRITE)  # clear read-only flag, then retry
                    raise

            _retry(replace)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    # ---- verify / edit / delete / retention
    def verify(self, ref: str) -> dict:
        summ, zpath = self.find(ref)
        problems, checked = [], 0
        try:
            manifest = self.read_manifest(zpath)
            with zipfile.ZipFile(zpath) as zf:
                names = set(zf.namelist())
                for f in manifest["files"]:
                    if f["path"] not in names:
                        problems.append(f"Missing: {f['path']}")
                        continue
                    h = hashlib.sha256()
                    with zf.open(f["path"]) as s:
                        for chunk in iter(lambda: s.read(CHUNK), b""):
                            h.update(chunk)
                    checked += 1
                    if f.get("sha256") and h.hexdigest() != f["sha256"]:
                        problems.append(f"Checksum mismatch: {f['path']}")
        except (zipfile.BadZipFile, OSError, KeyError, ValueError, UserError) as ex:
            problems.append(str(ex))
        valid = not problems
        self.log("verify", "ok" if valid else "failed",
                 f"Backup #{summ.get('serial', 0):04d} " + ("verified - all files intact" if valid
                                                            else f"FAILED verification ({len(problems)} problem(s))"),
                 backup=summ, checked=checked, problems=problems[:20])
        return {"valid": valid, "checked": checked, "problems": problems[:100]}

    def update_backup(self, ref: str, note: str | None = None, pinned: bool | None = None) -> dict:
        with self.lock:
            summ, zpath = self.find(ref)
            if summ.get("broken"):
                raise UserError("This backup archive is damaged.")
            changes = {}
            if note is not None and note.strip()[:500] != summ.get("note", ""):
                summ["note"] = changes["note"] = note.strip()[:500]
            if pinned is not None and bool(pinned) != bool(summ.get("pinned")):
                summ["pinned"] = changes["pinned"] = bool(pinned)
            if changes:
                atomic_write_json(zpath.with_suffix(".json"), summ)
                self.generation += 1
                what = []
                if "note" in changes:
                    what.append("note updated")
                if "pinned" in changes:
                    what.append("pinned" if changes["pinned"] else "unpinned")
                self.log("edit", message=f"Backup #{summ['serial']:04d}: " + ", ".join(what), backup=summ, **changes)
            return self._load_summary(zpath)

    def _delete_files(self, zpath: Path) -> None:
        _retry(lambda: zpath.unlink(missing_ok=True))
        zpath.with_suffix(".json").unlink(missing_ok=True)
        self._summary_cache.pop(str(zpath), None)
        self._manifest_cache.pop(str(zpath), None)

    def delete_backup(self, ref: str) -> dict:
        with self.lock:
            summ, zpath = self.find(ref)
            if summ.get("pinned"):
                raise UserError("This backup is pinned. Unpin it first if you really want to delete it.",
                                code="pinned", status=409)
            self._delete_files(zpath)
            self.generation += 1
            label = f"#{summ['serial']:04d}" if summ.get("serial") else summ["file"]
            self.log("delete", message=f"Deleted backup {label}", backup=summ, archive=summ["file"],
                     kind=summ.get("kind"), created_at=summ.get("created_at"),
                     made_on=(summ.get("pc") or {}).get("name"))
            return brief(summ)

    def _prune(self) -> list[dict]:
        limits = {"auto": self.config.get("keep_auto", 0), "pre-restore": self.config.get("keep_pre_restore", 0),
                  "manual": self.config.get("keep_manual", 0)}
        mine = [b for b in self.list_backups() if not b.get("broken") and not b.get("pinned")
                and (b.get("pc") or {}).get("id") == self.pc["id"]]
        removed = []
        for kind, keep in limits.items():
            if not keep or keep <= 0:
                continue
            for b in [b for b in mine if b.get("kind") == kind][keep:]:
                try:
                    self._delete_files(self.backups_path / b["file"])
                    removed.append(b)
                    self.log("prune", message=f"Removed old {KIND_LABELS[kind].lower()} backup #{b['serial']:04d} "
                                              f"(keeping the newest {keep})", backup=b, kind=kind,
                             created_at=b.get("created_at"))
                except OSError as ex:
                    self.log("prune", "failed", f"Could not remove #{b['serial']:04d}: {ex}", backup=b)
        if removed:
            self.generation += 1
        return removed

    # ---- import
    def import_backup(self, src: Path, original_name: str = "") -> dict:
        with self.lock:
            self.busy = "Importing backup"
            try:
                return self._import(Path(src), original_name)
            except zipfile.BadZipFile as ex:
                self.log("import", "failed", f"Import of {original_name} failed: damaged zip ({ex})")
                raise UserError(f"The zip file is damaged: {ex}")
            except UserError as ex:
                self.log("import", "skipped" if ex.code == "duplicate" else "failed",
                         f"Import of {original_name}: {ex}", file=original_name)
                raise
            finally:
                self.busy = None

    def _import(self, src: Path, original_name: str) -> dict:
        if not zipfile.is_zipfile(src):
            raise UserError("That file is not a ZIP archive.")
        dest_dir = self.backups_path
        dest_dir.mkdir(parents=True, exist_ok=True)
        now = _now()
        with zipfile.ZipFile(src) as zin:
            infos = [i for i in zin.infolist() if not i.is_dir()]
            orig = None
            if any(i.filename == MANIFEST_NAME for i in infos):
                try:
                    orig = json.loads(zin.read(MANIFEST_NAME))
                except ValueError:
                    orig = None
            names = [i.filename for i in infos if i.filename != MANIFEST_NAME]
            prefix = "" if orig else detect_root_prefix([n.replace("\\", "/") for n in names])
            orig_files = {f["path"]: f for f in (orig or {}).get("files", [])}
            created = _parse_iso((orig or {}).get("created_at")) or now
            src_pc = (orig or {}).get("pc") or {"name": "Unknown PC", "user": "", "id": "", "os": ""}
            serial = self._next_serial()
            name = f"WC3_{serial:04d}_{created:%Y-%m-%d_%H-%M-%S}_{_safe_part(src_pc.get('name') or 'Imported')}.zip"
            final, tmp = dest_dir / name, dest_dir / (name + PARTIAL_SUFFIX)
            files_meta = []
            try:
                with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                    for info in infos:
                        fn = info.filename.replace("\\", "/")
                        if fn == MANIFEST_NAME or (prefix and not fn.startswith(prefix)):
                            continue
                        rel = check_rel_path(fn[len(prefix):])
                        of = orig_files.get(fn) or {}
                        mtime = of.get("mtime") or time.mktime(info.date_time + (0, 0, -1))
                        zi = zipfile.ZipInfo(rel, date_time=_zip_time(mtime))
                        zi.compress_type = zipfile.ZIP_DEFLATED
                        zi.external_attr = 0o644 << 16
                        zi.file_size = info.file_size
                        h = hashlib.sha256()
                        with zin.open(info) as s, zout.open(zi, "w", force_zip64=info.file_size > ZIP64_LIMIT) as d:
                            for chunk in iter(lambda: s.read(CHUNK), b""):
                                h.update(chunk)
                                d.write(chunk)
                        sha = h.hexdigest()
                        if of.get("sha256") and of["sha256"] != sha:
                            raise UserError(f"Checksum mismatch for {fn} - the archive is damaged.")
                        files_meta.append({"path": rel, "size": info.file_size, "mtime": mtime, "sha256": sha,
                                           "category": categorize(rel.lower())})
                    if not files_meta:
                        raise UserError("The archive contains no files.")
                    fp = _fingerprint((f["path"], f["sha256"]) for f in files_meta)
                    dup = self.find_by_fingerprint(fp)
                    if dup:
                        raise UserError(f"This backup is already in your list as #{dup['serial']:04d}.",
                                        code="duplicate", status=409)
                    warnings = list((orig or {}).get("warnings") or [])
                    if not any(categorize(f["path"].lower()) == "progress" for f in files_meta):
                        warnings.append("No campaign progress or saved games were found in this archive.")
                    manifest = {
                        "format": FORMAT_VERSION, "app": APP_NAME, "app_version": APP_VERSION,
                        "id": uuid.uuid4().hex[:8], "serial": serial, "kind": "imported",
                        "reason": f"Imported from {original_name or 'a zip file'}",
                        "note": ((orig or {}).get("note") or "")[:500],
                        "created_at": _iso(created), "created_at_utc": _utc_iso(created),
                        "pc": src_pc, "source_dir": (orig or {}).get("source_dir", ""),
                        "game": (orig or {}).get("game") or {},
                        "accounts": accounts_in(f["path"] for f in files_meta),
                        "scope": (orig or {}).get("scope") or Scope().to_dict(),
                        "fingerprint": fp, "warnings": warnings,
                        "imported_by": self.pc, "imported_at": _iso(now),
                        "origin": {"file": original_name, "id": (orig or {}).get("id"),
                                   "serial": (orig or {}).get("serial"), "kind": (orig or {}).get("kind"),
                                   "wrapper_folder": prefix or None},
                        "files": files_meta,
                    }
                    zout.writestr(MANIFEST_NAME, json.dumps(manifest, indent=1, ensure_ascii=False))
                os.replace(tmp, final)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        summ = summarize_manifest(manifest)
        summ.update(note=manifest["note"], pinned=False, zip_size=final.stat().st_size, file=final.name)
        atomic_write_json(final.with_suffix(".json"), summ)
        self.generation += 1
        self.log("import", message=f"Imported {original_name or 'zip'} as backup #{serial:04d} "
                                   f"(originally made on {src_pc.get('name')})",
                 backup=summ, file=original_name, files=len(files_meta), made_on=src_pc.get("name"),
                 original_id=(orig or {}).get("id"), original_created_at=manifest["created_at"])
        return summ

    # ---- settings
    def settings_info(self) -> dict:
        wc3 = self.wc3_dir
        current: dict = {}
        for e in scan_folder(wc3):
            c = current.setdefault(e["category"], {"count": 0, "size": 0})
            c["count"] += 1
            c["size"] += e["size"]
        return {
            "config": json.loads(json.dumps(self.config)),
            "categories": [{k: c[k] for k in ("key", "label", "hint", "default") if k in c} | {"locked": bool(c.get("locked"))}
                           for c in CATEGORIES],
            "current": current,
            "detected": {"wc3_dir": str(detect_wc3_dir()), "backup_dir": str(default_backup_dir(self.app_dir))},
            "app_dir": str(self.app_dir),
            "effective": {"wc3_dir": str(wc3), "backup_dir": str(self.backup_dir),
                          "wc3_exists": wc3.is_dir()},
            "config_path": str(self.config_path),
            "startup": startup_enabled(),
        }

    def update_settings(self, new: dict) -> dict:
        cfg = json.loads(json.dumps(self.config))
        changed: list[str] = []
        for key in ("wc3_dir", "backup_dir"):
            if key in new:
                v = str(new[key] or "").strip().strip('"')
                if key == "backup_dir":
                    v = self._portable_backup_setting(v)
                if v != cfg.get(key, ""):
                    cfg[key] = v
                    changed.append(key)
        if isinstance(new.get("categories"), dict):
            for k, v in new["categories"].items():
                if k in CATEGORY_KEYS and k != "progress" and bool(v) != cfg["categories"].get(k):
                    cfg["categories"][k] = bool(v)
                    changed.append(f"categories.{k}")
        if "extra_excludes" in new:
            v = new["extra_excludes"]
            v = v.splitlines() if isinstance(v, str) else (v or [])
            v = [str(x).strip() for x in v if str(x).strip()][:100]
            if v != cfg.get("extra_excludes"):
                cfg["extra_excludes"] = v
                changed.append("extra_excludes")
        for k in BOOL_FIELDS:
            if k in new and bool(new[k]) != cfg.get(k):
                cfg[k] = bool(new[k])
                changed.append(k)
        for k, (lo, hi) in INT_FIELDS.items():
            if k in new:
                try:
                    iv = int(new[k])
                except (TypeError, ValueError):
                    raise UserError(f"'{k}' must be a whole number.")
                iv = max(lo, min(hi, iv))
                if iv != cfg.get(k):
                    cfg[k] = iv
                    changed.append(k)
        wc3, bdir = self._wc3_from(cfg), self._bdir_from(cfg)
        if cfg.get("wc3_dir") and not wc3.is_dir():
            raise UserError(f"The Warcraft III folder {wc3} does not exist.")
        self._check_dirs(wc3, bdir)
        if "backup_dir" in changed or not bdir.exists():
            try:
                (bdir / "backups").mkdir(parents=True, exist_ok=True)
                probe = bdir / f".write-test{TEMP_SUFFIX}"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
            except OSError as ex:
                raise UserError(f"Can't write to the backup folder {bdir}: {ex}")
        if changed:
            old = self.config
            self.config = cfg
            atomic_write_json(self.config_path, cfg)
            self.generation += 1
            self.log("settings", message="Settings changed: " + ", ".join(changed),
                     changes={k: {"from": _cfg_get(old, k), "to": _cfg_get(cfg, k)} for k in changed})
        return self.settings_info()


def _cfg_get(cfg: dict, dotted: str):
    cur = cfg
    for part in dotted.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


# --------------------------------------------------------------------------- automatic backups

class AutoBackupWatcher(threading.Thread):
    """Polls the save folder and the game process; makes 'auto' backups when needed."""

    def __init__(self, engine: Engine, poll_seconds: int = 15):
        super().__init__(daemon=True, name="auto-backup")
        self.engine = engine
        self.poll = poll_seconds
        self._stop_evt = threading.Event()
        self._last_sig = None
        self._last_gen = None
        self._last_change = 0.0
        self._last_auto = 0.0
        self._was_running = False
        self._last_error = None
        self.state = {"running": True, "game_running": False, "pending": False, "last_check": None,
                      "last_change": None, "last_auto": None, "last_result": None, "last_error": None,
                      "next_reason": None, "next_eta": None}

    def stop(self) -> None:
        self._stop_evt.set()

    def snapshot(self) -> dict:
        cfg = self.engine.config
        s = dict(self.state)
        s.update(on_change=cfg.get("auto_on_change"), on_game_exit=cfg.get("auto_on_game_exit"),
                 interval_minutes=cfg.get("auto_interval_minutes"), poll_seconds=self.poll,
                 enabled=bool(cfg.get("auto_on_change") or cfg.get("auto_on_game_exit")
                              or cfg.get("auto_interval_minutes")))
        return s

    def run(self) -> None:
        self._stop_evt.wait(3)
        while not self._stop_evt.is_set():
            try:
                self.tick()
                self.state["last_error"] = None
                self._last_error = None
            except Exception as ex:
                msg = str(ex)
                self.state["last_error"] = msg
                if msg != self._last_error:
                    self._last_error = msg
                    self.engine.log("backup", "failed", f"Automatic backup problem: {msg}", kind="auto")
            self._stop_evt.wait(self.poll)

    def tick(self) -> None:
        eng, cfg, now = self.engine, self.engine.config, time.time()
        game = bool(running_game_processes())
        exited = self._was_running and not game
        self._was_running = game
        self.state.update(game_running=game, last_check=_iso(_now()))
        if eng.busy:
            return
        wc3 = eng.wc3_dir
        if not wc3.is_dir():
            self.state.update(pending=False, next_reason=None, next_eta=None)
            return
        entries = eng.current_entries()
        sig = quick_signature(entries)
        if sig != self._last_sig or eng.generation != self._last_gen:
            if sig != self._last_sig:
                self._last_change = now if self._last_sig is not None else 0.0
                if self._last_sig is not None:
                    self.state["last_change"] = _iso(_now())
            try:
                fp = eng.fingerprint(wc3, entries) if entries else None
            except OSError:
                return  # a file changed under us (game is saving) - look again next tick
            self._last_sig, self._last_gen = sig, eng.generation
            self.state["pending"] = bool(fp) and eng.find_by_fingerprint(fp) is None
        enabled = cfg.get("auto_on_change") or cfg.get("auto_on_game_exit") or cfg.get("auto_interval_minutes")
        if not self.state["pending"] or not enabled:
            self.state.update(next_reason=None, next_eta=None)
            return

        quiet_left = cfg.get("auto_quiet_seconds", 45) - (now - self._last_change)
        gap_left = cfg.get("auto_min_gap_minutes", 10) * 60 - (now - self._last_auto)
        interval = cfg.get("auto_interval_minutes", 0) * 60
        reason, eta = None, None
        if exited and cfg.get("auto_on_game_exit"):
            reason = "Warcraft III was closed"
        elif cfg.get("auto_on_change"):
            if quiet_left <= 0 and gap_left <= 0:
                reason = "Save files changed"
            else:
                eta = max(quiet_left, gap_left, 0)
        if reason is None and interval:
            left = interval - (now - self._last_auto)
            if left <= 0 and quiet_left <= 0:
                reason = "Scheduled interval"
            else:
                eta = min(eta, max(left, quiet_left, 0)) if eta is not None else max(left, quiet_left, 0)
        if reason is None:
            nxt = ("Save files changed" if cfg.get("auto_on_change")
                   else "Scheduled interval" if interval else "When Warcraft III closes")
            self.state.update(next_reason=nxt, next_eta=int(eta) if eta is not None else None)
            return
        self._last_auto = now
        res = eng.create_backup(kind="auto", reason=reason, skip_if_unchanged=True)
        self.state.update(pending=False, next_reason=None, next_eta=None, last_auto=_iso(_now()),
                          last_result=({"skipped": True, "duplicate_of": res.get("duplicate_of")} if res.get("skipped")
                                       else {"serial": res.get("serial"), "id": res.get("id"), "reason": reason}))
