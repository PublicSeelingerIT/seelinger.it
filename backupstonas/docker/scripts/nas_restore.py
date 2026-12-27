#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.0
# Beschreibung: Holt Ordner und Dateien der NAS aus der verschluesselten Kopie in der Cloud zurueck. Genutzt von web/cgi-bin/nas-restore.py.
#   Eingabe:
#     run <Auftragsdatei>   Pflicht: JSON mit name (Archiv), sid (Stand), paths (Auswahl unterhalb der Freigabe). Die Datei wird danach geloescht.
#   Ablauf in Kurzfassung:
#     Pruefung:      Archiv und Stand bekannt, Pfade ohne Ausbruch, genug Platz auf der NAS, keine zweite Rueckholung gleichzeitig.
#     Durchfuehrung: restic holt die Auswahl nach Backup/Wiederherstellung/<Datum>_<Freigabe> und vergleicht jede Datei mit ihrer Pruefsumme.
#     Ergebnis:      logs/nas_restore.json. Originale werden nie ueberschrieben: Der Zielordner ist immer neu.
#   Braucht keinen Dienstbenutzer und keine eingebundenen Freigaben, funktioniert also auch auf einem neuen System nach einem Totalausfall.
import fcntl, json, os, re, shutil, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import archive as ar  # noqa: E402
import cloud_accounts as ca  # noqa: E402
import cloud_copy as cc  # noqa: E402
import nas_scan as ns  # noqa: E402

STATE = os.path.join(ca.DATA, "logs", "nas_restore.json")
RUNLOCK = os.environ.get("NAS_RESTORE_LOCK", "/tmp/nas-restore.lock")
ROOT = os.path.join(ca.BACKUP_ROOT, "Wiederherstellung")
MAX_LIST = 5000
SID_RE = re.compile(r"^[0-9a-f]{8,64}$")


def repos():
    """Bekannte Archive in fester Reihenfolge (Name, Freigabe, Konto, Pfad)."""
    return [dict(v, name=k) for k, v in sorted(cc.settings()["repos"].items(), key=lambda kv: kv[1]["share"].lower())
            if isinstance(v, dict) and all(isinstance(v.get(x), str) for x in ("share", "remote", "path"))]


def safe(rel):
    return isinstance(rel, str) and 0 < len(rel) <= 1000 and ns.clean(rel) and all(p not in ("", ".", "..") for p in rel.split("/"))


def opened(repo):
    return cc.Serve(repo["remote"], repo["path"], wait=3)


def call(srv, repo, args, **kw):
    code, text = cc.restic(srv, repo["name"], ar.repo_key(repo["name"]), args, timeout=kw.pop("timeout", 280), **kw)
    if code:
        cc.fail(srv, code, text, "Rueckholung " + args[0])
    return text


def dates(repo):
    with opened(repo) as srv:
        text = call(srv, repo, ["snapshots", "--json", "--no-lock"])
    out = json.loads(text.splitlines()[-1]) if text else []
    return sorted(({"id": s["id"][:16], "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cc.iso_epoch(s["time"])))} for s in out or []), key=lambda s: s["time"], reverse=True)


def tree(repo, sid, path):
    base = "/nas/" + repo["share"] + ("/" + path if path else "")
    out = []

    def line(j):
        if j.get("path", "").rpartition("/")[0] == base and len(out) <= MAX_LIST and "\ufffd" not in j["name"]:
            out.append({"name": j["name"], "dir": j["type"] == "dir", "size": j.get("size", 0), "mtime": max(0, cc.iso_epoch(j.get("mtime", "")))})
    with opened(repo) as srv:
        call(srv, repo, ["ls", "--json", "--no-lock", sid, base], on_json=line)
    out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return out[:MAX_LIST], len(out) > MAX_LIST


def restore_args(repo, sid, paths, target):
    return ["restore", "%s:/nas/%s" % (sid, repo["share"]), "--target", target, "--no-lock", "--json"] + [x for p in paths for x in ("--include", cc.glob_escape("/" + p))]


def preview(repo, sid, paths):
    res = {}
    with opened(repo) as srv:
        call(srv, repo, restore_args(repo, sid, paths, "/tmp/vorschau-gibt-es-nicht") + ["--dry-run"], on_json=lambda j: res.update(j) if j.get("message_type") == "summary" else None)
    return res.get("total_files", 0), res.get("total_bytes", 0)  # restic zaehlt Ordner mit


def human(n):
    for u in ("Byte", "KB", "MB", "GB"):
        if n < 1000 or u == "GB":
            return ("%d %s" if u == "Byte" else "%.1f %s") % (n, u)
        n /= 1000


def lock(wait=0):
    end, f = time.time() + wait, open(RUNLOCK, "a")
    while time.time() < end:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            time.sleep(0.2)
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def running():
    f = lock()
    if f:
        f.close()
    return f is None


def run(job):
    lk = lock(5)
    if lk is None:
        return 3
    repo = next((r for r in repos() if r["name"] == job.get("name")), None)
    sid, paths = str(job.get("sid", "")), job.get("paths")
    st = {"state": "running", "message": "", "paths": paths, "started": cc.now(), "percent": 0}

    def put(**kw):
        st.update(kw)
        ns.write_json(STATE, st)
    try:
        if repo is None or not SID_RE.match(sid) or not isinstance(paths, list) or not paths or not all(safe(p) for p in paths):
            raise cc.CopyError("Ungültige Auswahl.")
        put()
        cc.log("Rueckholung gestartet: %s, %d Eintraege." % (repo["share"], len(paths)))
        files, size = preview(repo, sid, paths)
        if not files:
            raise cc.CopyError("In diesem Stand gibt es dazu keine Dateien.")
        os.makedirs(ROOT, exist_ok=True)
        os.chmod(ROOT, 0o755)
        free = shutil.disk_usage(ROOT).free
        if size > free - 5 * cc.GB:
            raise cc.CopyError("Auf der NAS ist zu wenig Platz: gebraucht %.1f GB, frei %.1f GB." % (size / cc.GB, free / cc.GB))
        dest = os.path.join(ROOT, time.strftime("%Y-%m-%d_%H-%M-%S") + "_" + re.sub(r"[^\w. -]", "_", repo["share"]))
        os.mkdir(dest, 0o755)
        put(target=dest, files=files, bytes=size)
        last, done = [0.0], {}

        def line(j):
            if j.get("message_type") == "status" and time.time() - last[0] > 2:
                last[0] = time.time()
                put(percent=round(j.get("percent_done", 0) * 100, 1))
            elif j.get("message_type") == "summary":
                done.update(j)
        with opened(repo) as srv:
            call(srv, repo, restore_args(repo, sid, paths, dest) + ["--verify"], on_json=line, timeout=30 * 86400)
        n = done.get("files_restored", 0)
        put(state="ok", percent=100, finished=cc.now(), message="%d %s (%s) zurückgeholt und geprüft. Ziel: %s" % (n, "Eintrag" if n == 1 else "Einträge", human(done.get("bytes_restored", 0)), dest.replace("/share/", "\\\\NAS\\").replace("/", "\\")))
        cc.log("Rueckholung ok: %d Eintraege." % n)
        return 0
    except (cc.CopyError, ar.ArchiveError, ValueError, OSError) as e:
        put(state="error", finished=cc.now(), message=str(e) if not isinstance(e, OSError) else "Dateifehler: " + (e.strerror or e.__class__.__name__))
        cc.log("Rueckholung FEHLER.")
        return 1


def main(argv):
    if len(argv) == 3 and argv[1] == "run":
        try:
            with open(argv[2], encoding="utf-8") as f:
                job = json.load(f)
            os.unlink(argv[2])
        except (OSError, ValueError):
            return 2
        return run(job)
    print("Aufruf: nas_restore.py run <Auftragsdatei>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
