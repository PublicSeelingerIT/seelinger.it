#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.1
# Beschreibung: Eigensicherung (verschluesseltes restic-Archiv der BackupsToNAS-Konfiguration) fuers Dashboard.
#   Eingabe: action Pflicht "Aktion": status, snapshots, content (GET, lesend) oder run (POST, "Jetzt sichern").
#            sid Pflicht bei content "Stand" (Kennung aus snapshots).
#   Ablauf in Kurzfassung: Pruefung (Lauf aktiv?), Durchfuehrung (scripts/archive.py self im Hintergrund), Ergebnis als JSON ohne Geheimnisse.
import fcntl, json, os, re, subprocess, sys, urllib.parse

print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
SCRIPT = os.path.join(os.environ.get("BACKUP_SCRIPTS", "/app/scripts"), "archive.py")
RUNLOCK = os.environ.get("ARCHIVE_RUNLOCK", "/tmp/archive.lock")


def running():
    try:
        with open(RUNLOCK, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True


post = os.environ.get("REQUEST_METHOD") == "POST"
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0) or 0)) if post else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw)
action = P.get("action", ["status"])[0]


def ask(*args):
    """archive.py lesend aufrufen; Fehlertexte dort sind fest formuliert und enthalten keine Geheimnisse."""
    try:
        r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=100)
    except subprocess.TimeoutExpired:
        return None, "Zeitüberschreitung beim Lesen des Archivs."
    if r.returncode == 0:
        return json.loads(r.stdout), None
    m = re.match(r"FEHLER: (.{1,200})", r.stderr)
    return None, m.group(1) if m else "Das Archiv ist gerade nicht lesbar."


if action == "run" and post:
    if running():
        print(json.dumps({"ok": False, "error": "Die Eigensicherung läuft bereits."}, ensure_ascii=False))
    else:
        subprocess.Popen([sys.executable, SCRIPT, "self"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        print(json.dumps({"ok": True}))
elif action == "snapshots":
    res, err = ask("snapshots", "self")
    print(json.dumps({"ok": False, "error": err} if err else {"ok": True, "snapshots": sorted(res, key=lambda s: s["time"], reverse=True)}, ensure_ascii=False))
elif action == "content":
    sid = P.get("sid", [""])[0]
    res, err = ask("content", sid) if re.fullmatch(r"[0-9a-f]{8,64}", sid) else (None, "Ungültiger Stand.")
    print(json.dumps({"ok": False, "error": err} if err else dict(res, ok=True), ensure_ascii=False))
else:
    try:
        st = json.load(open(os.path.join(DATA, "logs", "archive_status.json"), encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    print(json.dumps({"ok": True, "running": running(), "archives": st.get("archives", {})}, ensure_ascii=False))
