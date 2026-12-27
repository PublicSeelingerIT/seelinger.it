#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.0
# Beschreibung: Steuerung der Kopie ausser Haus und Blick auf fremde Sicherungen fuers Dashboard.
#   Eingabe:
#     action   Pflicht  status, watch (GET, lesend) oder start, pause, resume, settings, dest, ignore (POST)
#     time, night_from, night_to  Optional bei settings "Uhrzeit", "Nacht von", "bis" (HH:MM); day_mbit, night_mbit Optional "Grenze" in Mbit/s (0 = ohne)
#     title, rel, days  Pflicht bei folder_add "Bezeichnung", "Ordner auf der NAS", "Warnen nach Tagen";  id  Pflicht bei folder_drop
#     share, account  Pflicht bei dest "Freigabe" und "Ziel";  id, on  Pflicht bei ignore "nicht mehr ueberwachen" (1/0)
#   Ablauf in Kurzfassung: Pruefung der Werte, Durchfuehrung (Einstellung speichern bzw. scripts/cloud_copy.py im Hintergrund), Ergebnis als JSON.
import json, os, subprocess, sys, urllib.parse

print("Content-Type: application/json\n")

SCRIPTS = os.environ.get("BACKUP_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
sys.path.insert(0, SCRIPTS)
import cloud_accounts as ca  # noqa: E402
import cloud_copy as cc  # noqa: E402
import storage  # noqa: E402
import nas_scan as ns  # noqa: E402


def reply(obj):
    print(json.dumps(obj, ensure_ascii=False))
    raise SystemExit


def background(*args):
    subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "cloud_copy.py"), *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


post = os.environ.get("REQUEST_METHOD") == "POST"
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0) or 0)) if post else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
g = lambda k: P.get(k, [""])[0]
action = g("action") or "status"
if (action not in ("status", "watch")) != post:
    reply({"ok": False, "error": "Falsche Methode."})
try:
    if action == "status":
        s, cfg, sel = cc.state(), cc.settings(), ns.load_selection()
        todo, have = cc.plan(sel), cc.stores()
        name = lambda r: (have[r]["onedrive_email"] or have[r]["name"]) if r in have else ""
        shares = []
        for x in sorted(todo, key=str.lower):
            e, r = s["shares"].get(x, {}), cc.dest_of(x, sel, cfg)
            shares.append(dict({k: e.get(k) for k in ("status", "message", "last_ok", "last_run", "verified", "bytes", "files", "snapshots", "added", "unreadable", "sampled", "locked")},
                               share=x, dest=r, dest_name=name(r)))
        gaps = [x for x in ns.shares() if (ns.hint(x) or {}).get("kind") in ("good", "used") and x not in todo] if ns.reader_ids() else []
        run = cc.running()
        reply({"ok": True, "running": run, "current": s.get("current") if run else None, "paused": cfg["paused"], "shares": shares, "gaps": gaps, "error": s.get("error", ""),
               "settings": {k: cfg[k] for k in ("time", "night_from", "night_to", "day_mbit", "night_mbit")}, "stores": [{"remote": r, "name": name(r), "type": have[r]["type"], "login": storage.public(have[r]) if have[r]["type"] in ca.STORAGE else None} for r in have],
               "space": {r: v for r, v in s["space"].items() if r in have}, "emergency": {name(r): t for r, t in (s.get("emergency") or {}).items() if r in have},
               "path": next((have[r]["base"] for r in s.get("emergency") or {} if r in have), ""), "tries": s.get("tries", 0), "probes": {r: {k: v.get(k) for k in ("ok", "clean", "ts", "msg")} for r, v in s["probe"].items() if r in have}})
    if action == "watch":
        reply(dict(cc.watch() if ns.reader_ids() else {"items": [], "locked": [], "ts": "", "new_shares": [], "locked_shares": []}, ok=True))
    if action in ("start", "resume"):
        if ns.reader_ids() is None:
            reply({"ok": False, "error": "Der Dienstbenutzer zum Lesen der NAS fehlt."})
        if not cc.plan():
            reply({"ok": False, "error": "Bitte zuerst Ordner wählen und speichern."})
        if cc.running():
            reply({"ok": False, "error": "Es wird schon kopiert."})
        cc.save_settings(paused=False)
        background("run")
        reply({"ok": True})
    if action == "pause":
        cc.save_settings(paused=True)
        background("stop")
        reply({"ok": True})
    if action == "settings":
        old = cc.settings()["time"]
        num = lambda k: int(g(k)) if g(k).isdigit() else -1
        cc.save_settings(time=g("time"), night_from=g("night_from"), night_to=g("night_to"), day_mbit=num("day_mbit"), night_mbit=num("night_mbit"))
        if g("time") != old and cc.state().get("slot"):
            cc.update(lambda s: s.update(slot=cc.last_slot(cc.settings())))  # neue Uhrzeit gilt ab dem naechsten Mal, kein Start mitten am Tag
        if cc.running():
            background("stop", "restart")  # neue Bandbreite gilt sofort, der Lauf setzt danach fort
        reply({"ok": True})
    if action == "dest":
        if g("account") not in cc.stores() or g("share") not in cc.plan():
            reply({"ok": False, "error": "Freigabe oder Ziel ist unbekannt."})
        cc.save_settings(dest=dict(cc.settings()["dest"], **{g("share"): g("account")}))
        reply({"ok": True})
    if action == "folder_add":
        cc.add_folder(g("title"), g("rel"), g("days"))
        background("arrivals")
        reply({"ok": True})
    if action == "folder_drop":
        cc.drop_folder(g("id"))
        reply({"ok": True})
    if action == "ignore":
        if g("id") not in [i["id"] for i in cc.watch()["items"]]:
            reply({"ok": False, "error": "Unbekannter Eintrag."})
        ign = set(cc.settings()["watch_ignore"])
        (ign.add if g("on") == "1" else ign.discard)(g("id"))
        cc.save_settings(watch_ignore=sorted(ign))
        reply({"ok": True})
    reply({"ok": False, "error": "Unbekannte Aktion."})
except SystemExit:
    raise
except ValueError as e:
    reply({"ok": False, "error": str(e)})
except Exception as e:
    reply({"ok": False, "error": "Interner Fehler: " + e.__class__.__name__})
