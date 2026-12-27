#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.2
# Beschreibung: Freigaben der NAS auslesen und messen (nur lesend) und die Auswahl der Ordner verwalten, die ausser Haus kopiert werden sollen.
#   Eingabe:
#     scan [--if-older STUNDEN]   Optional. Misst alle Freigaben. Mit --if-older nur Freigaben, deren letzte Messung aelter ist
#                                 (und nur, wenn schon einmal gemessen wurde).
#     measure                     ohne Eingabe. Misst nur gewaehlte Ordner, deren Groesse noch fehlt.
#   Dienstbenutzer: Alles unter /nas wird nur unter der Kennung eines eigenen QTS-Benutzers gelesen (NAS_UID, NAS_GIDS, gesetzt von nas-rebuild.sh).
#     Er darf lesen, sonst nichts, und meldet sich nirgends an; ein Passwort braucht das Programm nicht. Ohne diesen Benutzer oder mit
#     Administratorrechten bleibt die Funktion aus. Der Leser laeuft als eigener Prozess und bekommt weder Zugaenge noch Einstellungen uebergeben.
#     Ab 1.1 liest er auch fuer cloud_copy.py: Pruefsummen zum Vergleich (_sha) und das Alter fremder Sicherungen (_watch).
#     prepare                     ohne Eingabe. Beim Start des Containers: macht den Weg fuer den Dienstbenutzer frei (siehe unten).
#     selftest                    ohne Eingabe. Oeffnet als Dienstbenutzer jede Freigabe einmal (nutzt nas-rebuild.sh vor dem Austausch).
#     rights                      ohne Eingabe. Zeigt die Zugriffsregeln im Container (Fehlersuche).
#   QNAP vererbt die ACLs des Docker-Laufwerks in jeden Container. Sie koennen die Gruppe des Dienstbenutzers aussperren, obwohl die normalen Rechte stimmen.
#     Deshalb startet der Leser als root, laedt seine Module und gibt dann alle Rechte endgueltig ab (drop), bevor er seinen Auftrag liest.
#     restic liegt fuer ihn unter /leser. Regeln werden nur an Ordnern des Containers entfernt, nie an Freigaben.
#   Ablauf in Kurzfassung:
#     Pruefung:      Freigaben liegen als /nas/<Name> im Container (nas-rebuild.sh bindet sie nur lesend ein). Es laeuft immer nur eine Messung.
#     Durchfuehrung: Groesse, Anzahl und neueste Aenderung je Ordner bis zwei Ebenen unter der Freigabe, dazu alle gewaehlten Ordner.
#                    Hardlinks zaehlen je Ordner einmal, Verknuepfungen werden nicht verfolgt, Systemordner (Snapshots, Papierkorb) nie betreten.
#     Ergebnis:      logs/nas_tree.json (nur Ordnernamen, nie Dateinamen), Zwischenstand alle paar Sekunden. Abgebrochene Messungen setzen je Freigabe fort.
import calendar, errno, fcntl, hashlib, json, os, re, shutil, stat, struct, subprocess, sys, tempfile, time
import _strptime  # noqa: F401  von time.strptime sonst erst beim Aufruf geladen, nach drop() sind die Programmordner aber gesperrt

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
NAS = os.environ.get("NAS_ROOT", "/nas")
LISTE = os.environ.get("NAS_LISTE", "/nas-liste")
LESER = "/leser"  # hier liegt restic fuer den Dienstbenutzer (nas-rebuild.sh: Bereich im Arbeitsspeicher, sonst Ordner im Container)
NOW = time.time()
TREE = os.path.join(DATA, "logs", "nas_tree.json")
SELECTION = os.path.join(DATA, "config", "nas_auswahl.json")
RUNLOCK = os.environ.get("NAS_RUNLOCK", "/tmp/nas-scan.lock")
OWN = "Backup/BackupsToNAS-Archiv"  # eigener, absichtlich gesperrter Ordner (Rechte 700): Groesse kommt vom Programm selbst
OWN_PATH = os.path.join(os.environ.get("BACKUP_ROOT", "/share/Backup"), "BackupsToNAS-Archiv")
DEPTH = 2          # Ebenen unter der Freigabe
MAX_LIST = 3000
MAX_SELECT = 500
# Systemordner von QTS: Snapshots und Papierkorb enthalten dieselben Dateien noch einmal
SKIP = {"@recently-snapshot", "@recycle", "#recycle", "@eadir", "@tmp", ".@__thumb", ".@upload_cache", ".streams", ".snapshot", "@transcode"}

# Einordnung haeufiger Ordner: (Muster auf den Pfad in Kleinbuchstaben, Art, Text). Der erste Treffer gilt, tiefer liegende Ordner erben nichts.
HINTS = (
    (r"daten$", "good", "Empfohlen: Dokumente, nur auf der NAS vorhanden"),
    (r"backup/imap$", "good", "Empfohlen: gesicherte E-Mails"),
    (r"backup/repo-backups$", "good", "Empfohlen: Git mit allen Versionen"),
    (r"backup/backupstonas-archiv$", "good", "Empfohlen: Einstellungen und Zugänge von BackupsToNAS, verschlüsselt"),
    (r"multimedia$", "used", "Fotos, Videos, Musik. Grundlage für Immich und Nextcloud, am besten ganz lassen"),
    (r"multimedia/immich$", "used", "Ordner von Immich, vor allem Vorschaubilder"),
    (r"multimedia/bilder1?$", "used", "Fotos, benutzt von Immich oder Nextcloud"),
    (r"backup/pbs-datastore$", "used", "Proxmox-Sicherungen, enthält die Datenbanken der Dienste, die dort gesichert werden"),
    (r"backup$", "check", "Enthält viele Sicherungen, bitte einzelne Ordner darin wählen"),
    (r"backup/backupstonas-versionen$", "again", "Datumsstände der Cloud-Konten, nicht nötig"),
    (r"backup/(dump|job .*)$", "again", "Wiederherstellbar: Sicherung ganzer Systeme"),
    (r"(nas-storage|ssd-store)$", "again", "Festplatten laufender Systeme. Im Betrieb kopiert sind sie unbrauchbar, das übernimmt die Proxmox-Sicherung"),
    (r"(iso|software)$", "check", "Bitte prüfen: meist neu herunterladbar"),
    (r"backup/(temp|_archiv)$", "check", "Bitte prüfen: alter Bestand"),
)


def write_json(path, obj, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def clean(name):
    """Name ist gueltiges UTF-8 ohne Steuerzeichen (sonst nicht auswaehlbar)."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(ord(c) < 32 or ord(c) == 127 for c in name)


def skipped(name):
    return name.lower() in SKIP


def shares():
    try:
        with os.scandir(NAS) as it:
            return sorted((e.name for e in it if e.is_dir(follow_symlinks=False) and clean(e.name) and not skipped(e.name)), key=str.lower)
    except OSError:
        return []


def locked_in(tree, rel):
    """Gesperrte Ordner und Ordner mit gesperrten Dateien unterhalb von rel (aus der letzten Messung)."""
    x = tree.get("locked", {}).get(rel.split("/")[0]) or {}
    inside = lambda r: r == rel or r.startswith(rel + "/")
    return {"dirs": sorted(r for r in x.get("dirs", []) if inside(r)), "files": sorted([r, n] for r, n in x.get("files", {}).items() if inside(r)),
            "other": sorted(k.rsplit("|", 1) + [n] for k, n in x.get("other", {}).items() if inside(k.rsplit("|", 1)[0]))}


def valid(rel):
    """Relativer Pfad unterhalb einer Freigabe, ohne Ausbruch und ohne Systemordner. Der Ordner muss nicht mehr existieren."""
    if not isinstance(rel, str) or not rel or len(rel) > 1000 or not clean(rel):
        return False
    parts = rel.split("/")
    return all(p not in ("", ".", "..") and not skipped(p) for p in parts) and parts[0] in shares()


def hint(rel):
    for pat, kind, text in HINTS:
        if re.match(pat, rel.lower()):
            return {"kind": kind, "text": text}
    return None


# --- Dienstbenutzer ---------------------------------------------------------------------------------------

def reader_ids():
    """(uid, gid, weitere Gruppen) des Dienstbenutzers oder None. Kennung 0 (root) und Gruppe 0 (administrators in QTS) werden nie akzeptiert."""
    try:
        uid = int(os.environ.get("NAS_UID", ""))
        gids = [int(x) for x in os.environ.get("NAS_GIDS", "").split(",")]
    except ValueError:
        return None
    if uid <= 0 or not gids or min(gids) <= 0:
        return None
    return uid, gids[0], gids


def switch_error(e):
    """Der Wechsel auf den Dienstbenutzer ist gescheitert: Ursache in einem Satz."""
    if isinstance(e, OSError) and e.errno == errno.EPERM:
        return "Docker verbietet dem Container den Wechsel auf den Dienstbenutzer (Recht SETUID fehlt). Bitte neu einspielen."
    return "Der Dienstbenutzer kommt im Container nicht an seine Programme (Rechte im Container). Bitte neu einspielen."


def reader(args, job=None, low=False):
    """Diesen Leser als Dienstbenutzer starten. Er bekommt eine leere Umgebung und nur den Auftrag."""
    ids = reader_ids()
    if ids is None:
        raise ValueError("Der Dienstbenutzer zum Lesen der NAS fehlt.")
    cmd = [x for tool in (["ionice", "-c3"], ["nice", "-n", "19"]) if low and shutil.which(tool[0]) for x in tool]
    try:
        p = subprocess.Popen(cmd + [sys.executable, "-B", os.path.abspath(__file__)] + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             cwd="/", text=True, encoding="utf-8", umask=0o077,
                             env={"NAS_UID": str(ids[0]), "NAS_GIDS": ",".join(map(str, ids[2])), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "NAS_ROOT": NAS, "TZ": os.environ.get("TZ", "Europe/Berlin")})
    except OSError as e:
        raise ValueError(switch_error(e))
    try:
        p.stdin.write(json.dumps(job or {}))
        p.stdin.close()
    except OSError:
        pass  # Leser konnte nicht starten: der Rueckgabewert sagt es
    return p


def ask(args, job=None):
    p = reader(args, job)
    try:
        # der Leser antwortet mit genau einer Zeile
        out = p.stdout.read()
    finally:
        p.stdout.close()
        p.wait(60)
    if p.returncode != 0:
        raise ValueError("Die NAS lässt sich gerade nicht lesen.")
    r = json.loads(out)
    if "error" in r:
        raise ValueError(r["error"])
    return r


def list_dir(rel):
    """Inhalt eines Ordners. rel="" = alle Freigaben."""
    if rel == "":
        return {"dirs": [{"name": s, "rel": s, "ok": True} for s in shares()], "files": 0, "files_bytes": 0, "truncated": False}
    if not valid(rel):
        raise ValueError("Ordner nicht gefunden.")
    return ask(["_list"], {"rel": rel})


def existing(rels):
    """Welche dieser Ordner gibt es (fuer den Dienstbenutzer sichtbar)?"""
    rels = [r for r in rels if valid(r)]
    return set(ask(["_exists"], {"rels": rels})["found"]) if rels else set()


# --- ab hier laeuft der Leser (nur als Dienstbenutzer) --------------------------------------------------

def full(rel):
    """Absoluter Pfad oder None. Verknuepfungen im Pfad duerfen nicht aus der Freigabe hinausfuehren."""
    if not valid(rel):
        return None
    p = os.path.join(NAS, rel)
    root = os.path.realpath(os.path.join(NAS, rel.split("/")[0]))
    rp = os.path.realpath(p)
    return p if (rp == root or rp.startswith(root + os.sep)) and os.path.isdir(p) else None


def read_dir(rel):
    """Inhalt eines Ordners: Unterordner und eine Summe der losen Dateien."""
    p = full(rel)
    if p is None:
        raise ValueError("Ordner nicht gefunden.")
    dirs, n, size, seen = [], 0, 0, 0
    try:
        with os.scandir(p) as it:
            for e in it:
                seen += 1
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if not skipped(e.name) and len(dirs) <= MAX_LIST:
                        good = clean(e.name)
                        dirs.append({"name": e.name if good else e.name.encode("utf-8", "replace").decode("utf-8"), "rel": rel + "/" + e.name if good else "", "ok": good})
                elif seen <= 50000:
                    try:
                        size += e.stat(follow_symlinks=False).st_size
                        n += 1
                    except OSError:
                        pass
    except PermissionError:
        raise ValueError("Dieser Ordner ist nicht lesbar.")
    except OSError:
        raise ValueError("Der Ordner lässt sich gerade nicht öffnen.")
    dirs.sort(key=lambda d: d["name"].lower())
    return {"dirs": dirs[:MAX_LIST], "files": n, "files_bytes": size, "truncated": len(dirs) > MAX_LIST or seen > 50000}


# --- Auswahl ------------------------------------------------------------------------------------------
# Regel: Fuer einen Ordner gilt der naechste Eintrag nach oben (include oder exclude), ohne Eintrag ist er nicht gewaehlt.

def selected(rel, inc, exc):
    while rel:
        if rel in inc:
            return True
        if rel in exc:
            return False
        rel = rel.rpartition("/")[0]
    return False


def normalize(inc, exc):
    """Ueberfluessige Eintraege entfernen: gewaehlt in schon Gewaehltem, abgewaehlt in nicht Gewaehltem."""
    inc, exc = set(inc), set(exc) - set(inc)
    for r in sorted(inc | exc, key=lambda x: x.count("/")):
        up = r.rpartition("/")[0]
        if r in inc and selected(up, inc, exc):
            inc.discard(r)
        elif r in exc and not selected(up, inc, exc):
            exc.discard(r)
    return sorted(inc, key=str.lower), sorted(exc, key=str.lower)


def load_selection():
    s = read_json(SELECTION)
    return {"include": [x for x in s.get("include", []) if isinstance(x, str)], "exclude": [x for x in s.get("exclude", []) if isinstance(x, str)],
            "account": s.get("account", ""), "saved": s.get("saved", "")}


def save_selection(inc, exc, account):
    if len(inc) + len(exc) > MAX_SELECT:
        raise ValueError("Höchstens %d Einträge. Bitte lieber ganze Ordner wählen." % MAX_SELECT)
    old = load_selection()
    known = set(old["include"]) | set(old["exclude"])
    found = existing([r for r in list(inc) + list(exc) if r not in known])
    for r in list(inc) + list(exc):
        # ein schon gewaehlter, inzwischen verschwundener Ordner darf stehen bleiben (er kann wiederkommen)
        if not valid(r) or (r not in found and r not in known):
            raise ValueError("Ordner nicht gefunden: %s" % (r[:120] if isinstance(r, str) and clean(r) else "?"))
    inc, exc = normalize(inc, exc)
    s = {"include": inc, "exclude": exc, "account": account, "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
    write_json(SELECTION, s, 0o600)
    return s


def summary(sel=None, tree=None):
    """Summe der Auswahl aus den Messwerten; unmeasured = Eintraege ohne Messwert, missing = nicht mehr vorhandene Ordner."""
    sel, nodes = sel or load_selection(), (tree or read_json(TREE)).get("nodes", {})
    total = files = 0
    unmeasured = []
    for sign, items in ((1, sel["include"]), (-1, sel["exclude"])):
        for r in items:
            n = nodes.get(r)
            if n is None:
                unmeasured.append(r)
            else:
                total += sign * n["bytes"]
                files += sign * n["files"]
    return {"bytes": max(0, total), "files": max(0, files), "unmeasured": unmeasured, "missing": sorted(set(sel["include"]) - existing(sel["include"])) if reader_ids() else [],
            "warn": [r for r in sel["exclude"] if r.split("/")[0].lower() == "multimedia"] + [r for r in sel["include"] if r.lower().startswith("multimedia/")]}


# --- Messen -------------------------------------------------------------------------------------------

class Acc:
    """Zaehler eines Ordners. Hardlinks werden je Ordner nur einmal gezaehlt."""
    __slots__ = ("rel", "bytes", "files", "mtime", "errors", "links")

    def __init__(self, rel):
        self.rel, self.bytes, self.files, self.mtime, self.errors, self.links = rel, 0, 0, 0, 0, set()

    def add(self, st):
        if st.st_nlink > 1:
            if st.st_ino in self.links:
                return
            self.links.add(st.st_ino)
        self.bytes += st.st_size
        self.files += 1
        if self.mtime < st.st_mtime < NOW + 86400:  # Dateien mit Datum in der Zukunft zaehlen fuer das Alter nicht
            self.mtime = st.st_mtime


def measure(start, want, done, tick=lambda: None, locked=lambda rel, what: None):
    """Ordner start messen. want(rel) sagt, welche Unterordner einen eigenen Zaehler bekommen; done(Acc) wird je fertigem Zaehler gerufen.
    locked(rel, was) meldet, was nicht lesbar ist: "dir" gesperrter Ordner, "file" gesperrte Datei in rel, sonst die Kennung des Fehlers (z. B. EIO)."""
    top = os.path.join(NAS, start)
    dev = os.lstat(top).st_dev
    first = Acc(start)
    stack = [(None, first, ()), (start, None, (first,))]  # (Ordner, -, aktive Zaehler) oder (None, fertiger Zaehler, -)
    while stack:
        rel, fin, accs = stack.pop()
        if fin is not None:
            done(fin)
            fin.links = set()
            continue
        tick()
        try:
            with os.scandir(os.path.join(NAS, rel)) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            if skipped(e.name) or st.st_dev != dev:
                                continue
                            sub = rel + "/" + e.name
                            if clean(e.name) and want(sub):
                                a = Acc(sub)
                                stack.append((None, a, ()))
                                stack.append((sub, None, accs + (a,)))
                            else:
                                stack.append((sub, None, accs))
                        elif e.is_file(follow_symlinks=False):
                            for a in accs:
                                a.add(st)
                            if not os.access(e.path, os.R_OK):
                                locked(rel, "file")
                                for a in accs:
                                    a.errors += 1
                    except OSError as x:
                        # Ordner laesst sich auflisten, aber nicht betreten: wie gesperrte Dateien behandeln
                        locked(rel, "file" if x.errno in (errno.EACCES, errno.EPERM) else errno.errorcode.get(x.errno, "?"))
                        for a in accs:
                            a.errors += 1
        except OSError as x:
            locked(rel, "dir" if x.errno in (errno.EACCES, errno.EPERM) else errno.errorcode.get(x.errno, "?"))
            for a in accs:
                a.errors += 1


def own_folder(nodes):
    """Den eigenen Archiv-Ordner kann der Dienstbenutzer nicht oeffnen. Seine Groesse misst das Programm ueber den eigenen Zugang."""
    old, share = nodes.get(OWN), nodes.get(OWN.split("/")[0])
    if not old or not share or not old["errors"] or not os.path.isdir(OWN_PATH):
        return
    size = files = newest = 0
    for dp, _, fs in os.walk(OWN_PATH):
        for f in fs:
            try:
                st = os.lstat(os.path.join(dp, f))
            except OSError:
                continue
            size, files, newest = size + st.st_size, files + 1, max(newest, int(st.st_mtime))
    share.update(bytes=share["bytes"] - old["bytes"] + size, files=share["files"] - old["files"] + files, errors=max(0, share["errors"] - old["errors"]))
    nodes[OWN] = {"bytes": size, "files": files, "mtime": newest, "errors": 0}


def running():
    try:
        with open(RUNLOCK, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True


def age_hours(stamp):
    try:
        return (time.time() - time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))) / 3600
    except (TypeError, ValueError):
        return 1e9


def run(mode, older=None):
    lock = open(RUNLOCK, "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Laeuft bereits.")
        return 3
    if reader_ids() is None:
        return 0
    tree = read_json(TREE)
    nodes, dates = tree.setdefault("nodes", {}), tree.setdefault("shares", {})
    if older is not None and not dates:
        return 0  # noch nie benutzt: nicht von selbst anfangen
    sel = load_selection()
    extra = set(sel["include"]) | set(sel["exclude"])
    have = shares()
    now = lambda: time.strftime("%Y-%m-%d %H:%M:%S")
    state = {"last": 0.0}

    def flush(current, force=False):
        if force or time.time() - state["last"] > 3:
            state["last"] = time.time()
            tree.update({"running": bool(current), "current": current, "updated": now()})
            write_json(TREE, tree)

    if mode == "measure":
        todo = sorted(existing([r for r in extra if r not in nodes]))
    else:
        todo = [s for s in have if older is None or age_hours(dates.get(s)) > older]
        # kleine Freigaben zuerst, damit frueh etwas zu sehen ist; unbekannte in der Reihenfolge der Namen
        todo.sort(key=lambda s: nodes.get(s, {}).get("files", 0))
        for s in [s for s in dates if s not in have]:
            del dates[s]
    for s in todo:
        flush(s, True)
        fresh, shut = set(), None

        p = reader(["_measure"], {"start": s, "extra": sorted(extra)}, low=True)
        complete = False
        for line in p.stdout:
            m = json.loads(line)
            if m.get("end"):
                complete = True
            elif "locked" in m:
                shut = m["locked"]
            elif "rel" in m:
                rel = m.pop("rel")
                nodes[rel] = m
                fresh.add(rel)
            flush(s)
        p.stdout.close()
        p.wait()
        if not complete:
            continue  # abgebrochen: beim naechsten Mal neu, die alten Werte bleiben
        if mode == "scan":
            for r in [r for r in nodes if (r == s or r.startswith(s + "/")) and r not in fresh]:
                del nodes[r]  # Ordner gibt es nicht mehr
            own_folder(nodes)
            dates[s] = now()
            tree.setdefault("locked", {})[s] = shut or {}
    if mode == "scan":
        for r in [r for r in nodes if r.split("/")[0] not in have]:
            del nodes[r]
    flush("", True)
    return 0


def _entries(p):
    try:
        with os.scandir(p) as it:
            return [e for e in it if not e.is_symlink()]
    except OSError:
        return None


def _newest(p, depth, pat=None):
    """Neueste Aenderung unterhalb von p (versteckte und Systemordner zaehlen nicht)."""
    best = 0
    for e in _entries(p) or []:
        if e.name.startswith(".") or skipped(e.name):
            continue
        try:
            if e.is_dir(follow_symlinks=False):
                if depth > 0:
                    best = max(best, _newest(e.path, depth - 1, pat))
            elif pat is None or re.search(pat, e.name, re.I):
                best = max(best, int(e.stat(follow_symlinks=False).st_mtime))
        except OSError:
            continue
    return best


def foreign():
    """Alter der Sicherungen, die andere Programme auf die NAS schreiben: Proxmox (dump, PBS), Veeam, Proxmox-Konfiguration."""
    share = next((s for s in shares() if s.lower() == "backup"), None)
    out = {"guests": {}, "jobs": {}, "pbs": None, "config": None, "locked": []}
    if share is None:
        return out
    base = os.path.join(NAS, share)

    def guest(gid, ts, src):
        if ts > out["guests"].get(gid, [0])[0]:
            out["guests"][gid] = [ts, src]
    files = _entries(os.path.join(base, "dump"))
    if files is None and os.path.isdir(os.path.join(base, "dump")):
        out["locked"].append("dump")
    for e in files or []:
        m = re.fullmatch(r"vzdump-(?:lxc|qemu)-(\d+)-(\d{4}_\d\d_\d\d-\d\d_\d\d_\d\d)\.(?:vma|tar)(?:\.(?:zst|gz|lzo))?", e.name)
        if m:
            guest(m.group(1), int(time.mktime(time.strptime(m.group(2), "%Y_%m_%d-%H_%M_%S"))), "dump")
    pbs = os.path.join(base, "pbs-datastore")
    if os.path.isdir(pbs):
        out["pbs"] = 0
    roots = [pbs] + [e.path for e in _entries(os.path.join(pbs, "ns")) or []]
    if os.path.isdir(pbs) and _entries(pbs) is None:
        out["locked"].append("pbs-datastore")
    for root in roots:
        for kind in ("vm", "ct"):
            p = os.path.join(root, kind)
            ids = _entries(p)
            if ids is None and os.path.isdir(p):
                out["locked"].append("pbs-datastore")
            for g in ids or []:
                for e in (_entries(g.path) or []) if g.name.isdigit() else []:
                    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)Z", e.name)
                    # ohne index.json.blob ist der Stand unvollstaendig (abgebrochener Lauf)
                    if m and os.path.exists(os.path.join(e.path, "index.json.blob")):
                        ts = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
                        out["pbs"] = max(out["pbs"], ts)
                        guest(g.name, ts, "PBS")
    for e in _entries(base) or []:
        if e.is_dir(follow_symlinks=False) and e.name.lower().startswith("job "):
            out["jobs"][e.name[4:].strip()] = _newest(e.path, 1, r"\.(vbk|vib|vrb)$")
    conf = os.path.join(base, "images", "proxmox-config")
    if os.path.isdir(conf):
        out["config"] = _newest(conf, 2)
    out["locked"] = sorted(set(out["locked"]))
    return out


# --- Zugriffsregeln (ACLs) im Container -----------------------------------------------------------------------

def unlock(path):
    """Geerbte Zugriffsregeln an einem Ordner oder einer Datei DES CONTAINERS entfernen. Eingebundene Ordner der NAS bleiben unberuehrt."""
    if path != "/" and os.lstat(path).st_dev != os.lstat("/").st_dev:
        return
    for n in os.listxattr(path):
        if n.startswith("system."):
            os.removexattr(path, n)
    m = stat.S_IMODE(os.stat(path).st_mode)
    if m & 0o005 != 0o005:
        os.chmod(path, m | 0o055)


def prepare():
    """Weg fuer den Dienstbenutzer: /, /nas und /tmp oeffnen, restic nach /leser legen."""
    rc = 0
    for p in ("/", NAS, "/tmp"):
        try:
            unlock(p)
        except OSError as e:
            print("Zugriffsregeln an %s: %s" % (p, e.strerror))
            rc = 1
    try:
        os.makedirs(LESER, exist_ok=True)
        unlock(LESER)
        tmp = os.path.join(LESER, ".restic.neu")
        shutil.copyfile(shutil.which("restic") or "/usr/local/bin/restic", tmp)
        unlock(tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, os.path.join(LESER, "restic"))
    except OSError as e:
        print("restic fuer den Dienstbenutzer: %s" % e.strerror)
        rc = 1
    return rc


def rights():
    kinds = {1: "Besitzer", 2: "Benutzer", 4: "Gruppe", 8: "Gruppe", 16: "Maske", 32: "Andere"}
    for p in ("/", "/usr", "/tmp", "/app/scripts", NAS, LESER, os.path.join(LESER, "restic")) + tuple(os.path.join(NAS, s) for s in shares()):
        try:
            out = []
            for n in os.listxattr(p):
                b = os.getxattr(p, n)
                if n.startswith("system.posix_acl_"):
                    out.append(n[17:] + ": " + ", ".join("%s%s=%d" % (kinds.get(t, t), "" if i == 4294967295 else " %d" % i, q) for t, q, i in (struct.unpack_from("<HHI", b, o) for o in range(4, len(b), 8))))
                else:
                    out.append(n)
            print("%s %s %s" % (stat.filemode(os.stat(p).st_mode), p, " | ".join(out) or "ohne Regeln"))
        except (OSError, struct.error) as e:
            print("%s: %s" % (p, e.__class__.__name__))
    return 0


def newest_in(rel, limit=300):
    """Wann kam zuletzt eine Datei in diesem Ordner an (auch in Unterordnern)? Es zaehlt der Zeitpunkt der Ablage, nicht das Datum der Aufnahme."""
    top = full(rel)
    if top is None:
        return None
    end, best, stack, cut = time.time() + limit, 0, [top], False
    while stack:
        if time.time() > end:
            cut = True
            break
        for e in _entries(stack.pop()) or []:
            if skipped(e.name):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                else:
                    best = max(best, int(e.stat(follow_symlinks=False).st_ctime))
            except OSError:
                continue
    return {"ts": min(best, int(time.time())), "cut": cut}


def new_shares():
    """Freigaben der NAS, die nach dem letzten Einspielen dazugekommen sind. LISTE zeigt nur die Namen in /share, nie Inhalte (siehe nas-rebuild.sh)."""
    out = []
    try:
        with os.scandir(LISTE) as it:
            for e in it:
                if e.is_symlink() and re.match(r"(/share/)?CACHEDEV\d+_DATA/", os.readlink(e.path)) and clean(e.name) \
                        and not re.match(r"home$|CACHEDEV|[.@]|.*:", e.name) and not os.path.isdir(os.path.join(NAS, e.name)):
                    out.append(e.name)
    except OSError:
        return []
    return sorted(out, key=str.lower)


def locked_shares():
    """Eingebundene Freigaben, die der Dienstbenutzer nicht oeffnen darf."""
    out = []
    for s in shares():
        try:
            list_dir(s)
        except ValueError as e:
            if "nicht lesbar" in str(e):
                out.append(s)
    return out


def selftest():
    """Je Freigabe einmal als Dienstbenutzer oeffnen. 0 = Wechsel klappt (einzelne gesperrte Freigaben werden nur gemeldet)."""
    names, locked = shares(), []
    if reader_ids() is None:
        print("FEHLER: Der Dienstbenutzer fehlt.")
        return 1
    for s in names:
        try:
            list_dir(s)
        except ValueError as e:
            if "nicht lesbar" not in str(e):
                print("FEHLER: " + str(e))
                return 1
            locked.append(s)
    if names and len(locked) == len(names):
        print("FEHLER: Der Dienstbenutzer darf keine einzige Freigabe lesen. Bitte in QTS bei den Freigaben RO geben.")
        return 1
    uid, gid, gids = reader_ids()
    try:
        r = subprocess.run([os.path.join(LESER, "restic"), "version"], capture_output=True, text=True, user=uid, group=gid, extra_groups=gids, cwd="/", timeout=60, env={"HOME": "/tmp"})
        good = r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        good = False
    if not good or not ask(["_writable"], {"path": "/tmp"})["ok"]:
        print("FEHLER: restic startet nicht als Dienstbenutzer oder /tmp ist gesperrt.")
        return 1
    print("Dienstbenutzer liest %d von %d Freigaben.%s" % (len(names) - len(locked), len(names), " Gesperrt: " + ", ".join(locked) if locked else ""))
    return 0


def drop():
    """Rechte endgueltig abgeben. Danach gibt es keinen Weg zurueck zu root. Ohne gueltigen Dienstbenutzer wird nichts gelesen."""
    if os.geteuid() == 0:
        ids = reader_ids()
        if ids is None:
            return False
        try:
            os.setgroups(ids[2])
            os.setresgid(ids[1], ids[1], ids[1])
            os.setresuid(ids[0], ids[0], ids[0])
        except OSError:
            return False
    return 0 not in os.getresuid() + os.getresgid() and 0 not in os.getgroups()


def serve(what):
    """Leser: bekommt den Auftrag ueber stdin, antwortet auf stdout. Arbeitet nie als root."""
    if not drop():
        return 1
    job = json.loads(sys.stdin.read() or "{}")
    say = lambda o: (sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n"), sys.stdout.flush())
    if what == "_list":
        try:
            say(read_dir(job.get("rel", "")))
        except ValueError as e:
            say({"error": str(e)})
        return 0
    if what == "_exists":
        say({"found": [r for r in job.get("rels", []) if full(r)]})
        return 0
    if what == "_sha":
        out = {}
        for rel in job.get("files", []):
            try:
                p = os.path.join(NAS, rel)
                if not valid(rel) or os.path.islink(p):
                    continue
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    st = os.fstat(f.fileno())
                    for block in iter(lambda: f.read(1048576), b""):
                        h.update(block)
                out[rel] = [st.st_size, int(st.st_mtime), h.hexdigest()]
            except OSError:
                continue
        say({"sums": out})
        return 0
    if what == "_writable":
        say({"ok": os.access(job.get("path", ""), os.W_OK | os.X_OK)})
        return 0
    if what == "_newest":
        say({"folders": {r: newest_in(r) for r in job.get("rels", [])[:20]}})
        return 0
    if what == "_watch":
        say(foreign())
        return 0
    extra, beat = set(job.get("extra", [])), [time.time()]

    def tick():
        if time.time() - beat[0] > 3:
            beat[0] = time.time()
            say({"tick": 1})
    if full(job.get("start")) is None:
        return 1
    shut = {"dirs": [], "n": 0, "files": {}, "other": {}}

    def locked(rel, what):
        rel = rel.encode("utf-8", "replace").decode("utf-8")
        if rel == OWN:
            return  # eigener Archiv-Ordner, geht ueber die Notfallkopie mit
        if what not in ("dir", "file"):
            key = rel + "|" + what
            if key in shut["other"] or len(shut["other"]) < 200:
                shut["other"][key] = shut["other"].get(key, 0) + 1
        elif what == "dir":
            shut["n"] += 1
            if len(shut["dirs"]) < 500:
                shut["dirs"].append(rel)
        elif rel in shut["files"] or len(shut["files"]) < 500:
            shut["files"][rel] = shut["files"].get(rel, 0) + 1
    measure(job["start"], lambda r: r.count("/") <= DEPTH or r in extra,
            lambda a: say({"rel": a.rel, "bytes": a.bytes, "files": a.files, "mtime": int(a.mtime), "errors": a.errors}), tick, locked)
    say({"locked": shut})
    say({"end": 1})
    return 0


def main(argv):
    a = argv[1:]
    if len(a) == 1 and a[0] in ("_list", "_exists", "_measure", "_sha", "_watch", "_writable", "_newest"):
        return serve(a[0])
    try:
        if a == ["prepare"]:
            return prepare()
        if a == ["rights"]:
            return rights()
        if a == ["selftest"]:
            return selftest()
        if a == ["measure"]:
            return run("measure")
        if a[:1] == ["scan"] and (len(a) == 1 or (len(a) == 3 and a[1] == "--if-older")):
            return run("scan", float(a[2]) if len(a) == 3 else None)
    except ValueError as e:
        print("FEHLER: " + str(e), file=sys.stderr)
        return 1
    print("Aufruf: nas_scan.py scan [--if-older STUNDEN] | measure | prepare | selftest | rights", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
