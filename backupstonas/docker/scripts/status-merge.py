#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 1.1
# Beschreibung: Fuegt das Ergebnis eines Kontos in status.json ein (ersetzt nur den Eintrag dieses Kontos, die anderen bleiben erhalten) und berechnet Gesamtstatus und letzten Lauf neu. Aufruf: status-merge.py <status.json> <Kontenzahl> <Index> <Name> <Remote> <Status> <Zeitpunkt> <Dauer> <Ordnerzahl> <E-Mail> [<Hinweis>]
import json, os, sys

if len(sys.argv) not in (11, 12):
    sys.exit("Aufruf: status-merge.py <status.json> <Kontenzahl> <Index> <Name> <Remote> <Status> <Zeitpunkt> <Dauer> <Ordnerzahl> <E-Mail>")
path, count, idx, name, remote, status, endtime, dur, fcount, email = sys.argv[1:11]
note = sys.argv[11][:500] if len(sys.argv) == 12 else ""

data = {}
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception:
    data = {}
accounts = [a for a in data.get("accounts", []) if isinstance(a, dict)]
entry = {"index": int(idx), "name": name, "remote": remote, "status": status, "last_run": endtime,
         "duration_sec": int(dur), "folders_count": int(fcount), "email": email, "note": note}
accounts = [a for a in accounts if a.get("index") != entry["index"]] + [entry]
accounts = [a for a in accounts if 1 <= int(a.get("index", 0)) <= int(count)]
accounts.sort(key=lambda a: a["index"])

out = {
    "status": "error" if any(a.get("status") == "error" for a in accounts) else "ok",
    "last_run": max((a.get("last_run", "") for a in accounts), default=endtime),
    "duration_sec": int(dur),
    "account_count": int(count),
    "accounts": accounts,
}
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(out, f)
os.replace(tmp, path)
