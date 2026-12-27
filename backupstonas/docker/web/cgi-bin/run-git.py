#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.0
# Beschreibung: Startet die Git-Sicherung (git-backup.sh) im Hintergrund, sofern nicht schon ein Lauf aktiv ist.
import json, os, subprocess

print("Content-Type: application/json\n")

LOCK = os.environ.get("GIT_LOCK", "/tmp/git-backup.lock")
SCRIPT = os.environ.get("GIT_BACKUP_SCRIPT", "/app/scripts/git-backup.sh")

try:
    try:
        pid = int(open(os.path.join(LOCK, "pid")).read().strip())
        os.kill(pid, 0)
        print(json.dumps({"ok": False, "error": "Git-Sicherung läuft bereits."}))
        raise SystemExit
    except (FileNotFoundError, ValueError, ProcessLookupError):
        pass
    subprocess.Popen(["/bin/sh", SCRIPT], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    print(json.dumps({"ok": True}))
except SystemExit:
    raise
except Exception as e:
    print(json.dumps({"ok": False, "error": str(e)}))
