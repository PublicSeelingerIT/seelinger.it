#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.5
# Beschreibung: Wiederherstellung der OneDrive-Sicherung fuers Dashboard. Aktionen: accounts, dates, tree, preview (nur lesend, rclone --dry-run), run (startet restore-onedrive.sh im Hintergrund), status. Quelle sind die Datumsstaende unter <Versionen>/<Remote>/<Datum>. Eingaben werden gegen Konfiguration und Dateisystem geprueft und nie an eine Shell uebergeben.
import json, os, re, subprocess, sys, tempfile, urllib.parse

sys.path.insert(0, os.environ.get("BACKUP_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")))
import cloud_accounts  # noqa: E402

print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
RCLONE = os.environ.get("RCLONE_BIN", "/usr/local/bin/rclone")
RCLONE_CONF = os.environ.get("RCLONE_CONF", os.path.join(DATA, "config", "rclone.conf"))
VERS = os.environ.get("OD_VERSIONS_DIR", "/share/Backup/BackupsToNAS-Versionen")
LOGDIR = os.path.join(DATA, "logs")
STATE = os.path.join(LOGDIR, "onedrive_restore.json")
ITEMS = os.path.join(LOGDIR, "onedrive_restore_items.tsv")
RLOG = os.path.join(LOGDIR, "onedrive-restore.log")
LOCK = os.environ.get("OD_RESTORE_LOCK", "/tmp/onedrive-restore.lock")
SCRIPT = os.environ.get("OD_RESTORE_SCRIPT", "/app/scripts/restore-onedrive.sh")
DATE_RE = re.compile(r"^(d:\d{4}-\d{2}-\d{2}|m:\d{4}-\d{2})$")
MODES = ("skip", "overwrite", "sub")
MAX_ITEMS = 200
MAX_TREE = 3000


def reply(obj):
    print(json.dumps(obj))
    raise SystemExit


def read_kv(path):
    d = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    return d


def slug(remote):
    return re.sub(r"[^A-Za-z0-9._-]", "_", remote)


def accounts():
    c = read_kv(CONF)
    out = []
    try:
        n = int(c.get("ACCOUNT_COUNT", "1"))
    except ValueError:
        n = 1
    for i in range(1, min(n, 20) + 1):
        remote = c.get("ACCOUNT_%d_REMOTE" % i, "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@+-]*", remote):
            continue
        name = c.get("ACCOUNT_%d_NAME" % i, "") or remote
        email = c.get("ACCOUNT_%d_ONEDRIVE_EMAIL" % i, "")
        out.append({"idx": i, "remote": remote, "name": name, "email": email,
                    "crypt": c.get("ACCOUNT_%d_CRYPT" % i, "0") == "1",
                    "label": ("%s (%s)" % (email, name)) if email else ("%s (Konto-E-Mail fehlt)" % name)})
    return out


def find_account(idx):
    for a in accounts():
        if str(a["idx"]) == idx:
            return a
    return None


def snap_root(acct, date):
    kind, _, val = date.partition(":")
    base = os.path.join(VERS, slug(acct["remote"]))
    p = os.path.join(base, val) if kind == "d" else os.path.join(base, "monthly", val)
    rp = os.path.realpath(p)
    root = os.path.realpath(VERS)
    if not rp.startswith(root + os.sep) or not os.path.isdir(rp):
        return None
    return rp


def safe_rel(rel):
    if not rel or len(rel) > 1000 or rel.startswith("/") or rel.startswith("-"):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in rel):
        return False
    return all(part not in ("", ".", "..") for part in rel.split("/"))


def resolve(root, rel):
    p = os.path.realpath(os.path.join(root, rel))
    if p == root or not p.startswith(root + os.sep) or not os.path.lexists(os.path.join(root, rel)):
        return None
    return p


def backup_running():
    me = str(os.getpid())
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit() and pid != me:
                try:
                    args = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
                except Exception:
                    continue
                # nur echte Shell-Aufrufe von scripts/backup.sh (nicht irgendein Prozess, dessen Text es enthaelt)
                if len(args) >= 2 and os.path.basename(args[0].decode(errors="replace")) in ("sh", "bash", "dash") \
                        and args[1].decode(errors="replace").endswith("scripts/backup.sh"):
                    return True
    except Exception:
        pass
    return False


def restore_running():
    try:
        os.kill(int(open(os.path.join(LOCK, "pid")).read().strip()), 0)
        return True
    except Exception:
        return False


method = os.environ.get("REQUEST_METHOD", "GET")
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0))) if method == "POST" else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
action = P.get("action", [""])[0]
acct_id = P.get("acct", [""])[0]
date = P.get("date", [""])[0]
path = P.get("path", [""])[0]
mode = P.get("mode", [""])[0]
sel = P.get("path", [])

try:
    if action == "accounts":
        # Backup-Speicher der NAS sind keine Quelle, dort gibt es keine Datumsstaende
        stores = [a["idx"] for a in cloud_accounts.accounts_from(cloud_accounts.read_conf()) if a["role"] == "store"]
        reply({"ok": True, "accounts": [{"idx": a["idx"], "label": a["label"], "crypt": a["crypt"]} for a in accounts() if a["idx"] not in stores]})

    if action == "status":
        st = {}
        try:
            st = json.load(open(STATE))
        except Exception:
            pass
        items = []
        if os.path.exists(ITEMS):
            for line in open(ITEMS, encoding="utf-8", errors="replace"):
                s, _, p = line.rstrip("\n").partition("\t")
                if p:
                    items.append({"status": s, "path": p})
        tail = []
        if os.path.exists(RLOG):
            tail = [l.rstrip() for l in open(RLOG, encoding="utf-8", errors="replace").readlines()[-60:]]
        reply({"running": restore_running(), "state": st, "items": items, "log_tail": tail})

    acct = None
    if action in ("dates", "tree", "preview", "run"):
        acct = find_account(acct_id)
        if not acct:
            reply({"ok": False, "error": "Unbekanntes Konto."})
        if acct["crypt"]:
            reply({"ok": False, "error": "Verschluesselte Konten (crypt) haben keine Datumsstaende."})

    if action == "dates":
        out = []
        base = os.path.join(VERS, slug(acct["remote"]))
        if os.path.isdir(base):
            for d in os.listdir(base):
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and snap_root(acct, "d:" + d):
                    out.append({"key": "d:" + d, "label": d + " (Tagesstand)"})
            mdir = os.path.join(base, "monthly")
            for m in os.listdir(mdir) if os.path.isdir(mdir) else []:
                if re.fullmatch(r"\d{4}-\d{2}", m) and snap_root(acct, "m:" + m):
                    out.append({"key": "m:" + m, "label": m + " (Monatsstand)"})
        out.sort(key=lambda x: x["key"][2:], reverse=True)
        reply({"ok": True, "dates": out})

    if action in ("tree", "preview", "run"):
        if not DATE_RE.match(date):
            reply({"ok": False, "error": "Ungueltiges Datum."})
        root = snap_root(acct, date)
        if not root:
            reply({"ok": False, "error": "Fuer dieses Datum gibt es keinen Stand."})

    if action == "tree":
        target = root
        if path:
            if not safe_rel(path):
                reply({"ok": False, "error": "Ungueltiger Pfad."})
            target = resolve(root, path)
            if not target or not os.path.isdir(target):
                reply({"ok": False, "error": "Ordner nicht gefunden."})
        entries = []
        with os.scandir(target) as it:
            for e in it:
                if any(ord(ch) < 32 for ch in e.name):
                    continue
                try:
                    isdir = e.is_dir(follow_symlinks=False)
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if e.is_symlink():
                    continue
                entries.append({"name": e.name, "dir": isdir, "size": 0 if isdir else st.st_size, "mtime": int(st.st_mtime)})
                if len(entries) >= MAX_TREE:
                    break
        entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        reply({"ok": True, "entries": entries, "truncated": len(entries) >= MAX_TREE})

    if action in ("preview", "run"):
        if mode not in MODES:
            reply({"ok": False, "error": "Ungueltige Betriebsart."})
        if not sel or len(sel) > MAX_ITEMS:
            reply({"ok": False, "error": "Bitte Ordner oder Dateien anhaken (hoechstens %d)." % MAX_ITEMS})
        for rel in sel:
            if not safe_rel(rel) or not resolve(root, rel):
                reply({"ok": False, "error": "Ungueltige Auswahl."})

    if action == "preview":
        flags = [] if mode == "overwrite" else ["--ignore-existing"]
        res, tot_files, tot_bytes = [], 0, 0
        for rel in sel:
            src = resolve(root, rel)
            dest = rel if mode != "sub" else "Wiederhergestellt/%s/%s" % (date[2:], rel)
            cmd = [RCLONE, "copy" if os.path.isdir(src) else "copyto", src, "%s:%s" % (acct["remote"], dest),
                   "--config", RCLONE_CONF, "--dry-run", "-v"] + flags
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                reply({"ok": False, "error": "Das Cloud-Konto ist nicht erreichbar oder der Zugriff wurde abgelehnt. Verbindung unter Cloud-Konten pruefen."})
            files = []
            for line in (r.stdout + r.stderr).splitlines():
                # rclone gibt die Groesse je nach Version als "3.081Ki" aus: Namen aus dem Log, Groesse per stat aus dem Datumsstand
                m = re.search(r"NOTICE: (.*): Skipped copy as --dry-run is set", line)
                if m:
                    fp = os.path.join(src, m.group(1)) if os.path.isdir(src) else src
                    try:
                        sz = os.path.getsize(fp) if os.path.realpath(fp).startswith(root + os.sep) else 0
                    except OSError:
                        sz = 0
                    files.append((m.group(1), sz))
            b = sum(s for _, s in files)
            tot_files += len(files)
            tot_bytes += b
            res.append({"path": rel, "files": len(files), "bytes": b, "sample": [f for f, _ in files[:15]]})
        reply({"ok": True, "items": res, "total_files": tot_files, "total_bytes": tot_bytes, "mode": mode})

    if action == "run":
        if restore_running():
            reply({"ok": False, "error": "Eine Wiederherstellung laeuft bereits."})
        if backup_running():
            reply({"ok": False, "error": "Die OneDrive-Sicherung laeuft gerade. Bitte danach erneut starten."})
        os.makedirs(LOGDIR, exist_ok=True)
        fd, itemsf = tempfile.mkstemp(prefix="onedrive_restore_sel.", dir=LOGDIR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(sel) + "\n")
        subprocess.Popen(["/bin/sh", SCRIPT, str(acct["idx"]), date, mode, itemsf],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        reply({"ok": True})

    reply({"ok": False, "error": "Unbekannte Aktion."})
except SystemExit:
    raise
except subprocess.TimeoutExpired:
    reply({"ok": False, "error": "Zeitueberschreitung beim Pruefen (das Cloud-Konto antwortet nicht)."})
except Exception as e:
    reply({"ok": False, "error": "Fehler: " + str(e)[:200]})
