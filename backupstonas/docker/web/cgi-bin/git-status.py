#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.3
# Beschreibung: Liefert den Zustand der Git-Sicherung fuers Dashboard (Status je Repo/Snapshot, Zeitplan, Zugangsdaten vorhanden ja/nein). Gibt nie Token oder privaten Schluessel aus.
import json, os, re
from datetime import datetime, timedelta

print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
ENVF = os.path.join(DATA, "config", "git.env")
KEY = os.path.join(DATA, "config", "id_backup")
STATUS = os.path.join(DATA, "logs", "git_status.json")
LOG = os.path.join(DATA, "logs", "git-backup.log")
LOCK = os.environ.get("GIT_LOCK", "/tmp/git-backup.lock")
STALE_HOURS = 26
DAY_NAMES = {"1": "Mo", "2": "Di", "3": "Mi", "4": "Do", "5": "Fr", "6": "Sa", "7": "So"}


def read_kv(path):
    d = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    return d


def age_hours(ts):
    try:
        return (datetime.now() - datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
    except Exception:
        return None


conf = read_kv(CONF)
repos = conf.get("GIT_REPOS", "").split()
src_paths = conf.get("GIT_SRC_PATHS", "").split()
configured = bool(repos or src_paths)

data = {"status": "never", "last_run": "", "duration_sec": 0, "items": []}
if os.path.exists(STATUS):
    try:
        data.update(json.load(open(STATUS)))
    except Exception:
        pass

for it in data["items"]:
    a = age_hours(it.get("last_success", ""))
    it["age_hours"] = None if a is None else round(a, 1)
    it["stale"] = a is None or a > STALE_HOURS

run_age = age_hours(data.get("last_run", ""))
data["stale"] = bool(configured and data.get("last_run") and (run_age is None or run_age > STALE_HOURS))

days = conf.get("GIT_BACKUP_DAYS", "1 2 3 4 5 6 7").split()
t = conf.get("GIT_BACKUP_TIME", "21:00")
data["backup_time"] = t
data["day_label"] = "täglich" if sorted(days) == [str(i) for i in range(1, 8)] else "/".join(DAY_NAMES.get(d, d) for d in sorted(days))
data["next_run"] = "—"
try:
    h, m = map(int, t.split(":"))
    now = datetime.now()
    nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    for _ in range(7):
        if str(nxt.isoweekday()) in days:
            break
        nxt += timedelta(days=1)
    data["next_run"] = nxt.strftime("%Y-%m-%d %H:%M")
except Exception:
    pass

env = read_kv(ENVF)
data["configured"] = configured
data["snapshot_configured"] = bool(src_paths and conf.get("GIT_SRC_HOST"))
def _tok(entry):
    n = entry.split("|", 1)[0]
    return bool(env.get("GIT_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", n.upper())) or env.get("GIT_TOKEN"))


data["tokens"] = dict((e.split("|", 1)[0], _tok(e)) for e in repos)
data["own_tokens"] = dict((e.split("|", 1)[0], bool(env.get("GIT_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", e.split("|", 1)[0].upper())))) for e in repos)
data["repo_urls"] = dict((e.split("|", 1)[0], e.split("|", 1)[1] if "|" in e else "") for e in repos)
data["token_present"] = all(data["tokens"].values()) if repos else bool(env.get("GIT_TOKEN"))
data["ssh_key_present"] = os.path.isfile(KEY)
data["ssh_pubkey"] = ""
if os.path.isfile(KEY + ".pub"):
    data["ssh_pubkey"] = open(KEY + ".pub", encoding="utf-8", errors="replace").read().strip()
data["target"] = conf.get("GIT_TARGET", "/share/Backup/repo-backups")
data["repo_count"] = len(repos)
data["src_count"] = len(src_paths)

running = False
try:
    pid = int(open(os.path.join(LOCK, "pid")).read().strip())
    os.kill(pid, 0)
    running = True
except Exception:
    pass
data["running"] = running

data["log_tail"] = []
if os.path.exists(LOG):
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            data["log_tail"] = [l.rstrip() for l in f.readlines()[-80:]]
    except Exception:
        pass

print(json.dumps(data))
