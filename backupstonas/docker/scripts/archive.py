#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.2
# Beschreibung: Verschluesselte Archive (restic) fuer BackupsToNAS 2.0. Je Dienst ein eigenes Archiv, einzeln pruef- und wiederherstellbar.
#   Eingabe:
#     self [--if-older STUNDEN]   Pflicht: keine weitere Eingabe. Sichert die eigene Konfiguration (Konten, Zugaenge, Vault) in das Archiv "self".
#     status                      ohne Eingabe. JSON: je Archiv Stand, Groesse, Zahl der Staende, letzte gepruefte Rueckholung.
#     snapshots <Archiv>          Pflicht: Name des Archivs. JSON-Liste der Staende.
#     content <Stand|latest>     Pflicht: Stand der Eigensicherung. JSON: was darin steckt, in Klartext und ohne Geheimnisse (nur fest aufgezaehlte Felder).
#     restore <Archiv> <Stand|latest> <Zielordner>   Pflicht: leerer oder neuer Zielordner.
#     restore-self <Archiv-Ordner> <Zielordner>      Notfall auf einem neuen System: braucht nur den Ordner BackupsToNAS-Archiv und das Master-Passwort (stdin).
#   Ablauf in Kurzfassung:
#     Pruefung:      Name, freier Platz, Schluessel vorhanden (sonst wird er bei entsperrtem Vault erzeugt und dort hinterlegt).
#     Durchfuehrung: restic backup, danach Aufbewahrung (14 Tage, 8 Wochen, 12 Monate).
#     Ergebnis:      Rueckholung wird sofort geprueft (Dateien und Pruefsummen); erst dann gilt der Lauf als ok. Status in logs/archive_status.json.
#   Ziele: Archive liegen auf einem Target. In 2.0 gibt es LocalTarget (Ordner auf der NAS); das AddOn "Backup to Backup" ergaenzt weitere Klassen
#     mit denselben Methoden (url, env, free) und kopiert mit copy_to() - ohne Aenderung an den Quellen.
import fcntl, hashlib, io, json, os, re, secrets, shutil, stat, subprocess, sys, tarfile, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import imap_vault  # noqa: E402

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONFIG = os.path.join(DATA, "config")
LOGDIR = os.path.join(DATA, "logs")
STATUS = os.path.join(LOGDIR, "archive_status.json")
LOG = os.path.join(LOGDIR, "archive.log")
KEYS = os.path.join(CONFIG, "archive_keys.json")
ROOT = os.path.join(os.environ.get("BACKUP_ROOT", "/share/Backup"), "BackupsToNAS-Archiv")
RESTIC = os.environ.get("RESTIC_BIN", "/usr/local/bin/restic")
RUNLOCK = os.environ.get("ARCHIVE_RUNLOCK", "/tmp/archive.lock")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
KEEP = ["--keep-daily", "14", "--keep-weekly", "8", "--keep-monthly", "12"]
MIN_FREE = 1024 ** 3
# gehoert nicht in die Eigensicherung (Sperren, Zwischenstaende, Schluessel des laufenden Systems)
SKIP = re.compile(r"(\.lock$|^\.conf\.lock$|^\.tmp|\.tmp$|^\.backup\.conf\.|^setup_code$)")


class ArchiveError(Exception):
    pass


class NeedsLogin(ArchiveError):
    pass


class LocalTarget:
    """Ziel: Ordner auf der NAS (oder eine eingehaengte Platte)."""
    def __init__(self, root):
        self.root = root

    def url(self, name):
        return os.path.join(self.root, name)

    def env(self):
        return {}

    def free(self):
        os.makedirs(self.root, exist_ok=True)
        return shutil.disk_usage(self.root).free

    def exists(self, name):
        return os.path.exists(os.path.join(self.root, name, "config"))


def log(text):
    os.makedirs(LOGDIR, exist_ok=True)
    try:
        if os.path.getsize(LOG) > 1048576:
            lines = open(LOG, encoding="utf-8", errors="replace").readlines()[-2000:]
            open(LOG, "w", encoding="utf-8").writelines(lines)
    except OSError:
        pass
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))


def write_json(path, obj, mode):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_json(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# --- Schluessel ---------------------------------------------------------------------------------------

def repo_key(name, create=False):
    """Schluessel eines Archivs. Liegt fuer naechtliche Laeufe in config/archive_keys.json (600) und verschluesselt im Vault (fuer den Notfall)."""
    keys = read_json(KEYS)
    k = keys.get(name)
    if k:
        return k
    secret = "archiv:" + name
    try:
        k = imap_vault.get_secret(secret)
        if not k:
            if not create:
                raise ArchiveError("Fuer das Archiv %s gibt es keinen Schluessel." % name)
            k = secrets.token_urlsafe(48)
            # zuerst in den Vault, damit nie ein Archiv ohne wiederherstellbaren Schluessel entsteht
            imap_vault.put_secret(secret, k)
    except imap_vault.VaultError as e:
        if isinstance(e, imap_vault.VaultLocked) or not os.path.exists(imap_vault.VAULT):
            raise NeedsLogin("Wartet auf die erste Anmeldung im Dashboard (Master-Passwort).")
        raise ArchiveError(str(e))
    keys[name] = k
    write_json(KEYS, keys, 0o600)
    return k


# --- restic -------------------------------------------------------------------------------------------

REASONS = ((r"wrong password|no key found", "Schluessel passt nicht zum Archiv."),
           (r"no space left|disk full", "Zielspeicher voll."),
           (r"ciphertext|corrupt|hash mismatch|invalid data|unexpected EOF|pack .* not", "Archiv beschaedigt - bitte melden, nichts loeschen."),
           (r"already locked", "Archiv ist durch einen anderen Lauf gesperrt."),
           (r"permission denied", "Zugriff auf den Archiv-Ordner verweigert."),
           (r"read-only file system", "Zielspeicher ist schreibgeschuetzt."),
           (r"does not exist|unable to open config", "Archiv nicht gefunden."))


def reason(text, code):
    for pat, msg in REASONS:
        if re.search(pat, text, re.I):
            return msg
    return "restic-Fehler (Code %d)." % code


def restic(target, name, key, args, timeout=6 * 3600, ok=(0,), cwd=None, env_extra=None, binary=False):
    """restic ohne Geheimnisse in der Befehlszeile (Schluessel per Umgebung des Kindprozesses)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("RESTIC_")}
    env.update(target.env())
    env.update({"RESTIC_REPOSITORY": target.url(name), "RESTIC_PASSWORD": key, "RESTIC_CACHE_DIR": os.path.join(DATA, "cache", "restic"),
                "RESTIC_PROGRESS_FPS": "0.1"})
    env.update(env_extra or {})
    try:
        r = subprocess.run([RESTIC] + args, capture_output=True, env=env, timeout=timeout, stdin=subprocess.DEVNULL, cwd=cwd)
    except FileNotFoundError:
        raise ArchiveError("restic fehlt im Container (Image 2.0 noetig).")
    except subprocess.TimeoutExpired:
        raise ArchiveError("Zeitueberschreitung.")
    if r.returncode not in ok:
        err = r.stderr.decode("utf-8", "replace")
        log("restic %s %s: Code %d %s" % (args[0], name, r.returncode, " ".join(err.split())[-400:]))
        raise ArchiveError(reason(err, r.returncode))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def open_repo(target, name):
    if not NAME_RE.match(name):
        raise ArchiveError("Ungueltiger Archivname.")
    if target.free() < MIN_FREE:
        raise ArchiveError("Zielspeicher fast voll (weniger als 1 GB frei).")
    if target.exists(name):
        return repo_key(name)
    key = repo_key(name, create=True)
    restic(target, name, key, ["init"], 300)
    log("Archiv %s angelegt." % name)
    return key


def snapshots(target, name, key):
    out = json.loads(restic(target, name, key, ["snapshots", "--json", "--no-lock"], 600) or "[]") or []
    return [{"id": s["short_id"], "time": s["time"][:19].replace("T", " "), "tags": s.get("tags") or []} for s in out]


def copy_to(source, dest, name, key, dest_key):
    """Alle Staende eines Archivs auf ein weiteres Ziel kopieren (Grundlage fuer "Backup to Backup")."""
    if not dest.exists(name):
        restic(dest, name, dest_key, ["init", "--from-repo", source.url(name), "--copy-chunker-params"], 300,
               env_extra={"RESTIC_FROM_PASSWORD": key})
    restic(dest, name, dest_key, ["copy", "--from-repo", source.url(name)], env_extra={"RESTIC_FROM_PASSWORD": key})


# --- Sichern und Rueckholung pruefen ----------------------------------------------------------------------

def tree(path):
    """Relative Pfade aller Dateien mit Pruefsumme und Rechten."""
    res = {}
    for dp, _, files in os.walk(path):
        for f in files:
            p = os.path.join(dp, f)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for block in iter(lambda: fh.read(1048576), b""):
                    h.update(block)
            res[os.path.relpath(p, path)] = (h.hexdigest(), stat.S_IMODE(os.stat(p).st_mode))
    return res


def backup_dir(target, name, folder):
    """Ordner sichern, sofort in einen Temp-Ordner zurueckholen und vergleichen. Gibt Kennzahlen zurueck."""
    key = open_repo(target, name)
    # Es laeuft immer nur eine Sicherung (RUNLOCK). Uebrige Sperren stammen von abgebrochenen Laeufen. Ohne --remove-all haelt restic sie bis zu 30 Minuten
    # fuer gueltig, wenn nach einem Neustart ein anderer Prozess dieselbe Nummer hat
    restic(target, name, key, ["unlock", "--remove-all"], 300)
    out = restic(target, name, key, ["backup", "--json", "--host", "backupstonas", "--tag", name, "."], cwd=folder)
    summary = {}
    for line in out.splitlines():
        try:
            j = json.loads(line)
            if j.get("message_type") == "summary":
                summary = j
        except ValueError:
            pass
    sid = summary.get("snapshot_id", "")
    if not sid:
        raise ArchiveError("Kein Stand angelegt.")
    want = tree(folder)
    with tempfile.TemporaryDirectory(prefix="btn-verify-", dir=os.path.dirname(folder)) as tmp:
        restic(target, name, key, ["restore", sid, "--target", tmp], 3600)
        if tree(tmp) != want or not want:
            raise ArchiveError("Rueckholtest fehlgeschlagen: Inhalt weicht ab.")
    restic(target, name, key, ["forget", "--host", "backupstonas", "--tag", name, "--group-by", "host,tags", "--prune"] + KEEP, 3600)
    restic(target, name, key, ["check"], 3600)
    return {"files": len(want), "snapshots": len(snapshots(target, name, key))}


def dir_size(path):
    total = 0
    for dp, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return total


def record(name, **kw):
    s = read_json(STATUS)
    e = s.setdefault("archives", {}).setdefault(name, {})
    e.update(kw)
    write_json(STATUS, s, 0o644)


def run_self(older=None):
    """Eigensicherung: alles unter config/ (Konten, Zugaenge, Vault). Der Notfallschluessel liegt als verschluesselte Vault-Kopie neben den Archiven."""
    lock = open(RUNLOCK, "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Laeuft bereits.")
        return 3
    prev = read_json(STATUS).get("archives", {}).get("self", {})
    if older is not None and prev.get("status") == "ok":
        try:
            if time.time() - time.mktime(time.strptime(prev["last_run"], "%Y-%m-%d %H:%M:%S")) < older * 3600:
                return 0
        except (KeyError, ValueError):
            pass
    t0, target = time.time(), LocalTarget(ROOT)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    # Zwischenkopie im RAM (/dev/shm): Zugangsdaten landen nie unverschluesselt auf der Backup-Freigabe
    shm = "/dev/shm" if os.path.isdir("/dev/shm") else None
    try:
        with tempfile.TemporaryDirectory(prefix="btn-self-", dir=shm) as tmp:
            stage = os.path.join(tmp, "config")
            open_repo(target, "self")  # erzeugt bei Bedarf den Schluessel, bevor der Vault kopiert wird
            shutil.copytree(CONFIG, stage, ignore=lambda d, names: [n for n in names if SKIP.search(n)], symlinks=True)
            info = backup_dir(target, "self", stage)
            # Kopie des (verschluesselten) Vaults neben die Archive: damit genuegt im Notfall das Master-Passwort
            shutil.copy2(os.path.join(stage, "imap_vault.json"), os.path.join(ROOT, ".vault.json.tmp"))
            os.chmod(os.path.join(ROOT, ".vault.json.tmp"), 0o600)
            os.replace(os.path.join(ROOT, ".vault.json.tmp"), os.path.join(ROOT, "vault.json"))
        record("self", status="ok", message="Rückholung geprüft (%d Dateien)" % info["files"], last_run=now, verified=now,
               snapshots=info["snapshots"], bytes=dir_size(target.url("self")), duration_sec=int(time.time() - t0))
        log("Eigensicherung ok: %d Dateien, %d Staende." % (info["files"], info["snapshots"]))
        return 0
    except NeedsLogin as e:
        record("self", status="waiting", message=str(e), last_run=now)
        return 4
    except (ArchiveError, OSError) as e:
        msg = str(e) if isinstance(e, ArchiveError) else "Dateifehler: " + (e.strerror or e.__class__.__name__)
        record("self", status="error", message=msg, last_run=now, duration_sec=int(time.time() - t0))
        log("Eigensicherung FEHLER: " + msg)
        return 1


# --- Inhalt der Eigensicherung ansehen (ohne Geheimnisse) ----------------------------------------------------

def overview(files):
    """Was steckt in einer Konfiguration? files: Name -> Inhalt (bytes). Ausgegeben werden nur die hier aufgezaehlten Felder,
    unbekannte Schluessel nie. Von Zugaengen wird nur gemeldet, dass es sie gibt."""
    import cloud_accounts
    import imap_backup
    text = lambda n: files.get(n, b"").decode("utf-8", "replace")
    d = {}
    for line in text("backup.conf").splitlines():
        k, sep, v = line.strip().partition("=")
        if sep and not k.startswith("#"):
            d[k.strip()] = v.strip().strip('"')
    try:
        vault = json.loads(text("imap_vault.json") or "{}")
    except ValueError:
        vault = {}
    linked, cur = set(), None
    for line in text("rclone.conf").splitlines():
        m = re.fullmatch(r"\s*\[(.+)\]\s*", line)
        if m:
            cur = m.group(1)
        elif re.match(r"\s*(token|pass|secret_access_key)\s*=\s*\S", line):
            linked.add(cur)
    tokens = {l.split("=", 1)[0].strip() for l in text("git.env").splitlines() if re.match(r"\s*GIT_TOKEN[A-Z0-9_]*\s*=\s*\"?[^\"\s]", l)}
    accs = [{"name": a["onedrive_email"] or a["name"], "type": a["type"], "all": a["all"], "folders": [] if a["all"] else a["folder_list"], "role": a["role"],
             "linked": a["remote"] in linked} for a in (cloud_accounts.accounts_from(d) if d.get("ACCOUNT_COUNT") else []) if a["remote"]]
    boxes = [{"address": a["address"], "enabled": a["enabled"], "password": a["id"] in (vault.get("entries") or {})} for a in imap_backup.accounts(d)]
    repos = []
    for e in d.get("GIT_REPOS", "").split():
        n, _, u = e.partition("|")
        repos.append({"name": n, "url": re.sub(r"//[^/@]*@", "//", u), "token": bool({"GIT_TOKEN", "GIT_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", n.upper())} & tokens)})
    # feste Kennungen fuer den Vergleich zweier Staende (die angezeigte Adresse eines Kontos kann sich aendern)
    ids = {"c" + a["remote"]: "Cloud-Konto " + (a["onedrive_email"] or a["name"]) for a in (cloud_accounts.accounts_from(d) if d.get("ACCOUNT_COUNT") else []) if a["remote"]}
    ids.update({"m" + b["address"].lower(): "Postfach " + b["address"] for b in boxes})
    ids.update({"r" + r["name"]: "Repository " + r["name"] for r in repos})
    return {"ids": ids, "accounts": accs, "mailboxes": boxes, "repos": repos,
            "schedule": {"cloud_time": d.get("BACKUP_TIME", ""), "cloud_days": d.get("BACKUP_DAYS", ""), "git_time": d.get("GIT_BACKUP_TIME", ""), "git_days": d.get("GIT_BACKUP_DAYS", "")},
            "report": {"to": d.get("ADMIN_EMAIL", ""), "server": d.get("SMTP_HOST", ""), "password": bool(d.get("SMTP_PASS"))},
            "vault": bool(vault.get("check"))}


def describe_self(sid):
    """Inhalt eines Stands der Eigensicherung. Der Stand wird nur im Arbeitsspeicher gelesen, es entsteht keine Datei."""
    if not re.fullmatch(r"latest|[0-9a-f]{8,64}", sid):
        raise ArchiveError("Ungueltiger Stand.")
    target = LocalTarget(ROOT)
    if not target.exists("self"):
        raise ArchiveError("Es gibt noch keinen Stand.")
    raw = restic(target, "self", repo_key("self"), ["dump", "--no-lock", "--archive", "tar", sid, "/"], 120, binary=True)
    files, listing = {}, []
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:
        for m in t.getmembers():
            if m.isfile():
                n = m.name.lstrip("./")
                listing.append({"name": n, "bytes": m.size})
                files[n] = t.extractfile(m).read()
    then = overview(files)
    now_files = {}
    for n in ("backup.conf", "rclone.conf", "imap_vault.json", "git.env"):
        try:
            with open(os.path.join(CONFIG, n), "rb") as f:
                now_files[n] = f.read()
        except OSError:
            pass
    now = overview(now_files)
    old, new = then.pop("ids"), now.pop("ids")
    return dict(then, files=sorted(listing, key=lambda x: x["name"]), only_then=sorted(v for k, v in old.items() if k not in new),
                only_now=sorted(v for k, v in new.items() if k not in old))


def restore(target, name, key, sid, dest):
    if not re.fullmatch(r"latest|[0-9a-f]{8,64}", sid):
        raise ArchiveError("Ungueltiger Stand.")
    if os.path.exists(dest) and os.listdir(dest):
        raise ArchiveError("Zielordner ist nicht leer - es wird nichts ueberschrieben.")
    os.makedirs(dest, exist_ok=True)
    restic(target, name, key, ["restore", sid, "--target", dest])
    return len(tree(dest))


def forget_jotta(path):
    """Die alte Jottacloud-Anmeldung auf einem zweiten System zu benutzen, wuerde auch die der laufenden NAS sperren (z. B. bei einer Notfall-Uebung).
    Darum wird sie hier entfernt: Im Dashboard mit einem neuen Token "Neu verbinden"."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return
    out = []
    for part in re.split(r"(?m)^(?=\s*\[)", text):
        if re.search(r"(?m)^\s*type\s*=\s*jottacloud\s*$", part):
            part = re.sub(r"(?m)^\s*token\s*=.*\n?", "", part)
        out.append(part)
    if "".join(out) != text:
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(out))


def main(argv):
    os.umask(0o077)
    a = argv[1:]
    try:
        if a[:1] == ["self"] and len(a) in (1, 3):
            older = float(a[2]) if len(a) == 3 and a[1] == "--if-older" else None
            return run_self(older)
        if a == ["status"]:
            print(json.dumps(read_json(STATUS), ensure_ascii=False))
            return 0
        if a[:1] == ["snapshots"] and len(a) == 2 and NAME_RE.match(a[1]):
            print(json.dumps(snapshots(LocalTarget(ROOT), a[1], repo_key(a[1]))))
            return 0
        if a[:1] == ["content"] and len(a) == 2:
            print(json.dumps(describe_self(a[1]), ensure_ascii=False))
            return 0
        if a[:1] == ["restore"] and len(a) == 4 and NAME_RE.match(a[1]):
            n = restore(LocalTarget(ROOT), a[1], repo_key(a[1]), a[2], a[3])
            print("OK: %d Dateien nach %s zurueckgeholt." % (n, a[3]))
            return 0
        if a[:1] == ["restore-self"] and len(a) == 3:
            pw = imap_vault._read_secret("Master-Passwort")
            key = imap_vault.secret_from_copy(os.path.join(a[1], "vault.json"), pw, "archiv:self")
            if not key:
                raise ArchiveError("Die Vault-Kopie enthaelt keinen Schluessel fuer die Eigensicherung.")
            n = restore(LocalTarget(a[1]), "self", key, "latest", a[2])
            forget_jotta(os.path.join(a[2], "rclone.conf"))
            print("OK: %d Dateien der BackupsToNAS-Konfiguration nach %s zurueckgeholt." % (n, a[2]))
            return 0
    except (ArchiveError, imap_vault.VaultError) as e:
        print("FEHLER: " + str(e), file=sys.stderr)
        return 1
    print("Aufruf: archive.py self [--if-older STUNDEN] | status | snapshots <Archiv> | content <Stand> | restore <Archiv> <Stand|latest> <Ziel> | restore-self <Archiv-Ordner> <Ziel>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
