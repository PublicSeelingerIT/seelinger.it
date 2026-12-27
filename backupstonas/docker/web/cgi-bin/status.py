#!/usr/bin/env python3
import json, os, sys
from datetime import datetime, timedelta
print("Content-Type: application/json\n")

if os.environ.get("REQUEST_METHOD") == "POST":
    body = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0)))
    import urllib.parse
    params = urllib.parse.parse_qs(body)
    if params.get("action", [""])[0] == "clear_log":
        try:
            open(os.path.join(os.environ.get("BACKUP_DATA_DIR", "/data"), "logs", "backup.log"), "w").close()
            print(json.dumps({"ok": True}))
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)}))
        raise SystemExit

def backup_running():
    """Gibt (laeuft, Kontonummer) zurueck; Kontonummer 0 = alle Konten. Nur echte Shell-Aufrufe von scripts/backup.sh zaehlen."""
    me = str(os.getpid())
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit() and pid != me:
                try:
                    args = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
                except Exception:
                    continue
                args = [a.decode(errors="replace") for a in args if a]
                if len(args) >= 2 and os.path.basename(args[0]) in ("sh", "bash", "dash") and args[1].endswith("scripts/backup.sh"):
                    nums = [a for a in args[2:] if a.isdigit()]
                    return True, int(nums[0]) if nums else 0
    except Exception:
        pass
    return False, 0

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
status_file = os.path.join(DATA, "logs", "status.json")
log_file = os.path.join(DATA, "logs", "backup.log")
conf_file = os.path.join(DATA, "config", "backup.conf")

data = {"status": "never", "last_run": "-", "duration_sec": 0,
        "log_tail": [], "backup_time": "", "remote_name": "", "next_run": "—"}

if os.path.exists(status_file):
    try:
        data.update(json.load(open(status_file)))
    except: pass

DAY_NAMES = {"1":"Mo","2":"Di","3":"Mi","4":"Do","5":"Fr","6":"Sa","7":"So"}

conf = {"BACKUP_TIME": "", "REMOTE_NAME": "", "BACKUP_DAYS": "1 2 3 4 5 6 7"}
if os.path.exists(conf_file):
    for line in open(conf_file):
        line = line.strip()
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            conf[k.strip()] = v.strip().strip('"')

data["running"], data["running_acct"] = backup_running()
data["backup_time"] = conf["BACKUP_TIME"]
data["remote_name"] = conf["REMOTE_NAME"]

days = conf["BACKUP_DAYS"].split()
if sorted(days) == ["1","2","3","4","5","6","7"]:
    day_label = "täglich"
else:
    day_label = "/".join(DAY_NAMES.get(d, d) for d in sorted(days))
data["day_label"] = day_label

if conf["BACKUP_TIME"]:
    try:
        h, m = map(int, conf["BACKUP_TIME"].split(':'))
        now = datetime.now()
        nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        # Vorwärts springen bis ein aktiver Wochentag gefunden wird
        for _ in range(7):
            if str(nxt.isoweekday()) in days:
                break
            nxt += timedelta(days=1)
        data["next_run"] = nxt.strftime('%Y-%m-%d %H:%M')
    except: pass

# Konten aus der Konfiguration (Typ, Konto-E-Mail, Ziel, Ordnerzahl) mit Status des letzten Laufs und Verbindungsprobe
def conf_get(k, default=""):
    return conf.get(k, default)

conn = {}
try:
    conn = json.load(open(os.path.join(DATA, "logs", "conn.json")))
except Exception:
    pass
st_by_idx = {}
for a in data.get("accounts", []) or []:
    try:
        st_by_idx[int(a.get("index"))] = a
    except (TypeError, ValueError):
        pass
try:
    n_acc = int(conf.get("ACCOUNT_COUNT", "1"))
except ValueError:
    n_acc = 1
sys.path.insert(0, os.environ.get("BACKUP_SCRIPTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")))
import cloud_accounts
roles = {a["idx"]: a["role"] for a in cloud_accounts.accounts_from(conf)}
info = []
for i in range(1, min(n_acc, 20) + 1):
    raw = conf.get("ACCOUNT_%d_FOLDERS" % i, "")
    fl = [x for x in (raw.split("|") if "|" in raw else raw.split()) if x]
    remote = conf.get("ACCOUNT_%d_REMOTE" % i, "")
    st = st_by_idx.get(i, {})
    info.append({"idx": i, "type": conf.get("ACCOUNT_%d_TYPE" % i, "") or "onedrive",
                 "name": conf.get("ACCOUNT_%d_NAME" % i, "") or "Konto %d" % i,
                 "remote": remote, "login_email": conf.get("ACCOUNT_%d_ONEDRIVE_EMAIL" % i, ""),
                 "target": conf.get("ACCOUNT_%d_TARGET" % i, ""), "folder_count": len(fl), "all": fl == ["*"], "note": st.get("note", ""), "role": roles.get(i, "source"),
                 "crypt": conf.get("ACCOUNT_%d_CRYPT" % i, "0") == "1",
                 "status": st.get("status", "never"), "last_run": st.get("last_run", ""),
                 "duration_sec": st.get("duration_sec", 0), "conn": conn.get(remote)})
data["accounts_info"] = info

if os.path.exists(log_file):
    try:
        with open(log_file, encoding='utf-8', errors='replace') as f:
            lines = f.readlines()
        data["log_tail"] = [l.rstrip() for l in lines[-100:]]
    except: pass

print(json.dumps(data))
