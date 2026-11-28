#!/usr/bin/env python3
"""
WC3 Save Backup - back up and restore Warcraft III: Reforged saves.

    python wc3backup.py                  start the web interface (opens your browser)
    python wc3backup.py --no-browser     start it without opening a browser tab
    python wc3backup.py backup --note "Before chapter 5"
    python wc3backup.py list
    python wc3backup.py restore 7        restore backup #7 (asks for confirmation)
    python wc3backup.py verify 7
    python wc3backup.py log
    python wc3backup.py status

Only the Python standard library is used - nothing to install.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# pythonw.exe has no console: send output to a file so nothing crashes on print().
if sys.stdout is None or sys.stderr is None:
    _out = open(HERE / "wc3backup-app.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _out
    sys.stderr = sys.stderr or _out

import engine as eng  # noqa: E402


def _size(n: float | None) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _when(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M:%S") if iso else "-"
    except ValueError:
        return iso or "-"


def cmd_backup(engine: eng.Engine, args) -> int:
    res = engine.create_backup(kind="manual", note=args.note or "", reason="Command line",
                               skip_if_unchanged=args.if_changed)
    if res.get("skipped"):
        d = res["duplicate_of"]
        print(f"Nothing changed - your saves already match backup #{d['serial']:04d} ({_when(d['created_at'])}).")
        return 0
    latest = (res.get("latest_save") or {}).get("name") or "-"
    print(f"Backup #{res['serial']:04d} created: {res['file_count']} files, {_size(res['total_size'])} "
          f"-> {_size(res['zip_size'])} zip. Latest save: {latest}")
    print(f"  {engine.backups_path / res['file']}")
    for b in res.get("pruned") or []:
        print(f"  (removed old backup #{b['serial']:04d} per retention settings)")
    return 0


def cmd_list(engine: eng.Engine, args) -> int:
    backups = engine.list_backups()
    if not backups:
        print(f"No backups yet in {engine.backups_path}")
        return 0
    print(f"{'#':>5}  {'Created':19}  {'Type':11}  {'PC':15}  {'Files':>5}  {'Size':>9}  Note / latest save")
    for b in backups:
        if b.get("broken"):
            print(f"{'?':>5}  {_when(b.get('created_at')):19}  {'DAMAGED':11}  {'':15}  {'':>5}  "
                  f"{_size(b.get('zip_size')):>9}  {b['file']}: {b.get('error')}")
            continue
        label = b.get("note") or (b.get("latest_save") or {}).get("name") or ""
        pin = "*" if b.get("pinned") else " "
        print(f"{b['serial']:>4}{pin}  {_when(b['created_at']):19}  {eng.KIND_LABELS.get(b['kind'], b['kind']):11}  "
              f"{((b.get('pc') or {}).get('name') or '?')[:15]:15}  {b['file_count']:>5}  {_size(b['zip_size']):>9}  {label}")
    print("(* = pinned)")
    return 0


def cmd_restore(engine: eng.Engine, args) -> int:
    summ, _ = engine.find(args.backup)
    print(f"Restore backup #{summ['serial']:04d} from {_when(summ['created_at'])} "
          f"(made on {(summ.get('pc') or {}).get('name')}) into {engine.wc3_dir}")
    print(f"Mode: {args.mode} - " + ("overwrite matching files, keep everything else" if args.mode == "merge"
                                     else "make the folder match the backup exactly (extra files are removed)"))
    if not args.yes and input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1
    res = engine.restore(summ["id"], mode=args.mode, force=args.force,
                         safety_backup=False if args.no_safety_backup else None)
    if res.get("safety_backup"):
        print(f"Safety copy of your previous files: backup #{res['safety_backup']['serial']:04d}")
    print(f"Restored {res['restored']} file(s)" + (f", removed {len(res['deleted'])}" if res["deleted"] else "") + ".")
    for e in res["errors"]:
        print(f"  problem: {e['path']}: {e['error']}")
    return 0 if not res["errors"] else 2


def cmd_verify(engine: eng.Engine, args) -> int:
    summ, _ = engine.find(args.backup)
    res = engine.verify(summ["id"])
    if res["valid"]:
        print(f"Backup #{summ['serial']:04d} is intact ({res['checked']} files checked).")
        return 0
    print(f"Backup #{summ['serial']:04d} has problems:")
    for p in res["problems"]:
        print("  " + p)
    return 2


def cmd_log(engine: eng.Engine, args) -> int:
    for e in reversed(engine.read_log(limit=args.limit)):
        pc = (e.get("pc") or {}).get("name") or "?"
        print(f"{_when(e.get('ts'))}  {pc:15}  {e.get('action', ''):8}  {e.get('result', ''):8}  {e.get('message', '')}")
    return 0


def cmd_status(engine: eng.Engine, args) -> int:
    s = engine.status()
    print(f"PC:              {s['pc']['name']} (user {s['pc']['user']}, PC ID {s['pc']['id']})")
    print(f"Warcraft III:    {s['wc3']['dir']}" + ("" if s["wc3"]["exists"] else "  (NOT FOUND)"))
    print(f"Game version:    {s['game'].get('version') or 'unknown'}"
          + ("  - RUNNING" if s["game"]["running"] else ""))
    for a in s["wc3"]["accounts"]:
        ls = a.get("latest_save") or {}
        print(f"Account {a['id']}: {a['save_count']} saved games; latest: {ls.get('name', '-')}")
    print(f"Backup folder:   {s['storage']['dir']} ({s['storage']['count']} backups, {_size(s['storage']['total_size'])})")
    sync = s["sync"]
    if sync["backed_up"]:
        print(f"Up to date:      yes - matches backup #{sync['matching']['serial']:04d}")
    else:
        print("Up to date:      NO - you have changes that are not backed up")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="wc3backup", description="Back up and restore Warcraft III saves.")
    ap.add_argument("--config", default=str(HERE / "config.json"), help="settings file (default: config.json here)")
    ap.add_argument("--port", type=int, help="web interface port (default from settings, 8765)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="start the web interface (default)")
    p = sub.add_parser("backup", help="create a backup now")
    p.add_argument("--note", default="")
    p.add_argument("--if-changed", action="store_true", help="skip if nothing changed since an existing backup")
    sub.add_parser("list", help="list backups")
    p = sub.add_parser("restore", help="restore a backup")
    p.add_argument("backup", help="serial number (e.g. 7) or backup ID")
    p.add_argument("--mode", choices=["merge", "exact"], default="merge")
    p.add_argument("--force", action="store_true", help="restore even if the game is running")
    p.add_argument("--no-safety-backup", action="store_true", help="don't back up current files first")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p = sub.add_parser("verify", help="check a backup's integrity")
    p.add_argument("backup")
    p = sub.add_parser("log", help="show the activity log")
    p.add_argument("--limit", type=int, default=40)
    sub.add_parser("status", help="show current state")
    args = ap.parse_args(argv)

    engine = eng.Engine(Path(args.config))
    try:
        if args.cmd in (None, "serve"):
            import server
            default_cfg = Path(args.config).resolve() == (HERE / "config.json").resolve()
            startup_args = "" if default_cfg else f'--config "{Path(args.config).resolve()}"'
            open_browser = engine.config.get("open_browser", True) and not args.no_browser
            return server.run_server(engine, args.port or int(engine.config.get("port", 8765)), open_browser,
                                     Path(__file__).resolve(), startup_args)
        handler = {"backup": cmd_backup, "list": cmd_list, "restore": cmd_restore, "verify": cmd_verify,
                   "log": cmd_log, "status": cmd_status}[args.cmd]
        return handler(engine, args)
    except eng.UserError as ex:
        print(f"Error: {ex}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
