#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.0
# Beschreibung: Ordner der NAS fuers Dashboard ("Ordner der NAS"): Freigaben durchblaettern, Groessen, Auswahl fuer die Kopie ausser Haus.
#   Eingabe:
#     action   Pflicht  summary, list, store (GET, lesend) oder save, scan (POST)
#     path     Optional bei list "Ordner" (leer = alle Freigaben)
#     include  Optional bei save "gewaehlte Ordner" (mehrfach), exclude Optional "abgewaehlte Unterordner" (mehrfach)
#     account  Optional bei save "Ziel" (technischer Name eines Kontos mit der Verwendung Backup-Speicher)
#   Ablauf in Kurzfassung: Pruefung (Pfade nur unterhalb der Freigaben), Durchfuehrung (lesen bzw. Auswahl speichern, Messung im Hintergrund), Ergebnis als JSON.
#   Die Freigaben sind nur lesend eingebunden und werden nur unter der Kennung des Dienstbenutzers gelesen (nas_scan.reader), nie als Administrator.
import json, os, subprocess, sys, urllib.parse

print("Content-Type: application/json\n")

SCRIPTS = os.environ.get("BACKUP_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
sys.path.insert(0, SCRIPTS)
import cloud_accounts as ca  # noqa: E402
import nas_scan as ns  # noqa: E402


def reply(obj):
    print(json.dumps(obj, ensure_ascii=False))
    raise SystemExit


def stores():
    return [a for a in ca.accounts_from(ca.read_conf()) if a["role"] in ("store", "both") and ca.REMOTE_RE.match(a["remote"])]


def start(mode):
    """Messung mit niedrigster Prioritaet im Hintergrund; laeuft schon eine, passiert nichts."""
    subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "nas_scan.py"), mode], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


post = os.environ.get("REQUEST_METHOD") == "POST"
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0) or 0)) if post else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
action = P.get("action", ["summary"])[0]
if (action in ("save", "scan")) != post:
    reply({"ok": False, "error": "Falsche Methode."})

try:
    tree = ns.read_json(ns.TREE)
    nodes = tree.get("nodes", {})
    user = os.environ.get("NAS_USER", "")
    if ns.reader_ids() is None:
        reply({"ok": True, "available": False, "reason": "user", "user": user} if action == "summary" else {"ok": False, "error": "Der Dienstbenutzer zum Lesen der NAS fehlt."})
    if action == "summary":
        sel = ns.load_selection()
        acc = next((a for a in stores() if a["remote"] == sel["account"]), None)
        found = ns.existing(want := [s for s in ns.shares()] + ["%s/%s" % (s, x) for s in ns.shares() if s.lower() == "backup" for x in ("IMAP", "repo-backups", "BackupsToNAS-Archiv")])
        reply({"ok": True, "available": bool(ns.shares()), "user": user, "selection": sel, "sum": ns.summary(sel, tree), "running": ns.running(), "current": tree.get("current", ""),
               "measured": bool(tree.get("shares")), "updated": tree.get("updated", ""), "sizes": {r: nodes[r]["bytes"] for r in sel["include"] + sel["exclude"] if r in nodes},
               "account_name": (acc["onedrive_email"] or acc["name"]) if acc else "",
               "suggest": [{"rel": r, "bytes": nodes.get(r, {}).get("bytes"), "text": ns.hint(r)["text"]} for r in
                           want if (ns.hint(r) or {}).get("kind") == "good" and r in found]})

    if action == "list":
        rel = P.get("path", [""])[0]
        res = ns.list_dir(rel)
        for d in res["dirs"]:
            n = nodes.get(d["rel"]) if d["ok"] else None
            if n:
                d.update(bytes=n["bytes"], files=n["files"], mtime=n["mtime"], errors=n["errors"])
            h = ns.hint(d["rel"]) if d["ok"] else None
            if h:
                d["hint"] = h
        reply(dict(res, ok=True, path=rel, running=ns.running(), locked=ns.locked_in(tree, rel) if rel else None))

    if action == "store":
        out = []
        for a in stores():
            e = {"remote": a["remote"], "name": a["onedrive_email"] or a["name"]}
            try:
                e.update(ca.space(a, ca.store_path(ca.read_conf(), a)))
            except (subprocess.TimeoutExpired, json.JSONDecodeError):
                e["error"] = "Der Speicher antwortet nicht."
            except ca.Busy:
                # die Kopie laeuft gerade dorthin: zuletzt bekannter Platz
                e.update({k: v for k, v in (ns.read_json(os.path.join(ca.DATA, "logs", "cloud_copy.json")).get("space") or {}).get(a["remote"], {}).items() if k in ("total", "free", "used")})
            except ValueError as x:
                e["error"] = str(x)
            out.append(e)
        reply({"ok": True, "stores": out})

    if action == "scan":
        if ns.running():
            reply({"ok": False, "error": "Es wird schon gemessen."})
        start("scan")
        reply({"ok": True})

    if action == "save":
        account = P.get("account", [""])[0]
        if account and account not in [a["remote"] for a in stores()]:
            reply({"ok": False, "error": "Dieses Ziel ist kein Backup-Speicher."})
        inc = [x for x in P.get("include", []) if x]
        with ca.conf_lock():
            sel = ns.save_selection(inc, [x for x in P.get("exclude", []) if x], account)
        s = ns.summary(sel, tree)
        if s["unmeasured"] and not ns.running():
            start("measure")
        reply({"ok": True, "selection": sel, "sum": s})
    reply({"ok": False, "error": "Unbekannte Aktion."})
except SystemExit:
    raise
except ValueError as e:
    reply({"ok": False, "error": str(e)})
except Exception as e:
    reply({"ok": False, "error": "Interner Fehler: " + e.__class__.__name__})
