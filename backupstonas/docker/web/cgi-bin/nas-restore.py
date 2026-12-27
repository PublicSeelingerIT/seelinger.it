#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.0
# Beschreibung: Rueckholung von NAS-Ordnern aus der Cloud fuers Dashboard (Wiederherstellen > Ordner der NAS). Gleiche Antworten wie restore-onedrive.py.
#   Eingabe: action Pflicht (accounts, dates, tree, preview, run, status), acct "Freigabe" (Name des Archivs), date "Datum" (Kennung des Stands),
#            path "Auswahl" (bei tree ein Ordner, sonst mehrfach).
#   Ablauf in Kurzfassung: Pruefung (nur bekannte Archive, sichere Pfade), Durchfuehrung (scripts/nas_restore.py, Rueckholung im Hintergrund), Ergebnis als JSON.
import json, os, re, subprocess, sys, tempfile, time, urllib.parse

print("Content-Type: application/json\n")

SCRIPTS = os.environ.get("BACKUP_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
sys.path.insert(0, SCRIPTS)
import archive as ar  # noqa: E402
import cloud_copy as cc  # noqa: E402
import nas_restore as nr  # noqa: E402
import nas_scan as ns  # noqa: E402


def reply(obj):
    print(json.dumps(obj, ensure_ascii=False))
    raise SystemExit


raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0) or 0)) if os.environ.get("REQUEST_METHOD") == "POST" else ""
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
g = lambda k: P.get(k, [""])[0]
action, sel = g("action"), P.get("path", [])
try:
    repos = nr.repos()
    if action == "accounts":
        names = {r: (a["onedrive_email"] or a["name"]) for r, a in cc.stores().items()}
        reply({"ok": True, "accounts": [{"idx": r["name"], "label": "%s (in %s)" % (r["share"], names.get(r["remote"], r["remote"])), "crypt": False} for r in repos]})
    if action == "status":
        st = ns.read_json(nr.STATE)
        msg = st.get("message", "") if st.get("state") != "running" else "%s %%" % st.get("percent", 0)
        busy = nr.running()
        if st.get("state") == "running" and not busy:
            # Prozess kann gerade erst starten oder eben fertig geworden sein: neu lesen, kurz nach dem Start gilt es noch als laufend
            st = ns.read_json(nr.STATE)
            msg = st.get("message", "") if st.get("state") != "running" else msg
            busy = st.get("state") == "running" and time.time() - os.path.getmtime(nr.STATE) < 15
        if st.get("state") == "running" and not busy:
            st, msg = dict(st, state="error"), "Die Rückholung wurde unterbrochen. Bitte neu starten."
        items = [{"path": p, "status": "ok" if st.get("state") == "ok" else "error"} for p in st.get("paths") or []] if st.get("state") in ("ok", "error") else []
        reply({"ok": True, "running": busy, "state": dict(st, message=msg), "items": items, "log_tail": ["Zurückgeholt: " + msg] if busy else []})
    repo = next((r for r in repos if r["name"] == g("acct")), None)
    if repo is None:
        reply({"ok": False, "error": "Unbekannte Freigabe."})
    if action == "dates":
        reply({"ok": True, "dates": [{"key": s["id"], "label": re.sub(r"^(\d+)-(\d+)-(\d+) (\d\d:\d\d).*", r"\3.\2.\1 \4 Uhr", s["time"])} for s in nr.dates(repo)]})
    if not nr.SID_RE.match(g("date")):
        reply({"ok": False, "error": "Bitte ein Datum wählen."})
    if action == "tree":
        if sel and not nr.safe(sel[0]):
            reply({"ok": False, "error": "Ungültiger Pfad."})
        entries, cut = nr.tree(repo, g("date"), sel[0] if sel else "")
        reply({"ok": True, "entries": entries, "truncated": cut})
    if action in ("preview", "run"):
        if not sel or len(sel) > 200 or not all(nr.safe(p) for p in sel):
            reply({"ok": False, "error": "Bitte Ordner oder Dateien anhaken (höchstens 200)."})
    if action == "preview":
        files, size = nr.preview(repo, g("date"), sel)
        reply({"ok": True, "items": [{"path": ", ".join(sel), "files": files, "bytes": size, "sample": []}], "total_files": files, "total_bytes": size, "mode": "nas"})
    if action == "run":
        if nr.running():
            reply({"ok": False, "error": "Es läuft schon eine Rückholung."})
        ns.write_json(nr.STATE, {"state": "running", "paths": sel, "percent": 0, "started": cc.now()})
        fd, job = tempfile.mkstemp(prefix="nas-restore-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"name": repo["name"], "sid": g("date"), "paths": sel}, f)
        subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "nas_restore.py"), "run", job], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        reply({"ok": True})
    reply({"ok": False, "error": "Unbekannte Aktion."})
except SystemExit:
    raise
except (cc.CopyError, ar.ArchiveError, ValueError) as e:
    reply({"ok": False, "error": str(e) or "Unbekannter Fehler."})
except Exception as e:
    reply({"ok": False, "error": "Interner Fehler: " + e.__class__.__name__})
