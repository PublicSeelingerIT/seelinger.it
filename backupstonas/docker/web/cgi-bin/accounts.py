#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 2.2
# Beschreibung: Kontoverwaltung der Cloud-Sicherungen (OneDrive privat, OneDrive for Business, Google Drive) fuers Dashboard.
#   Aktionen: list, update, remove, test, folders, set_folders. Anlegen und Verbinden laeuft ueber die Anmeldung beim Anbieter (web/oauth.py).
#   Konten stehen als ACCOUNT_N_* in backup.conf, die Zugangsdaten (Token, Client-Geheimnis) nur in rclone.conf (Rechte 600).
#   Token und Client-Geheimnis werden nie ausgegeben. Alle Eingaben werden geprueft; rclone wird nur mit Argumentlisten aufgerufen.
import concurrent.futures, json, os, re, subprocess, sys, urllib.parse

print("Content-Type: application/json\n")

sys.path.insert(0, os.environ.get("BACKUP_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")))
from cloud_accounts import (ALL, BAD_CONF_CHARS, DATA, EMAIL_RE, RCLONE, RCLONE_CONF, REMOTE_RE, TYPES, accounts_from, check_target, clean_err,  # noqa: E402
                            conf_lock, conn_cache, delete_section, drop_conn, forget_seen, read_conf, remotes, ROLES, run, set_accounts, store_path, test_remote, write_conf, STORAGE)
import storage  # noqa: E402


def reply(obj):
    print(json.dumps(obj))
    raise SystemExit


def fail(msg):
    reply({"ok": False, "error": msg})


def safe_text(v, label, maxlen=60):
    v = " ".join(str(v).split())
    if not v or len(v) > maxlen or any(c in BAD_CONF_CHARS for c in v) or any(ord(c) < 32 for c in v):
        fail(label + " ungueltig (1 bis %d Zeichen, ohne Anfuehrungszeichen, $, |, Backslash)." % maxlen)
    return v


def check_email(v, label, required):
    v = str(v).strip()
    if not v:
        if required:
            fail(label + " ist ein Pflichtfeld.")
        return ""
    if not EMAIL_RE.match(v):
        fail(label + " ist keine gueltige E-Mail-Adresse.")
    return v


def public(a, rem, conn):
    c = conn.get(a["remote"])
    return {"idx": a["idx"], "type": a["type"], "type_label": TYPES.get(a["type"], a["type"]), "name": a["name"],
            "remote": a["remote"], "login_email": a["onedrive_email"], "email": a["email"], "target": a["target"],
            "folders": a["folder_list"], "all": a["all"], "role": a["role"], "crypt": a["crypt"] == "1", "remote_exists": a["remote"] in rem,
            "conn": c, "storage": storage.public(a) if a["type"] in STORAGE else None}


def find(accs, idx):
    for a in accs:
        if str(a["idx"]) == str(idx):
            if not REMOTE_RE.match(a["remote"]):
                fail("Der Remote-Name dieses Kontos ist ungueltig.")
            return a
    fail("Unbekanntes Konto.")


method = os.environ.get("REQUEST_METHOD", "GET")
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0))) if method == "POST" else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
def g(k, default=""):
    return P.get(k, [default])[0]
action = g("action", "list")
if method != "POST" and action != "list":
    fail("Diese Aktion ist nur per POST erlaubt.")

_lock = conf_lock() if action in ("update", "remove", "set_folders") else None

try:
    d = read_conf()
    accs = accounts_from(d)

    if action == "list":
        rem = remotes()
        conn = conn_cache()
        reply({"ok": True, "accounts": [public(a, rem, conn) for a in accs], "types": TYPES})

    if action in ("storage_check", "storage_save"):
        q = {k: g(k) for k in ("name", "limit", "host", "port", "user", "password", "folder", "endpoint", "bucket", "region", "key", "secret", "fingerprint", "logintoken")}
        if action == "storage_check":
            reply({"ok": True, "fingerprints": storage.check(g("kind"), q)})
        reply({"ok": True, "idx": storage.save(g("kind"), q, g("acct") or None)})

    if action == "test":
        targets = accs if g("acct") == "all" else [find(accs, g("acct"))]
        targets = [t for t in targets if REMOTE_RE.match(t["remote"])]
        res = []
        # parallel pruefen, damit mehrere nicht erreichbare Konten die Antwort nicht um Minuten verzoegern
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            for a, (ok, msg) in zip(targets, ex.map(lambda t: test_remote(t["remote"]), targets)):
                res.append({"idx": a["idx"], "ok": ok, "msg": msg})
        reply({"ok": True, "results": res})

    if action == "update":
        a = find(accs, g("acct"))
        if a["type"] in STORAGE:
            fail("Dieser Speicher wird über seine Zugangsdaten bearbeitet.")
        a["name"] = safe_text(g("name"), "Anzeigename")
        a["onedrive_email"] = check_email(g("login_email"), "Konto-E-Mail", True)
        a["email"] = check_email(g("email"), "Report-Empfaenger", False)
        a["target"] = check_target(g("target"), accs, a["idx"])
        if g("role") in ROLES:
            a["role"] = g("role")
        set_accounts(d, accs)
        write_conf(d)
        reply({"ok": True})

    if action == "remove":
        a = find(accs, g("acct"))
        if g("confirm") != a["remote"]:
            fail("Bestaetigung fehlt (Remote-Name).")
        rest = [x for x in accs if x["idx"] != a["idx"]]
        for i, x in enumerate(rest, 1):
            x["idx"] = i
        set_accounts(d, rest)
        if not rest:
            for k in ("REMOTE_NAME", "QNAP_TARGET", "ONEDRIVE_FOLDERS", "EMAIL_TO"):
                d.pop(k, None)
        write_conf(d)
        # Status der verschobenen/entfernten Konten verwerfen (Nummern aendern sich)
        sf = os.path.join(DATA, "logs", "status.json")
        try:
            st = json.load(open(sf))
            st["accounts"] = [x for x in st.get("accounts", []) if int(x.get("index", 0)) < a["idx"]]
            st["account_count"] = len(rest)
            json.dump(st, open(sf, "w"))
        except Exception:
            pass
        if a["remote"] in remotes() and not any(x["remote"] == a["remote"] for x in rest):
            delete_section(a["remote"])
        drop_conn(a["remote"])
        forget_seen(a["remote"])
        reply({"ok": True})

    if action == "folders":
        a = find(accs, g("acct"))
        if a["type"] in STORAGE:
            fail("Ein Online-Speicher ist nur Ziel und hat keine Ordnerauswahl.")
        if a["remote"] not in remotes():
            fail("Das Konto ist noch nicht verbunden.")
        try:
            r = run([RCLONE, "lsjson", "--dirs-only", a["remote"] + ":", "--config", RCLONE_CONF, "--contimeout", "15s", "--timeout", "60s"], timeout=90)
        except subprocess.TimeoutExpired:
            fail("Zeitueberschreitung beim Laden der Ordner.")
        if r.returncode != 0:
            fail("Ordner konnten nicht geladen werden: " + clean_err(r.stderr))
        try:
            items = json.loads(r.stdout or "[]")
        except ValueError:
            fail("Unerwartete Antwort von rclone.")
        names = sorted({i.get("Name", "") for i in items if i.get("IsDir") and i.get("Name")}, key=str.lower)
        out = [{"name": n, "ok": n != ALL and not any(c in BAD_CONF_CHARS for c in n) and not any(ord(c) < 32 for c in n)} for n in names]
        own = store_path(d, a).lower()
        for x in out:
            if x["name"].lower() == own:
                x.update(ok=False, store=True)
        reply({"ok": True, "folders": out, "selected": [] if a["all"] else a["folder_list"], "all": a["all"]})

    if action == "set_folders":
        a = find(accs, g("acct"))
        if a["role"] == "store":
            fail("Dieses Konto ist nur Backup-Speicher der NAS. Soll es auch gesichert werden, das unter „Bearbeiten“ einschalten.")
        own = store_path(d, a).lower()
        sel = []
        for f in [] if g("all") == "1" else P.get("folder", []):
            if not f or f == ALL or "/" in f or any(c in BAD_CONF_CHARS for c in f) or any(ord(c) < 32 for c in f) or f in (".", ".."):
                fail("Ungueltiger Ordnername (nur Ordner der obersten Ebene; Sonderzeichen $ \" | / \\ nicht unterstuetzt).")
            if f.lower() == own:
                fail("Der Ordner %s enthält die Kopien der NAS und wird nicht gesichert." % f)
            if f not in sel:
                sel.append(f)
        a["folders"] = ALL + "|" if g("all") == "1" else "|".join(sel) + "|" if sel else ""
        forget_seen(a["remote"])  # ab jetzt gelten alle vorhandenen Ordner als bekannt, gemeldet wird nur, was danach neu entsteht
        set_accounts(d, accs)
        write_conf(d)
        reply({"ok": True, "count": len(sel)})

    fail("Unbekannte Aktion.")
except SystemExit:
    raise
except ValueError as e:
    reply({"ok": False, "error": str(e)})
except subprocess.TimeoutExpired:
    reply({"ok": False, "error": "Zeitueberschreitung."})
except Exception as e:
    reply({"ok": False, "error": "Fehler: " + str(e)[:200]})
