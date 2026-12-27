#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-04
# Version 1.2
# Beschreibung: Startet die Cloud-Sicherung (backup.sh) im Hintergrund als Handstart (ohne Wochentagspruefung), optional nur fuer ein Konto (acct=N). Es laeuft immer nur eine Sicherung gleichzeitig.
import json, os, subprocess, sys, urllib.parse
print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
SCRIPT = os.environ.get("BACKUP_SCRIPT", "/app/scripts/backup.sh")


def backup_running():
    me = str(os.getpid())
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit() and pid != me:
                try:
                    args = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
                except Exception:
                    continue
                args = [a.decode(errors="replace") for a in args if a]
                if len(args) >= 2 and os.path.basename(args[0]) in ("sh", "bash", "dash") and args[1].endswith("scripts/backup.sh"):
                    return True
    except Exception:
        pass
    return False


def count():
    n = 1
    try:
        for line in open(os.path.join(DATA, "config", "backup.conf"), encoding="utf-8", errors="replace"):
            if line.startswith("ACCOUNT_COUNT="):
                n = int(line.split("=", 1)[1].strip().strip('"'))
    except Exception:
        pass
    return n


try:
    body = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0))) if os.environ.get("REQUEST_METHOD") == "POST" else ""
    acct = urllib.parse.parse_qs(body).get("acct", [""])[0]
    if acct and (not acct.isdigit() or not 1 <= int(acct) <= count()):
        print(json.dumps({"ok": False, "error": "Unbekanntes Konto."}))
    elif backup_running():
        print(json.dumps({"ok": False, "error": "Es läuft bereits eine Sicherung."}))
    else:
        os.makedirs(os.path.join(DATA, "logs"), exist_ok=True)
        subprocess.Popen(["/bin/sh", SCRIPT, "manual"] + ([acct] if acct else []),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        print(json.dumps({"ok": True}))
except Exception as e:
    print(json.dumps({"ok": False, "error": str(e)}))
