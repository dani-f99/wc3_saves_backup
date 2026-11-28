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
| **Clean-up** | Keep the newest N automatic / safety / manual backups (per PC). |
| **Several PCs** | Point the backup folder at a USB stick or a Google Drive / OneDrive / Dropbox folder. All PCs see each other's backups (labelled by PC) and each PC writes its own log file. |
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
        repository.json                                  serial-number counter
```

A backup folder setting that points inside the program folder is saved as a relative path, so it keeps
working after the folder is moved or the USB stick gets a different drive letter.

## Moving to another computer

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
- If the app doesn't start when you double-click the launcher, look in `wc3backup-app.log` next to
  `wc3backup.py`, or run `python wc3backup.py` in a terminal to see the error.
- To remove it completely: untick *Start with Windows* in Settings (or delete
  `WC3 Save Backup.lnk` from `shell:startup`), then delete this folder. Your backups stay in the backup folder.
