#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 1.2
# Beschreibung: IMAP-Konten fuers Dashboard (Reiter "E-Mail (IMAP)").
#   Eingabe (Formular "IMAP-Konto"):
#     address   Pflicht  "E-Mail-Adresse"
#     host      Pflicht  "IMAP-Server"
#     security  Pflicht  "Verschluesselung" (ssl = IMAPS, starttls)
#     port      Optional "Port" (leer = 993 bei ssl, 143 bei starttls)
#     user      Optional "Anmeldename" (leer = E-Mail-Adresse)
#     folder    Optional "Ordner" (mehrfach; keiner = alle Ordner)
#     target    Optional "Ziel auf der NAS" (leer = /share/Backup/IMAP/<Adresse>)
#     enabled   Optional "Aktiv" (1/0)
#     password  Optional "Passwort" (Pflicht bei neuem Postfach; leer beim Bearbeiten = unveraendert). Wird sofort verschluesselt im Vault abgelegt.
#   Aktionen: status (lesend), probe (Anmeldung mit den Formularwerten testen, speichert nichts), save, delete, test (Verbindung + Ordnerliste), run (Sicherung im Hintergrund).
#   Ablauf in Kurzfassung: Pruefung (POST nur von derselben Herkunft ueber server.py, strenge Wertepruefung, Sperre auf config/.conf.lock),
#     Durchfuehrung (nur IMAP_*-Zeilen in backup.conf ersetzen, atomar), Ergebnis als JSON.
#   Sicherheit: Passwoerter kommen nur per HTTPS aus einer angemeldeten Sitzung, liegen nur verschluesselt im Vault und werden nie ausgegeben.
import fcntl, json, os, re, secrets, subprocess, sys, tempfile, urllib.parse

print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
LOGDIR = os.path.join(DATA, "logs")
SCRIPTS = os.environ.get("IMAP_SCRIPTS", "/app/scripts")
sys.path.insert(0, SCRIPTS)
import imap_vault  # noqa: E402
import imap_backup as ib  # noqa: E402

KEYS = ("ID", "ADDRESS", "HOST", "PORT", "SECURITY", "USER", "FOLDERS", "TARGET", "ENABLED")
MAX_FOLDERS = 200


def reply(obj):
    print(json.dumps(obj, ensure_ascii=False))
    raise SystemExit


def fail(msg):
    reply({"ok": False, "error": msg})


def running():
    try:
        with open(ib.RUNLOCK, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def write_imap(d, accs):
    """Ersetzt alle IMAP_*-Zeilen in backup.conf (andere Zeilen bleiben unveraendert), atomar."""
    lines = []
    if os.path.exists(CONF):
        lines = open(CONF, encoding="utf-8", errors="replace").read().splitlines()
    lines = [l for l in lines if not re.match(r"\s*IMAP_[A-Z0-9_]*\s*=", l)]
    new = ['IMAP_COUNT="%d"' % len(accs)]
    for i, a in enumerate(accs, 1):
        for k in KEYS:
            v = str(a.get(k, ""))
            # backup.conf wird per Shell gelesen: diese Zeichen sind nie erlaubt
            if any(c in '"`$\\\r\n\0' for c in v) or (k != "FOLDERS" and "|" in v):
                raise ValueError("Ungueltiger Wert fuer " + k)
            new.append('IMAP_%d_%s="%s"' % (i, k, v))
    lines += new
    mode = 0o644
    try:
        mode = os.stat(CONF).st_mode & 0o777
    except OSError:
        pass
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".backup.conf.", dir=os.path.dirname(CONF))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, CONF)


def conf_accounts(d):
    """Rohwerte aller Konten (Schluessel wie in backup.conf)."""
    out = []
    for a in ib.accounts(d):
        i = a["index"]
        out.append({k: d.get("IMAP_%d_%s" % (i, k), "") for k in KEYS})
    return out


method = os.environ.get("REQUEST_METHOD", "GET")
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0) or 0)) if method == "POST" else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
g = lambda k, dflt="": P.get(k, [dflt])[0]
action = g("action", "status")
if method != "POST" and action != "status":
    fail("Diese Aktion ist nur per POST erlaubt.")

try:
    if action == "status":
        d = ib.read_conf()
        st = ib.load_status()
        vs = imap_vault.status()
        accs = []
        for a in ib.accounts(d):
            r = st["accounts"].get(ib.skey(a), {})
            accs.append({"index": a["index"], "id": a["id"], "address": a["address"], "host": a["host"], "port": a["port"],
                         "security": a["security"], "user": a["user"], "folders": a["folders"],
                         "folder_names": [ib.mutf7_decode(f) for f in a["folders"]], "target": a["target"],
                         "target_default": not d.get("IMAP_%d_TARGET" % a["index"]), "user_default": not d.get("IMAP_%d_USER" % a["index"]),
                         "enabled": a["enabled"], "invalid": a["invalid"], "password_set": a["id"] in vs["entries"], "result": r})
        tail = []
        if os.path.exists(ib.LOG):
            tail = [l.rstrip() for l in open(ib.LOG, encoding="utf-8", errors="replace").readlines()[-60:]]
        reply({"ok": True, "vault": {k: vs.get(k) for k in ("exists", "unlocked", "locked_until", "error")},
               "accounts": accs, "running": running(), "state": st.get("state", "never"), "finished": st.get("finished", ""),
               "duration_sec": st.get("duration_sec"), "log_tail": tail, "root": ib.ROOT,
               "backup_time": d.get("BACKUP_TIME", "02:00"), "backup_days": d.get("BACKUP_DAYS", "1 2 3 4 5 6 7")})

    if action == "test":
        idx = g("idx")
        if not idx.isdigit():
            fail("Konto fehlt.")
        try:
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "imap_backup.py"), "--test", idx],
                               capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
            reply(json.loads(r.stdout) if r.stdout.strip() else {"ok": False, "error": "Test lieferte kein Ergebnis."})
        except subprocess.TimeoutExpired:
            fail("Zeitüberschreitung beim Verbindungstest.")

    if action == "probe":
        # vor dem ersten Speichern: stimmt das Passwort? Nichts wird abgelegt.
        security = g("security", "ssl")
        port = g("port").strip() or ("993" if security == "ssl" else "143")
        acc = {"host": g("host").strip().lower(), "security": security, "user": g("user").strip() or g("address").strip()}
        password = g("password")
        if not ib.HOST_RE.match(acc["host"]) or security not in ("ssl", "starttls") or not port.isdigit() or not 1 <= int(port) <= 65535 or not ib.USER_RE.match(acc["user"]):
            fail("Server, Port oder Anmeldename ist ungültig.")
        if not password or len(password) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in password):
            fail("Bitte das Passwort des Postfachs eintragen.")
        acc["port"] = int(port)
        ib.TIMEOUT = 25
        try:
            M = ib.connect(acc, password)
            try:
                n = len([f for f in ib.list_folders(M) if f["selectable"]])
            finally:
                try:
                    M.logout()
                except Exception:
                    pass
        except Exception as e:
            fail(ib.describe(e))
        reply({"ok": True, "folders": n})

    if action == "run":
        idx = g("idx")
        if idx and not idx.isdigit():
            fail("Ungültiges Konto.")
        if running():
            fail("Die IMAP-Sicherung läuft bereits.")
        args = [sys.executable, os.path.join(SCRIPTS, "imap_backup.py"), "manual"] + (["--account", idx] if idx else [])
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        reply({"ok": True})

    # schreibende Aktionen: gleiche Sperre wie accounts.py/config.py/offsite.py
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    _lock = open(os.path.join(os.path.dirname(CONF), ".conf.lock"), "w")
    fcntl.flock(_lock, fcntl.LOCK_EX)
    d = ib.read_conf()
    accs = conf_accounts(d)

    if action == "save":
        idx = g("idx")
        if idx and (not idx.isdigit() or not 1 <= int(idx) <= len(accs)):
            fail("Konto nicht gefunden.")
        if not idx and len(accs) >= ib.MAX_ACCOUNTS:
            fail("Höchstens %d IMAP-Konten." % ib.MAX_ACCOUNTS)
        address = g("address").strip()
        host = g("host").strip().lower()
        security = g("security", "ssl")
        port = g("port").strip() or ("993" if security == "ssl" else "143")
        user = g("user").strip()
        target = g("target").strip().rstrip("/")
        enabled = g("enabled", "1")
        if not ib.ADDR_RE.match(address):
            fail("E-Mail-Adresse ungültig.")
        if not ib.HOST_RE.match(host):
            fail("IMAP-Server ungültig (nur Servername, z. B. imap.example.de).")
        if security not in ("ssl", "starttls"):
            fail("Verschlüsselung: nur SSL/TLS oder STARTTLS (unverschlüsselt ist nicht erlaubt).")
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            fail("Port ungültig.")
        if user and not ib.USER_RE.match(user):
            fail("Anmeldename ungültig (Buchstaben, Ziffern, . _ % + @ -).")
        if target and ib.safe_target(target) is None:
            fail("Ziel muss unter %s liegen (Buchstaben, Ziffern, Leerzeichen, . _ @ + -, kein ..)." % ib.ROOT)
        if enabled not in ("0", "1"):
            fail("Ungültiger Schalter.")
        password = g("password")
        if password and (len(password) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in password)):
            fail("Das Passwort enthält nicht erlaubte Zeichen.")
        if not idx and not password:
            fail("Bitte das Passwort des Postfachs eingeben.")
        if password and not imap_vault.status()["unlocked"]:
            fail("Der Passwort-Vault ist gesperrt. Bitte ab- und wieder anmelden.")
        folders = []
        for f in P.get("folder", []):
            if not f:
                continue
            if len(f) > 300 or any(c in ib.FOLDER_BAD or ord(c) < 32 for c in f):
                fail("Ordnername mit nicht erlaubten Zeichen: " + ib.mutf7_decode(f)[:60])
            if f not in folders:
                folders.append(f)
        if len(folders) > MAX_FOLDERS:
            fail("Höchstens %d Ordner." % MAX_FOLDERS)
        rec = accs[int(idx) - 1] if idx else {"ID": ""}
        if not ib.ID_RE.match(rec.get("ID", "")):
            used = set(a["ID"] for a in accs)
            rec["ID"] = next(x for x in iter(lambda: secrets.token_hex(4), None) if x not in used)
        for other in accs:
            if other is not rec and other["ADDRESS"].lower() == address.lower() and other["HOST"].lower() == host:
                fail("Dieses Konto ist bereits angelegt.")
        rec.update({"ADDRESS": address, "HOST": host, "PORT": port, "SECURITY": security, "USER": user,
                    "FOLDERS": "|".join(folders), "TARGET": target, "ENABLED": enabled})
        if password:
            imap_vault.set_password(rec["ID"], password)
        if not idx:
            accs.append(rec)
        write_imap(d, accs)
        reply({"ok": True, "id": rec["ID"], "index": accs.index(rec) + 1})

    if action == "delete":
        idx = g("idx")
        if not idx.isdigit() or not 1 <= int(idx) <= len(accs):
            fail("Konto nicht gefunden.")
        rec = accs.pop(int(idx) - 1)
        write_imap(d, accs)
        removed = False
        if ib.ID_RE.match(rec.get("ID", "")):
            removed = imap_vault.delete_entry(rec["ID"])
        reply({"ok": True, "password_removed": removed})

    fail("Unbekannte Aktion.")
except SystemExit:
    raise
except Exception as e:
    reply({"ok": False, "error": "Interner Fehler: " + e.__class__.__name__})
