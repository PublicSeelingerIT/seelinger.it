#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-10
# Version 1.0
# Beschreibung: IMAP-Sicherung (BackupsToNAS): holt neue Nachrichten der IMAP-Konten als .eml auf die NAS. Nur lesend am Server, loescht nie.
#   Eingabe (Konfiguration in /data/config/backup.conf, gepflegt im Dashboard-Reiter "E-Mail (IMAP)"):
#     IMAP_COUNT                   Pflicht  Anzahl der Konten
#     IMAP_N_ID                    Pflicht  feste Konto-ID (8 Hex-Zeichen), Schluessel fuer das Passwort im Vault
#     IMAP_N_ADDRESS               Pflicht  "E-Mail-Adresse" (Anzeige in Dashboard, Mail und Log)
#     IMAP_N_HOST / IMAP_N_PORT    Pflicht  "IMAP-Server" / "Port" (Standard 993)
#     IMAP_N_SECURITY              Pflicht  "Verschluesselung": ssl (IMAPS) oder starttls; unverschluesselt gibt es nicht
#     IMAP_N_USER                  Optional "Anmeldename" (leer = E-Mail-Adresse)
#     IMAP_N_FOLDERS               Optional "Ordner" (Servernamen mit | getrennt, leer = alle Ordner)
#     IMAP_N_TARGET                Optional "Ziel auf der NAS" (leer = /share/Backup/IMAP/<Adresse>)
#     IMAP_N_ENABLED               Optional "Aktiv" (1/0, Standard 1)
#     Passwort: nur im Vault (imap_vault.py), nie in backup.conf.
#   Aufruf: imap_backup.py [auto|manual] [--account N]   oder   imap_backup.py --test N  (Verbindungstest, JSON mit Ordnerliste)
#   Ablauf in Kurzfassung:
#     Pruefung: Konfiguration, Vault entsperrt (sonst Status "gesperrt", keine Anmeldung), TLS mit Zertifikats- und Namenspruefung.
#     Durchfuehrung: je Ordner EXAMINE (nur lesend), neue UIDs seit dem letzten Lauf, Abruf mit BODY.PEEK[] (setzt kein "gelesen"),
#       Ablage <Ziel>/<Ordner>/<UIDVALIDITY>_<UID>.eml (atomar), Stand in <Ziel>/.imap_state.json. Fehler in einem Ordner/Konto stoppen die anderen nicht.
#     Ergebnis: /data/logs/imap_status.json (je Konto Status, neue Nachrichten, fehlgeschlagene Ordner), Protokoll /data/logs/imap.log.
import base64, fcntl, hashlib, imaplib, json, os, re, socket, ssl, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import imap_vault  # noqa: E402

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
LOGDIR = os.path.join(DATA, "logs")
STATUS = os.path.join(LOGDIR, "imap_status.json")
LOG = os.path.join(LOGDIR, "imap.log")
RUNLOCK = os.environ.get("IMAP_RUNLOCK", "/tmp/imap-backup.lock")
ROOT = os.environ.get("IMAP_ROOT", "/share/Backup")
TIMEOUT = 120
BATCH_MAX_MSGS = 25
BATCH_MAX_BYTES = 20 * 1024 * 1024
MAX_MSG = 250 * 1024 * 1024
MAX_ACCOUNTS = 50

ID_RE = re.compile(r"^[0-9a-f]{8}$")
ADDR_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}$")
USER_RE = re.compile(r"^[A-Za-z0-9._%+@-]{1,128}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
SEG_RE = re.compile(r"^[A-Za-z0-9._@+ -]{1,100}$")
FOLDER_BAD = set('"`$\\|\r\n\0')
LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:\\.|[^"\\])*"|NIL)\s+(?P<name>.*)$', re.I)


class ImapErr(Exception):
    pass


# --- Konfiguration ---------------------------------------------------------------

def read_conf():
    d = {}
    if os.path.exists(CONF):
        for line in open(CONF, encoding="utf-8", errors="replace"):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    return d


def safe_target(path):
    """Ziel muss unter ROOT liegen (keine .., keine Sonderzeichen, Symlinks duerfen nicht hinausfuehren)."""
    if not path.startswith(ROOT + "/"):
        return None
    rel = path[len(ROOT) + 1:].rstrip("/")
    if not rel or len(rel) > 400 or not all(SEG_RE.match(s) and s not in (".", "..") and s == s.strip() for s in rel.split("/")):
        return None
    root = os.path.realpath(ROOT)
    real = os.path.realpath(os.path.join(ROOT, rel))
    if not real.startswith(root + os.sep):
        return None
    return os.path.join(ROOT, rel)


def accounts(d):
    """Liste der Konten aus backup.conf; ungueltige Eintraege tragen 'invalid' mit dem Grund."""
    try:
        n = max(0, min(int(d.get("IMAP_COUNT", "0") or 0), MAX_ACCOUNTS))
    except ValueError:
        n = 0
    out = []
    for i in range(1, n + 1):
        g = lambda k, dflt="": d.get("IMAP_%d_%s" % (i, k), dflt)
        a = {"index": i, "id": g("ID"), "address": g("ADDRESS"), "host": g("HOST"), "port": g("PORT", "993"),
             "security": g("SECURITY", "ssl"), "user": g("USER") or g("ADDRESS"), "enabled": g("ENABLED", "1") != "0",
             "folders": [f for f in g("FOLDERS").split("|") if f], "target": g("TARGET") or "%s/IMAP/%s" % (ROOT, g("ADDRESS"))}
        why = None
        if not ID_RE.match(a["id"]):
            why = "Konto-ID"
        elif not ADDR_RE.match(a["address"]):
            why = "E-Mail-Adresse"
        elif not HOST_RE.match(a["host"]):
            why = "IMAP-Server"
        elif not a["port"].isdigit() or not 1 <= int(a["port"]) <= 65535:
            why = "Port"
        elif a["security"] not in ("ssl", "starttls"):
            why = "Verschluesselung"
        elif not USER_RE.match(a["user"]):
            why = "Anmeldename"
        elif any(c in FOLDER_BAD or ord(c) < 32 for f in a["folders"] for c in f):
            why = "Ordner"
        elif safe_target(a["target"]) is None:
            why = "Ziel auf der NAS"
        a["port"] = int(a["port"]) if a["port"].isdigit() else 0
        a["invalid"] = why
        out.append(a)
    return out


# --- IMAP-Hilfen -------------------------------------------------------------------

def mutf7_decode(s):
    """IMAP-Ordnernamen (modified UTF-7, RFC 3501) in Klartext."""
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c != "&":
            out.append(c)
            i += 1
            continue
        j = s.find("-", i)
        if j == -1:
            out.append(s[i:])
            break
        if j == i + 1:
            out.append("&")
        else:
            b = s[i + 1:j].replace(",", "/")
            try:
                out.append(base64.b64decode(b + "=" * (-len(b) % 4)).decode("utf-16-be"))
            except Exception:
                out.append(s[i:j + 1])
        i = j + 1
    return "".join(out)


def _unquote(b):
    return re.sub(rb"\\(.)", rb"\1", b[1:-1])


def parse_list(data):
    res = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):
            m = LIST_RE.match(item[0])
            if not m:
                continue
            name = item[1]
        else:
            m = LIST_RE.match(item)
            if not m:
                continue
            name = m.group("name").strip()
            if len(name) >= 2 and name[:1] == b'"' and name[-1:] == b'"':
                name = _unquote(name)
        flags = m.group("flags").decode("ascii", "replace").lower().split()
        dl = m.group("delim")
        delim = None if dl.upper() == b"NIL" else _unquote(dl).decode("ascii", "replace")
        raw = name.decode("utf-8", "replace")
        res.append({"raw": raw, "name": mutf7_decode(raw), "delim": delim,
                    "selectable": "\\noselect" not in flags and "\\nonexistent" not in flags})
    return res


def quote_mbox(raw):
    return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'


def seg_safe(s):
    t = "".join("_" if (ord(c) < 32 or ord(c) == 127 or c in "/\\") else c for c in s).strip()
    if t in ("", ".", "..") or t.startswith("."):
        t = "_" + t
    t = t[:80]
    if t != s:
        t += "~" + hashlib.sha1(s.encode("utf-8")).hexdigest()[:6]
    return t


def folder_dir(f):
    parts = f["name"].split(f["delim"]) if f["delim"] else [f["name"]]
    return "/".join(seg_safe(p) for p in parts if p != "") or seg_safe(f["name"])


def describe(e):
    """Feste, verstaendliche Fehlertexte (ohne Geheimnisse)."""
    if isinstance(e, ImapErr):
        return str(e)
    if isinstance(e, imap_vault.VaultError):
        return str(e)
    if isinstance(e, ssl.SSLCertVerificationError):
        return "Zertifikat des Servers ungültig oder passt nicht zum Servernamen (Verbindung abgelehnt)."
    if isinstance(e, ssl.SSLError):
        return "TLS-Fehler beim Verbindungsaufbau."
    if isinstance(e, socket.gaierror):
        return "Servername nicht auflösbar (IMAP-Server prüfen)."
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "Zeitüberschreitung (Server antwortet nicht)."
    if isinstance(e, ConnectionRefusedError):
        return "Verbindung abgelehnt (Server/Port prüfen)."
    if isinstance(e, imaplib.IMAP4.abort):
        return "Verbindung vom Server getrennt."
    if isinstance(e, imaplib.IMAP4.error):
        t = str(e)
        if re.search(r"AUTHENTICATIONFAILED|AUTHENTICATE|LOGIN|credentials|password", t, re.I):
            return "Anmeldung abgelehnt (Passwort bzw. App-Passwort prüfen; Microsoft 365 erlaubt keine Passwort-Anmeldung)."
        return "IMAP-Fehler: " + re.sub(r"[^\x20-\x7e]", "?", t)[:160]
    if isinstance(e, OSError):
        return "Netzwerk-/Dateifehler: " + (e.strerror or e.__class__.__name__)
    return "Unerwarteter Fehler: " + e.__class__.__name__


def connect(acc, password):
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if acc["security"] == "ssl":
        M = imaplib.IMAP4_SSL(acc["host"], acc["port"], ssl_context=ctx, timeout=TIMEOUT)
    else:
        M = imaplib.IMAP4(acc["host"], acc["port"], timeout=TIMEOUT)
        if "STARTTLS" not in M.capabilities:
            M.shutdown()
            raise ImapErr("Server bietet kein STARTTLS an (unverschlüsselt wird nicht gesichert).")
        M.starttls(ssl_context=ctx)
    try:
        user = acc["user"]
        if user.isascii() and password.isascii():
            M.login(user, password)
        else:
            if "AUTH=PLAIN" not in M.capabilities:
                raise ImapErr("Passwort mit Sonderzeichen, der Server unterstützt dafür kein AUTH=PLAIN.")
            M.authenticate("PLAIN", lambda _: b"\0" + user.encode("utf-8") + b"\0" + password.encode("utf-8"))
    except BaseException:
        try:
            M.shutdown()
        except Exception:
            pass
        raise
    return M


def list_folders(M):
    typ, data = M.list()
    if typ != "OK":
        raise ImapErr("Ordnerliste nicht lesbar.")
    return parse_list(data)


# --- Sicherung -----------------------------------------------------------------------

class Logger:
    def __init__(self, quiet=False):
        self.quiet = quiet
        os.makedirs(LOGDIR, exist_ok=True)
        try:
            if os.path.getsize(LOG) > 1048576:
                lines = open(LOG, encoding="utf-8", errors="replace").readlines()[-2000:]
                open(LOG, "w", encoding="utf-8").writelines(lines)
        except OSError:
            pass

    def __call__(self, text):
        line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if not self.quiet:
            print(line, flush=True)


def atomic_json(path, obj):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def write_eml(path, data):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def backup_folder(M, f, target, st, log):
    """Sichert einen Ordner. Gibt die Anzahl neuer Nachrichten zurueck; Fehler als Exception."""
    raw = f["raw"]
    if not raw.isascii():
        raise ImapErr("Ordnername nicht im IMAP-Standardformat.")
    rel = folder_dir(f)
    fdir = os.path.join(target, rel)
    real_t = os.path.realpath(target)
    os.makedirs(fdir, exist_ok=True)
    if not os.path.realpath(fdir).startswith(real_t + os.sep):
        raise ImapErr("Zielordner liegt ausserhalb des Ziels.")
    typ, data = M.select(quote_mbox(raw), readonly=True)
    if typ != "OK":
        raise ImapErr("Ordner lässt sich nicht öffnen.")
    exists = int(data[0]) if data and data[0] and data[0].isdigit() else 0
    _, uv = M.response("UIDVALIDITY")
    uv = int(uv[0]) if uv and uv[0] and uv[0].isdigit() else None
    if uv is None:
        typ, sd = M.status(quote_mbox(raw), "(UIDVALIDITY)")
        m = re.search(rb"UIDVALIDITY (\d+)", sd[0] or b"") if typ == "OK" and sd else None
        if not m:
            raise ImapErr("Server liefert keine UIDVALIDITY.")
        uv = int(m.group(1))
    fs = st.setdefault(raw, {})
    if fs.get("uidvalidity") != uv:
        fs.update({"uidvalidity": uv, "last_uid": 0})
    fs["dir"] = rel
    last = int(fs.get("last_uid", 0))
    if exists == 0:
        return 0
    typ, data = M.uid("FETCH", "%d:*" % (last + 1), "(UID RFC822.SIZE)")
    if typ != "OK":
        raise ImapErr("Nachrichtenliste nicht lesbar.")
    todo = []
    for it in data or []:
        if isinstance(it, tuple):
            it = it[0]
        if not it:
            continue
        mu = re.search(rb"UID (\d+)", it)
        ms = re.search(rb"RFC822\.SIZE (\d+)", it)
        if mu and int(mu.group(1)) > last:
            todo.append((int(mu.group(1)), int(ms.group(1)) if ms else 0))
    todo.sort()
    new, skipped = 0, 0
    i = 0
    while i < len(todo):
        batch, size = [], 0
        while i < len(todo) and len(batch) < BATCH_MAX_MSGS and (not batch or size + todo[i][1] <= BATCH_MAX_BYTES):
            if todo[i][1] > MAX_MSG:
                log("  Nachricht zu groß (%d MB), übersprungen: %s UID %d" % (todo[i][1] // 1048576, f["name"], todo[i][0]))
                skipped += 1
                i += 1
                continue
            batch.append(todo[i][0])
            size += todo[i][1]
            i += 1
        if not batch:
            continue
        typ, data = M.uid("FETCH", ",".join(str(u) for u in batch), "(UID BODY.PEEK[])")
        if typ != "OK":
            raise ImapErr("Abruf fehlgeschlagen.")
        got = {}
        k = 0
        while k < len(data):
            it = data[k]
            if isinstance(it, tuple):
                tail = data[k + 1] if k + 1 < len(data) and isinstance(data[k + 1], bytes) else b""
                mu = re.search(rb"UID (\d+)", it[0]) or re.search(rb"UID (\d+)", tail)
                if mu:
                    got[int(mu.group(1))] = it[1]
                k += 2 if tail else 1
            else:
                k += 1
        for u in batch:
            if u not in got:
                # Nachricht nicht geliefert: Stand nur bis davor fortschreiben, naechster Lauf versucht es erneut
                atomic_json(os.path.join(target, ".imap_state.json"), {"folders": st})
                raise ImapErr("%d von %d Nachrichten nicht geliefert." % (len([x for x in batch if x not in got]), len(batch)))
            write_eml(os.path.join(fdir, "%d_%d.eml" % (uv, u)), got[u])
            fs["last_uid"] = u
            new += 1
        atomic_json(os.path.join(target, ".imap_state.json"), {"folders": st})
    if skipped:
        raise ImapErr("%d Nachricht(en) größer %d MB übersprungen." % (skipped, MAX_MSG // 1048576))
    return new


def backup_account(acc, log):
    t0 = time.time()
    res = {"address": acc["address"], "index": acc["index"], "status": "error", "new": 0, "folders": 0, "failed": [],
           "message": "", "last_run": time.strftime("%Y-%m-%d %H:%M:%S"), "duration_sec": 0}
    log("--- IMAP %d: %s (%s) ---" % (acc["index"], acc["address"], acc["host"]))
    try:
        if acc["invalid"]:
            raise ImapErr("Konfiguration ungültig: " + acc["invalid"])
        target = safe_target(acc["target"])
        try:
            pw = imap_vault.get_password(acc["id"])
        except imap_vault.VaultLocked as e:
            res["status"] = "locked"
            raise ImapErr(str(e))
        os.makedirs(target, exist_ok=True)
        if not os.path.realpath(target).startswith(os.path.realpath(ROOT) + os.sep):
            raise ImapErr("Ziel liegt ausserhalb von " + ROOT)
        M = connect(acc, pw)
        del pw
        try:
            folders = [f for f in list_folders(M) if f["selectable"]]
            if acc["folders"]:
                want = set(acc["folders"])
                missing = want - set(f["raw"] for f in folders)
                folders = [f for f in folders if f["raw"] in want]
                for x in sorted(missing):
                    res["failed"].append(mutf7_decode(x))
                    log("  Ordner fehlt am Server: %s" % mutf7_decode(x))
            statef = os.path.join(target, ".imap_state.json")
            try:
                st = json.load(open(statef, encoding="utf-8")).get("folders", {})
            except Exception:
                st = {}
            for f in folders:
                res["folders"] += 1
                try:
                    n = backup_folder(M, f, target, st, log)
                    res["new"] += n
                    if n:
                        log("  %s: %d neu" % (f["name"], n))
                except (imaplib.IMAP4.abort, OSError) as e:
                    res["failed"].append(f["name"])
                    log("  FEHLER %s: %s" % (f["name"], describe(e)))
                    # Verbindung neu aufbauen und mit dem naechsten Ordner weitermachen
                    try:
                        M.shutdown()
                    except Exception:
                        pass
                    M = connect(acc, imap_vault.get_password(acc["id"]))
                except Exception as e:
                    res["failed"].append(f["name"])
                    log("  FEHLER %s: %s" % (f["name"], describe(e)))
            atomic_json(statef, {"folders": st})
        finally:
            try:
                M.logout()
            except Exception:
                pass
        if res["failed"]:
            res["message"] = "Fehlgeschlagen: " + ", ".join(res["failed"][:5]) + (" …" if len(res["failed"]) > 5 else "")
        else:
            res["status"] = "ok"
            res["message"] = "%d neue Nachricht(en)" % res["new"]
    except Exception as e:
        res["message"] = describe(e)
        log("  FEHLER: " + res["message"])
    res["duration_sec"] = int(time.time() - t0)
    log("--- IMAP %d Ende: %s Status: %s, neu: %d ---" % (acc["index"], acc["address"], res["status"], res["new"]))
    return res


def load_status():
    try:
        s = json.load(open(STATUS, encoding="utf-8"))
        if isinstance(s.get("accounts"), dict):
            return s
    except Exception:
        pass
    return {"state": "never", "accounts": {}}


def skey(a):
    return a["id"] if ID_RE.match(a["id"]) else "idx%d" % a["index"]


def run(mode, only):
    log = Logger(quiet=(mode == "manual"))
    lockf = open(RUNLOCK, "a")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("IMAP-Sicherung läuft bereits.", flush=True)
        return 3
    d = read_conf()
    accs = [a for a in accounts(d) if a["enabled"] and (only is None or a["index"] == only)]
    if not accs:
        return 0
    s = load_status()
    t0 = time.time()
    s.update({"state": "running", "started": time.strftime("%Y-%m-%d %H:%M:%S")})
    atomic_json(STATUS, s)
    log("=== IMAP-Sicherung Start (%s) ===" % mode)
    known = set(skey(a) for a in accounts(d))
    s["accounts"] = {k: v for k, v in s["accounts"].items() if k in known}
    for a in accs:
        s["accounts"][skey(a)] = backup_account(a, log)
        atomic_json(STATUS, s)
    res = [s["accounts"].get(skey(a), {}) for a in accounts(d) if a["enabled"]]
    states = set(r.get("status") for r in res)
    s["state"] = "error" if "error" in states else "locked" if "locked" in states else "ok"
    s["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    s["duration_sec"] = int(time.time() - t0)
    atomic_json(STATUS, s)
    log("=== IMAP-Sicherung Ende: %s (%ds) ===" % (s["state"], s["duration_sec"]))
    return 0 if s["state"] == "ok" else 1


def test(idx):
    """Verbindungstest fuer das Dashboard: JSON mit Ordnerliste, nie mit Geheimnissen."""
    d = read_conf()
    acc = next((a for a in accounts(d) if a["index"] == idx), None)
    if acc is None:
        return {"ok": False, "error": "Konto nicht gefunden."}
    if acc["invalid"]:
        return {"ok": False, "error": "Konfiguration ungültig: " + acc["invalid"]}
    try:
        M = connect(acc, imap_vault.get_password(acc["id"]))
        try:
            folders = list_folders(M)
        finally:
            try:
                M.logout()
            except Exception:
                pass
    except Exception as e:
        return {"ok": False, "error": describe(e), "locked": isinstance(e, imap_vault.VaultLocked)}
    folders.sort(key=lambda f: (f["raw"].upper() != "INBOX", f["name"].lower()))
    return {"ok": True, "folders": [{"raw": f["raw"], "name": f["name"], "selectable": f["selectable"],
                                     "usable": f["selectable"] and not any(c in FOLDER_BAD or ord(c) < 32 for c in f["raw"])}
                                    for f in folders[:1000]]}


def main(argv):
    os.umask(0o022)
    args = argv[1:]
    if len(args) == 2 and args[0] == "--test" and args[1].isdigit():
        print(json.dumps(test(int(args[1])), ensure_ascii=False))
        return 0
    mode, only = "auto", None
    while args:
        a = args.pop(0)
        if a in ("auto", "manual"):
            mode = a
        elif a == "--account" and args and args[0].isdigit():
            only = int(args.pop(0))
        else:
            print("Aufruf: imap_backup.py [auto|manual] [--account N] | --test N", file=sys.stderr)
            return 2
    return run(mode, only)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
