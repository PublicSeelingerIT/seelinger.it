#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.1
# Beschreibung: Bibliothek der Cloud-Konten (OneDrive privat/Business, Google Drive). Genutzt von web/cgi-bin/accounts.py und web/oauth.py.
#   Eingabe: keine Kommandozeile. Konten stehen als ACCOUNT_N_* in backup.conf, die Zugangsdaten nur in rclone.conf (Rechte 600).
#   Ablauf in Kurzfassung:
#     Pruefung:      alle Werte streng (backup.conf wird per Shell gelesen), Zielordner nur unter /share/Backup und ohne Ueberschneidung.
#     Durchfuehrung: connect() legt ein Konto an oder verbindet es neu. rclone.conf wird direkt und atomar geschrieben, damit Token und
#                    App-Geheimnis nie in einer Prozessliste stehen; laeuft rclone gerade, wird nach dem Schreiben geprueft und notfalls wiederholt.
#     Ergebnis:      ValueError mit verstaendlichem Text bei jedem Fehler.
#   Rolle eines Kontos (ACCOUNT_N_ROLE): "source" = wird auf die NAS gesichert, "store" = Backup-Speicher der NAS (nur Ziel), "both" = beides.
#   Der Ordner mit den Kopien der NAS (store_path) wird bei Speicher-Konten nie zurueckgesichert, sonst liefe die Sicherung im Kreis.
#   Leer = automatisch: das Konto des frueheren Off-Site-Uploads (OFFSITE_ACCOUNT) ohne gewaehlte Ordner ist Speicher, alles andere Quelle.
import contextlib, fcntl, json, os, re, subprocess, tempfile, threading, time

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
RCLONE = os.environ.get("RCLONE_BIN", "/usr/local/bin/rclone")
RCLONE_CONF = os.environ.get("RCLONE_CONF", os.path.join(DATA, "config", "rclone.conf"))
CONN = os.path.join(DATA, "logs", "conn.json")
SEEN_DIR = os.path.join(DATA, "config", "ordner_bekannt")  # je Konto die Ordner, die bei der letzten Auswahl schon da waren
VERSIONS_DIR = os.environ.get("OD_VERSIONS_DIR", "/share/Backup/BackupsToNAS-Versionen")
BACKUP_ROOT = os.environ.get("BACKUP_ROOT", "/share/Backup")

ACC_KEYS = ("NAME", "REMOTE", "TARGET", "FOLDERS", "EMAIL", "CRYPT", "ONEDRIVE_EMAIL", "TYPE", "ROLE", "ROOT", "LIMIT_GB")
TYPES = {"onedrive": "OneDrive (privat)", "onedrive-business": "OneDrive for Business", "drive": "Google Drive", "sftp": "Online-Speicher (SFTP)", "s3": "Online-Speicher (S3)", "jotta": "Online-Speicher (Jottacloud)"}
STORAGE = ("sftp", "s3", "jotta")  # nur Ziel, Anmeldung mit Zugangsdaten statt Anmeldeseite (scripts/storage.py)
RCLONE_TYPE = {"onedrive": "onedrive", "onedrive-business": "onedrive", "drive": "drive"}
REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
CLIENT_RE = re.compile(r"^[A-Za-z0-9._~-]{8,200}$")
BAD_CONF_CHARS = set('"`$\\|\r\n\0')
MAX_ACCOUNTS = 20
ROLES = ("source", "store", "both")
STORE_DEFAULT = "BackupsToNAS-Offsite"
ALL = "*"  # Ordnerauswahl "Alles, auch kuenftige Ordner"
# diese Angaben gehoeren zur Anmeldung und werden beim Neuverbinden ersetzt, eigene Zusatzoptionen im Abschnitt bleiben
AUTH_KEYS = {"type", "client_id", "client_secret", "token", "auth_url", "token_url", "tenant", "drive_id", "drive_type", "access_scopes", "scope", "region",
             "host", "port", "user", "pass", "known_hosts_file", "shell_type", "md5sum_command", "sha1sum_command", "provider", "access_key_id", "secret_access_key", "endpoint", "no_check_bucket",
             "configVersion", "tokenURL", "device", "mountpoint", "username", "hard_delete"}


# --- backup.conf ------------------------------------------------------------------------------------

def conf_lock():
    """Nur ein Schreibvorgang gleichzeitig (accounts.py, config.py, imap.py, git-token.py nutzen dieselbe Sperre)."""
    os.makedirs(os.path.join(DATA, "config"), exist_ok=True)
    f = open(os.path.join(DATA, "config", ".conf.lock"), "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def read_conf():
    d = {}
    if os.path.exists(CONF):
        with open(CONF, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    d[k.strip()] = v.strip().strip('"')
    return d


def _replace(path, text, mode):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_conf(d):
    """Schreibt alle Schluessel unveraendert zurueck (auch unbekannte), atomar."""
    for k, v in d.items():
        if not re.fullmatch(r"[A-Za-z0-9_]+", k):
            raise ValueError("Ungueltiger Schluessel " + k[:30])
        # Konto-Werte werden per Shell-source gelesen: keine Zeichen, die dort Code ausfuehren koennten ("|" ist als Ordner-Trenner erlaubt)
        if re.match(r"ACCOUNT_\d+_|(REMOTE_NAME|QNAP_TARGET|ONEDRIVE_FOLDERS|EMAIL_TO)$", k) and any(c in BAD_CONF_CHARS - {"|"} for c in str(v)):
            raise ValueError("Ungueltiger Wert fuer " + k)
    count = int(d.get("ACCOUNT_COUNT", "0"))
    first = ["ACCOUNT_COUNT"]
    for i in range(1, count + 1):
        first += ["ACCOUNT_%d_%s" % (i, k) for k in ACC_KEYS]
    rest = [k for k in d if k not in first and not re.match(r"ACCOUNT_\d+_", k)]
    lines = ['%s="%s"' % (k, d.get(k, "")) for k in first if k in d] + ['%s="%s"' % (k, d[k]) for k in rest]
    _replace(CONF, "\n".join(lines) + "\n", 0o600)  # enthaelt das Passwort des Mailservers


def accounts_from(d):
    out = []
    try:
        n = int(d.get("ACCOUNT_COUNT", "1"))
    except ValueError:
        n = 1
    for i in range(1, min(n, MAX_ACCOUNTS) + 1):
        a = {"idx": i}
        for k in ACC_KEYS:
            a[k.lower()] = d.get("ACCOUNT_%d_%s" % (i, k), "")
        if not a["type"]:
            a["type"] = "onedrive"
        if not a["name"]:
            a["name"] = "Konto %d" % i
        raw = a["folders"]
        a["folder_list"] = [x for x in (raw.split("|") if "|" in raw else raw.split()) if x]
        a["all"] = a["folder_list"] == [ALL]
        if a["type"] in STORAGE:
            a["role"] = "store"
        if a["role"] not in ROLES:
            a["role"] = "store" if d.get("OFFSITE_ACCOUNT", "") == str(i) and not a["folder_list"] else "source"
        out.append(a)
    return out


def set_accounts(d, accs):
    """Schreibt die Kontenliste in das conf-Dictionary (alte ACCOUNT_*-Schluessel werden ersetzt)."""
    for k in [k for k in d if re.match(r"ACCOUNT_\d+_", k)]:
        del d[k]
    d["ACCOUNT_COUNT"] = str(len(accs))
    for i, a in enumerate(accs, 1):
        for k in ACC_KEYS:
            d["ACCOUNT_%d_%s" % (i, k)] = a.get(k.lower(), "")
    if accs:  # Rueckwaertskompatibilitaet (Konto 1)
        d["REMOTE_NAME"] = accs[0].get("remote", "")
        d["QNAP_TARGET"] = accs[0].get("target", "")
        d["ONEDRIVE_FOLDERS"] = accs[0].get("folders", "")
        d["EMAIL_TO"] = accs[0].get("email", "")


def store_path(d, a):
    """Ordner der NAS-Kopien in diesem Konto oder "" (reine Quelle, die nie Speicher war)."""
    if a["role"] != "source" or d.get("OFFSITE_ACCOUNT", "") == str(a["idx"]):
        base = d.get("OFFSITE_PATH", "").strip("/") or STORE_DEFAULT
        return a["root"] + "/" + base if a["type"] in STORAGE and a["root"] else base  # bei S3 ist der erste Teil der Bucket
    return ""


def slug(remote):
    return re.sub(r"[^A-Za-z0-9._-]", "_", remote)


def seen_file(remote):
    return os.path.join(SEEN_DIR, slug(remote) + ".txt")


def forget_seen(remote):
    try:
        os.unlink(seen_file(remote))
    except OSError:
        pass


def check_target(v, accs, skip_idx=0):
    git_target = read_conf().get("GIT_TARGET", "") or BACKUP_ROOT + "/repo-backups"
    v = str(v).strip()
    ok = v.startswith(BACKUP_ROOT + "/") and re.fullmatch(r"[A-Za-z0-9._@+ /-]+", v) and "//" not in v and not v.endswith("/") \
        and all(p not in ("", ".", "..") for p in v.split("/")[1:])
    if not ok:
        raise ValueError("Der Zielordner muss unter %s/ liegen (Buchstaben, Ziffern, . _ @ + - Leerzeichen)." % BACKUP_ROOT)
    for blocked in (git_target.rstrip("/"), BACKUP_ROOT + "/repo-backups", VERSIONS_DIR, BACKUP_ROOT + "/BackupsToNAS-Archiv", BACKUP_ROOT + "/IMAP"):
        if v == blocked or v.startswith(blocked + "/") or blocked.startswith(v + "/"):
            raise ValueError("Dieser Zielordner ist für andere Zwecke reserviert.")
    for a in accs:
        if a["idx"] != skip_idx and a["target"] and (v == a["target"] or v.startswith(a["target"] + "/") or a["target"].startswith(v + "/")):
            raise ValueError("Der Zielordner überschneidet sich mit dem Konto %s." % (a["onedrive_email"] or a["name"]))
    return v


# --- rclone -----------------------------------------------------------------------------------------

def run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def _read_rclone():
    """rclone.conf als Liste [(Abschnitt, [Zeilen])]; der erste Eintrag (None) ist der Kopf vor dem ersten Abschnitt."""
    parts = [(None, [])]
    try:
        with open(RCLONE_CONF, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    if re.search(r"^RCLONE_ENCRYPT_V", text, re.M):
        raise ValueError("rclone.conf ist mit einem eigenen Passwort verschlüsselt und kann nicht bearbeitet werden.")
    for line in text.splitlines():
        m = re.fullmatch(r"\s*\[(.+)\]\s*", line)
        if m:
            parts.append((m.group(1), []))
        else:
            parts[-1][1].append(line)
    return parts


def _kv(lines):
    out = {}
    for l in lines:
        k, sep, v = l.partition("=")
        if sep and not l.lstrip().startswith(("#", ";")):
            out[k.strip()] = v.strip()
    return out


def remotes():
    return [n for n, _ in _read_rclone() if n is not None]


def section(remote):
    """Einstellungen eines Abschnitts (enthaelt Geheimnisse, nie ausgeben)."""
    for n, lines in _read_rclone():
        if n == remote:
            return _kv(lines)
    return {}


def edit_rclone(change, check):
    """change(parts) aendert die Abschnitte, check(parts) bestaetigt das Ergebnis.
    rclone schreibt die Datei beim Erneuern eines Tokens selbst neu. Darum: Aenderung zwischen Lesen und Schreiben erkennen,
    kurz danach nachsehen und bei Bedarf wiederholen. So geht weder ein fremdes Token noch der eigene Eintrag verloren."""
    def stamp():
        try:
            s = os.stat(RCLONE_CONF)
            return s.st_mtime_ns, s.st_size, s.st_ino
        except FileNotFoundError:
            return None
    for _ in range(20):
        before = stamp()
        parts = _read_rclone()
        change(parts)
        out = []
        for n, lines in parts:
            while lines and not lines[-1].strip():
                lines.pop()
            if n is not None:
                out += ["[%s]" % n]
            out += lines + ([""] if n is not None or lines else [])
        if stamp() != before:
            time.sleep(0.1)
            continue
        _replace(RCLONE_CONF, "\n".join(out).rstrip("\n") + "\n", 0o600)
        time.sleep(0.4)
        if check(_read_rclone()):
            return
    raise ValueError("Die Zugangsdaten ließen sich nicht speichern, weil gerade eine Sicherung läuft. Bitte gleich noch einmal versuchen.")


def write_section(remote, values):
    if not REMOTE_RE.match(remote):
        raise ValueError("Ungültiger technischer Name.")
    for k, v in values.items():
        if not re.fullmatch(r"[A-Za-z0-9_]+", k) or any(ord(c) < 32 for c in v):
            raise ValueError("Ungültiger Wert für die Verbindung.")

    def change(parts):
        new = ["%s = %s" % kv for kv in values.items()]
        for n, lines in parts:
            if n == remote:
                keep = [l for l in lines if l.partition("=")[0].strip() not in AUTH_KEYS]
                lines[:] = new + keep
                return
        parts.append((remote, new))
    # das Token darf rclone inzwischen selbst erneuert haben, alles andere muss stimmen
    fixed = {k: v for k, v in values.items() if k != "token"}
    edit_rclone(change, lambda parts: any(n == remote and fixed.items() <= _kv(l).items() for n, l in parts))


def delete_section(remote):
    def change(parts):
        parts[:] = [p for p in parts if p[0] != remote]
    edit_rclone(change, lambda parts: all(n != remote for n, _ in parts))


def renew_secret(client_id, secret):
    """Neues App-Geheimnis in allen Konten eintragen, die mit dieser App verbunden sind. Rueckgabe: Anzahl."""
    if not (CLIENT_RE.match(client_id) and CLIENT_RE.match(secret)):
        raise ValueError("Client-ID oder Geheimnis ungültig.")
    hit = lambda l: _kv(l).get("client_id") == client_id
    names = [n for n, l in _read_rclone() if n is not None and hit(l)]
    if not names:
        return 0

    def change(parts):
        for n, lines in parts:
            if n in names:
                lines[:] = [l for l in lines if l.partition("=")[0].strip() != "client_secret"]
                lines.append("client_secret = " + secret)
    edit_rclone(change, lambda parts: all(_kv(l).get("client_secret") == secret for n, l in parts if n in names))
    return len(names)


class Busy(ValueError):
    pass


@contextlib.contextmanager
def alone(remote, wait=0):
    """Jottacloud tauscht bei jeder Erneuerung den Anmeldeschluessel aus und sperrt die Anmeldung, sobald ein alter noch einmal benutzt wird.
    Deshalb spricht immer nur ein Prozess mit diesem Speicher. Bei allen anderen Anbietern passiert hier nichts. Nicht verschachteln."""
    if section(remote).get("type") != "jottacloud":
        yield
        return
    end = time.time() + wait
    with open(os.path.join(tempfile.gettempdir(), "btn-allein-%s.lock" % slug(remote)), "a") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= end:
                    raise Busy("Der Speicher wird gerade benutzt. Jottacloud erlaubt nur eine Verbindung zugleich. Läuft die Kopie, bitte zuerst anhalten.")
                time.sleep(0.5)
        yield


# --- Verbindungsprobe --------------------------------------------------------------------------------

_conn_lock = threading.Lock()


def conn_cache():
    try:
        with open(CONN) as f:
            return json.load(f)
    except Exception:
        return {}


def save_conn(remote, ok, msg):
    with _conn_lock:
        c = conn_cache()
        c[remote] = {"ok": bool(ok), "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "msg": msg[:160]}
        _replace(CONN, json.dumps(c), 0o644)


def drop_conn(remote):
    with _conn_lock:
        c = conn_cache()
        if c.pop(remote, None) is not None:
            _replace(CONN, json.dumps(c), 0o644)


def clean_err(text):
    line = [l for l in (text or "").strip().splitlines() if l.strip()]
    msg = line[-1] if line else "Keine Antwort"
    for pat, txt in ((r"token.{0,20}expired|invalid_grant|unauthenticated|InvalidAuthenticationToken|fetch token|empty token|invalid token", "Anmeldung abgelaufen. Bitte neu verbinden."),
                     (r"key mismatch|knownhosts|host key", "Der Server meldet sich mit einem anderen Fingerabdruck als bei der Einrichtung. Aus Sicherheit wird nichts übertragen."),
                     (r"unable to authenticate|InvalidAccessKeyId|SignatureDoesNotMatch", "Benutzer, Passwort oder Schlüssel sind falsch."),
                     (r"NoSuchBucket", "Diesen Bucket gibt es nicht."),
                     (r"AccessDenied|permission denied|StatusCode: 403", "Der Zugang hat dort nicht die nötigen Rechte."),
                     (r"no space left|disk quota|QuotaExceeded|SSH_FX_NO_SPACE|SSH_FX_QUOTA", "Der Cloud-Speicher ist voll."),
                     (r"invalid_client|unauthorized_client", "Das App-Geheimnis ist ungültig oder abgelaufen (Einstellungen → Anbieter)."),
                     (r"quotaLimitReached|insufficientStorage|storageQuotaExceeded", "Der Cloud-Speicher ist voll."),
                     (r"no such host|connection refused|network is unreachable|i/o timeout|no route to host", "Keine Verbindung zum Anbieter.")):
        if re.search(pat, text or "", re.I):
            return txt
    msg = re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\s+(CRITICAL|ERROR|NOTICE|INFO)\s*:?\s*", "", msg.strip())
    msg = re.sub(r"(token|secret|client_secret|api_key)[\"']?\s*[:=]\s*[^\s,\"']+", r"\1=***", msg, flags=re.I)
    return msg[:160]


def space(a, base, wait=0):
    """Platz am Ziel: {total, used, free}. Gibt der Speicher keine Auskunft (S3) oder keine Grenze an (Jottacloud), zaehlt die eingetragene Groesse."""
    with alone(a["remote"], wait):
        r = run([RCLONE, "about", a["remote"] + ":", "--json", "--config", RCLONE_CONF, "--contimeout", "15s", "--timeout", "30s"], timeout=90)
        used = None
        if r.returncode == 0:
            j = json.loads(r.stdout)
            if a["type"] not in STORAGE or j.get("free") is not None:
                return {k: j.get(k) for k in ("total", "used", "free")}
            used = j.get("used")
        elif a["type"] not in STORAGE or not re.search(r"doesn't support about|not supported|failed to run|statvfs", r.stderr, re.I):
            raise ValueError(clean_err(r.stderr))
        if not a["limit_gb"].isdigit():
            return {"total": None, "used": used, "free": None}
        if used is None:
            s = run([RCLONE, "size", a["remote"] + ":" + base, "--json", "--config", RCLONE_CONF, "--contimeout", "15s"], timeout=600)
            if s.returncode and not re.search(r"not found|NoSuchKey|directory not found", s.stderr, re.I):
                raise ValueError(clean_err(s.stderr))
            used = json.loads(s.stdout)["bytes"] if s.returncode == 0 else 0
    total = int(a["limit_gb"]) * 10 ** 9
    return {"total": total, "used": used, "free": max(0, total - used)}


def test_remote(remote):
    if remote not in remotes():
        save_conn(remote, False, "Noch nicht verbunden")
        return False, "Noch nicht verbunden"
    try:
        a = next((x for x in accounts_from(read_conf()) if x["remote"] == remote), None)
        with alone(remote, 3):
            r = run([RCLONE, "lsd", remote + ":" + (a["root"] if a and a["type"] in STORAGE else ""), "--max-depth", "1", "--config", RCLONE_CONF, "--contimeout", "15s", "--timeout", "25s"], timeout=45)
        ok = r.returncode == 0
        msg = "Verbunden" if ok else clean_err(r.stderr)
    except subprocess.TimeoutExpired:
        ok, msg = False, "Zeitüberschreitung"
    except Busy:
        old = conn_cache().get(remote, {})
        return old.get("ok", True), old.get("msg", "Verbunden")  # gerade in Benutzung: die letzte Auskunft gilt weiter
    save_conn(remote, ok, msg)
    return ok, msg


# --- Konto anlegen oder neu verbinden ------------------------------------------------------------------

def norm_mail(m):
    """Gleiche Adresse trotz anderer Schreibweise erkennen (Google ignoriert Punkte und kennt googlemail.com)."""
    user, _, dom = m.strip().lower().partition("@")
    if dom in ("gmail.com", "googlemail.com"):
        return user.replace(".", "").partition("+")[0] + "@gmail.com"
    return user + "@" + dom


def _unique_names(email, accs):
    base = re.sub(r"[^A-Za-z0-9._@+-]+", "_", email)
    base = re.sub(r"^[^A-Za-z0-9]+", "", base)[:56] or "konto"
    have = remotes()
    for n in range(1, 50):
        r = base if n == 1 else "%s_%d" % (base, n)
        if r in have or any(slug(a["remote"]) == slug(r) for a in accs):
            continue
        try:
            return r, check_target("%s/%s" % (BACKUP_ROOT, r), accs)
        except ValueError:
            continue
    raise ValueError("Es ließ sich kein freier Name für dieses Konto bilden.")


def connect(info, token, client_id, client_secret, idx=None):
    """Konto anlegen (idx=None) oder neu verbinden.
    info: type (onedrive|onedrive-business|drive), email, bei OneDrive drive_id. Rueckgabe: (Kontonummer, neu angelegt?)"""
    typ, email = info["type"], str(info.get("email") or "").strip()
    if typ not in TYPES:
        raise ValueError("Unbekannter Kontotyp.")
    if not EMAIL_RE.match(email):
        raise ValueError("Der Anbieter hat keine E-Mail-Adresse zu diesem Konto geliefert.")
    if not (CLIENT_RE.match(client_id) and CLIENT_RE.match(client_secret)):
        raise ValueError("Client-ID oder Geheimnis der App ist ungültig.")
    drive_id = str(info.get("drive_id") or "")
    if RCLONE_TYPE[typ] == "onedrive" and not re.fullmatch(r"[A-Za-z0-9!_.-]{5,200}", drive_id):
        raise ValueError("Microsoft lieferte keine gültige Laufwerks-ID.")
    values = {"type": RCLONE_TYPE[typ], "client_id": client_id, "client_secret": client_secret}
    if typ == "drive":
        values["scope"] = "drive"
    else:
        values.update({"access_scopes": "Files.ReadWrite offline_access", "drive_id": drive_id, "drive_type": "business" if typ == "onedrive-business" else "personal"})
    values["token"] = json.dumps(token, separators=(",", ":"))

    with conf_lock():
        d = read_conf()
        accs = accounts_from(d)

        def same(a):
            # Laufwerks-ID ist eindeutig, die Adresse nicht (Zweitadressen eines Microsoft-Kontos)
            old = section(a["remote"]).get("drive_id", "")
            if drive_id and old:
                return old.lower() == drive_id.lower()
            return bool(a["onedrive_email"]) and norm_mail(a["onedrive_email"]) == norm_mail(email)
        cur = None
        if idx is not None:
            cur = next((a for a in accs if str(a["idx"]) == str(idx)), None)
            if cur is None or not REMOTE_RE.match(cur["remote"]):
                raise ValueError("Unbekanntes Konto.")
            if RCLONE_TYPE.get(cur["type"]) != RCLONE_TYPE[typ]:
                raise ValueError("Das ist ein anderer Anbieter als bei diesem Konto.")
            # ein noch nie verbundenes Konto ohne Adresse darf jedes Konto werden
            if not same(cur) and (cur["onedrive_email"] or cur["remote"] in remotes()):
                raise ValueError("Angemeldet wurde %s, dieser Eintrag gehört aber zu %s. Bitte mit dem richtigen Konto anmelden." % (email, cur["onedrive_email"] or cur["name"]))
        else:
            cur = next((a for a in accs if RCLONE_TYPE.get(a["type"]) == RCLONE_TYPE[typ] and same(a)), None)
        created = cur is None
        if created:
            if len(accs) >= MAX_ACCOUNTS:
                raise ValueError("Höchstens %d Konten." % MAX_ACCOUNTS)
            remote, target = _unique_names(email, accs)
            cur = {"idx": len(accs) + 1, "name": email[:60], "remote": remote, "target": target, "folders": ALL + "|", "email": "", "crypt": "0",
                   "onedrive_email": email, "type": typ, "role": "source"}
            accs.append(cur)
        else:
            cur["type"] = typ
            cur["onedrive_email"] = cur["onedrive_email"] or email
        write_section(cur["remote"], values)
        set_accounts(d, accs)
        write_conf(d)
        return cur["idx"], created
