# WC3 Save Backup

Back up and restore your **Warcraft III: Reforged** saves and campaign progress (including add-on
campaigns such as Forsaken Kingdom, as long as the game keeps them in `Documents\Warcraft III`).
Reforged has no cloud saves, so this keeps versioned copies for you, with a web page to manage them.

Only uses the Python standard library: nothing to `pip install`. Needs Python 3.9 or newer.

## Start it

Double-click **`Start WC3 Backup.bat`**. The app starts in the background and opens
`http://127.0.0.1:8765` in your browser. Double-clicking again while it runs just reopens the page.
Stop it with **Quit app** at the bottom of the page.

Prefer a console window? Run `python wc3backup.py` (Ctrl+C stops it).

## What it does

| | |
|---|---|
| **Back up** | One click (with an optional note), or automatically. Each backup is a normal `.zip` with a manifest inside. |
| **Identify** | Every backup gets a serial number (`#0007`), a unique ID, and records the **PC name, Windows user, PC ID**, game version, Battle.net account folder, time, and a SHA-256 checksum for every file. |
| **Restore** | *Merge* (put files back, keep newer saves) or *Exact copy* (folder looks exactly like at backup time). Restore everything or pick single files/folders. A **safety copy** of your current files is made first, so every restore can be undone. Blocked while Warcraft III is running (unless you override). |
| **Log** | Every backup, restore, delete, clean-up, import, verify and settings change is logged with time, PC and details. Filter, search, export to CSV. |
| **Automatic backups** | After save files change (waits until they stop changing), when Warcraft III closes, and/or every N minutes. Skips a backup if the saves already match an existing backup. |
| **Compare** | See which files differ between a backup and your current saves before you restore. |
| **Verify** | Re-checks every file in a backup against its checksum. |
| **Pin** | Pinned backups are never removed by clean-up and can't be deleted by accident. |
| **Start / close the game** | **▶ Start Warcraft III** on the Dashboard (through Battle.net, or directly; optional quick backup first). **Close game** asks the game to close normally; if it doesn't within the wait time (default 20 s), you're asked whether to force it closed. |
| **Play time** | A live timer while you play. Every session is logged with start, end, length, PC and the saved games written. The **Play time** tab shows totals, per-PC numbers, the last 14 days and recent sessions, added up across all your PCs. |
| **Roll-over** | Keep at most N backups in total (default 50). When a new backup goes over the limit, the oldest unpinned backups are removed first, of any type and from any PC. |
| **Clean-up** | Also keep only the newest N automatic / safety / manual backups made on this PC. |
| **Export / import all** | **Export all…** saves every backup, the activity log and play time as one `.zip`. **Import…** on another PC merges it in: duplicates are skipped, nothing is deleted. |
| **Several PCs** | Carry the program folder around, export/import, or point the backup folder at a USB stick or a Google Drive / OneDrive / Dropbox folder. Backups, log entries and play time are always labelled by PC. |
| **Import / download** | Download any backup as a zip; import zips from another PC or a hand-made zip of the `Warcraft III` folder. |
| **Different account** | Restoring a backup from another Battle.net account folder offers to move its saves into this PC's account folder. |
| **Start with Windows** | Optional; runs silently in the background so automatic backups always happen. |

## What gets backed up

The tool backs up your `Documents\Warcraft III` folder (found automatically, also when Documents is moved to OneDrive).
By default it includes campaign progress and saved games (`BattleNet\<account>\Campaigns`, always on),
replays, custom-map save data, settings and hotkeys, your own maps, and anything else it doesn't recognise.
It skips downloaded ladder maps (the game downloads them again), logs, crash reports and the browser cache.
You can change this in **Settings → What to back up**.

## Where things are stored

Everything lives in the program folder, so the folder is portable:

```
WC3 Save Backup\                         (this folder)
    Start WC3 Backup.bat, wc3backup.py, engine.py, server.py, web\    the program
    config.json                                      your settings (created when you save settings)
    Backups\                                         (location changeable in Settings)
        backups\WC3_0007_2026-11-27_22-15-03_MYPC.zip    the backup
        backups\WC3_0007_2026-11-27_22-15-03_MYPC.json   summary, note, pinned flag
        logs\MYPC_<pc-id>.jsonl                          activity log (one file per PC)
        playtime\MYPC_<pc-id>.jsonl                      play sessions (one file per PC)
        playtime\MYPC_<pc-id>.current.json               the session running right now
        repository.json                                  serial-number counter
```

A backup folder setting that points inside the program folder is saved as a relative path, so it keeps
working after the folder is moved or the USB stick gets a different drive letter.

## Moving to another computer

**If the other PC already has its own copy of this program** (with its own backups): click
**Backups → Export all…**, save the file to a USB stick, and on the other PC click **Backups → Import…**
and choose that file. Everything is merged: backups that already exist are skipped, serial numbers
that are already taken get new ones, and the activity log and play time are combined.

**Otherwise, take the whole program along:**

1. Quit the app (**Quit app** at the bottom of the page).
2. Copy the whole `WC3 Save Backup` folder to a USB stick or the other PC.
3. On the other PC, install Python 3 if needed (python.org, tick "Add python.exe to PATH"),
   then double-click `Start WC3 Backup.bat`.
4. Pick a backup under **Backups** and click **Restore**. Close Warcraft III first.

The Warcraft III folder is found automatically on each PC. Every backup and log entry shows which PC
made it. If the other PC uses a different Battle.net account folder, the restore dialog offers to move
the saves into it. If *Start with Windows* was on, tick it again on the new PC.

Keeping backups only in the program folder means they sit on the same disk as your saves. Copying the
folder to a USB stick now and then also protects against a broken disk.

A backup zip contains the files with their original paths, relative to the `Warcraft III` folder, plus
`_wc3backup_manifest.json`, so you can restore by hand with any unzip tool if you ever need to.

## Command line

```
python wc3backup.py                      start the web interface
python wc3backup.py --no-browser         start without opening the browser
python wc3backup.py backup --note "Before the finale"
python wc3backup.py backup --if-changed  skip if nothing changed (handy for Task Scheduler)
python wc3backup.py list
python wc3backup.py restore 7            restore backup #7 (asks first; --mode exact, --yes, --force)
python wc3backup.py verify 7
python wc3backup.py log
python wc3backup.py status
```

## Notes

- The web page is only reachable from this PC (`127.0.0.1`), and every request needs a session key
  embedded in the page, so other websites can't control the app.
- The PC ID is a hash of Windows' machine ID. It identifies the PC without exposing the ID itself.
- Play time is measured while the app is running (the Warcraft III process from start to exit, checked
  every 15 seconds). If the app or PC stops mid-game, the session is counted until the game was last seen;
  if the app restarts while the same game is still running, the session simply continues.
- **Force close** ends the game immediately: anything not saved in-game is lost. It's only offered after
  the normal close didn't work, and always asks first.
- If the app doesn't start when you double-click the launcher, look in `wc3backup-app.log` next to
  `wc3backup.py`, or run `python wc3backup.py` in a terminal to see the error.
- To remove it completely: untick *Start with Windows* in Settings (or delete
  `WC3 Save Backup.lnk` from `shell:startup`), then delete this folder. Your backups stay in the backup folder.
