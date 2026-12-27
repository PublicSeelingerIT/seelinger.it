#!/usr/bin/env python3
# Ersteller Torsten Seelinger
# Datum 2026-10-03
# Version 2.10
import json, os, re, sys, urllib.parse
print("Content-Type: application/json\n")
CONF = os.path.join(os.environ.get("BACKUP_DATA_DIR", "/data"), "config", "backup.conf")

GLOBAL_KEYS = ("BACKUP_TIME", "BACKUP_DAYS", "LOG_MAX_MB",
               "ADMIN_EMAIL", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS",
               "EMAIL_ON_ERROR")
ACC_KEYS = ("NAME", "REMOTE", "TARGET", "FOLDERS", "EMAIL", "CRYPT", "ONEDRIVE_EMAIL", "TYPE", "ROLE")
GIT_KEYS = ("GIT_BACKUP_TIME", "GIT_BACKUP_DAYS", "GIT_TARGET", "GIT_RETENTION_DAYS",
            "GIT_RETENTION_MONTHS", "GIT_REPOS", "GIT_SRC_HOST", "GIT_SRC_USER", "GIT_SRC_PATHS")

GIT_DEFAULTS = {"GIT_BACKUP_TIME": "21:00", "GIT_BACKUP_DAYS": "1 2 3 4 5 6 7",
                "GIT_TARGET": "/share/Backup/repo-backups", "GIT_RETENTION_DAYS": "14",
                "GIT_RETENTION_MONTHS": "12", "GIT_REPOS": "", "GIT_SRC_HOST": "",
                "GIT_SRC_USER": "", "GIT_SRC_PATHS": ""}

GIT_LIST_KEYS = ("GIT_REPOS", "GIT_SRC_PATHS", "GIT_BACKUP_DAYS")

def clean_git_value(k, v):
    # backup.conf wird per Shell-source gelesen: keine Zeichen, die dort Code ausfuehren koennten
    v = " ".join(str(v).split())
    if any(c in v for c in '"`$\\;&<>(){}'):
        raise ValueError(f"Ungueltige Zeichen in {k}")
    if k not in GIT_LIST_KEYS and " " in v:
        raise ValueError(f"Keine Leerzeichen erlaubt in {k}")
    if k == "GIT_BACKUP_TIME" and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v):
        raise ValueError("Uhrzeit bitte als HH:MM")
    if k == "GIT_BACKUP_DAYS" and not re.fullmatch(r"[1-7]( [1-7])*", v):
        raise ValueError("Wochentage ungueltig")
    if k in ("GIT_RETENTION_DAYS", "GIT_RETENTION_MONTHS") and not re.fullmatch(r"\d{1,4}", v):
        raise ValueError(f"{k} muss eine Zahl sein")
    if k == "GIT_TARGET" and not v.startswith("/"):
        raise ValueError("Zielpfad muss mit / beginnen")
    return v

def clean_onedrive_email(v):
    # Pflichtfeld beim Speichern der Einstellungen; backup.conf wird per Shell-source gelesen, daher nur sichere Zeichen
    v = str(v).strip()
    if not v:
        raise ValueError("Bitte die OneDrive-E-Mail-Adresse (Anmeldung des OneDrive-Kontos) angeben.")
    if not re.fullmatch(r"[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}", v):
        raise ValueError("Ungueltige OneDrive-E-Mail-Adresse.")
    return v

def read_conf():
    d = {}
    if os.path.exists(CONF):
        for line in open(CONF):
            line = line.strip()
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                d[k.strip()] = v.strip().strip('"')
    return d

def conf_to_response(d):
    count = int(d.get("ACCOUNT_COUNT", "1"))
    accounts = []
    for i in range(1, count + 1):
        acc = {"index": i}
        for k in ACC_KEYS:
            acc[k.lower()] = d.get(f"ACCOUNT_{i}_{k}", "")
        if not acc["name"]:
            acc["name"] = f"Account {i}"
        if i == 1 and not acc["remote"]:
            acc["remote"] = d.get("REMOTE_NAME", "onedrive")
        if i == 1 and not acc["target"]:
            acc["target"] = d.get("QNAP_TARGET", "/share/Backup/OneDrive")
        if i == 1 and not acc["folders"]:
            acc["folders"] = d.get("ONEDRIVE_FOLDERS", "Dokumente")
        accounts.append(acc)
    global_cfg = {k: d.get(k, "") for k in GLOBAL_KEYS}
    global_cfg.setdefault("BACKUP_TIME", "02:00")
    global_cfg.setdefault("BACKUP_DAYS", "1 2 3 4 5 6 7")
    global_cfg.setdefault("LOG_MAX_MB", "50")
    global_cfg.setdefault("SMTP_PORT", "587")
    global_cfg.setdefault("EMAIL_ON_ERROR", "0")
    for k, dv in GIT_DEFAULTS.items():
        global_cfg[k] = d.get(k, dv)
    # gespeicherte Passwoerter verlassen den Server nie
    global_cfg["SMTP_PASS_SET"] = bool(global_cfg.pop("SMTP_PASS", ""))
    return {"accounts": accounts, "global": global_cfg}

def write_conf(payload):
    accounts = payload.get("accounts", [])
    glob = payload.get("global", {})
    lines = []
    lines.append(f'ACCOUNT_COUNT="{len(accounts)}"')
    for i, acc in enumerate(accounts, 1):
        for k in ACC_KEYS:
            v = acc.get(k.lower(), "")
            lines.append(f'ACCOUNT_{i}_{k}="{v}"')
    old = read_conf()
    # backup.conf wird per Shell gelesen: neue Werte duerfen dort nichts ausfuehren koennen
    for k, v in [(k, glob[k]) for k in GLOBAL_KEYS if k in glob] + [("Konto " + k, a.get(k.lower(), "")) for a in accounts for k in ACC_KEYS]:
        if str(v) != old.get(k) and not (k.startswith("Konto ") and str(v) in old.values()) and re.search(r'["`$\\\x00-\x1f]', str(v)):
            raise ValueError("%s: Die Zeichen \" ` $ \\ sind nicht erlaubt%s." % (k, " (bitte ein App-Passwort verwenden)" if k == "SMTP_PASS" else ""))
    if not glob.get("SMTP_PASS"):  # leer = unveraendert
        glob["SMTP_PASS"] = old.get("SMTP_PASS", "") if glob.get("SMTP_HOST") else ""
    for k in GLOBAL_KEYS:
        v = glob.get(k, "")
        lines.append(f'{k}="{v}"')
    # Git-Schluessel bleiben beim Speichern erhalten (payload hat Vorrang)
    for k in GIT_KEYS:
        if k in glob:
            v = clean_git_value(k, glob[k])
        else:
            v = old.get(k)
        if v is not None:
            lines.append(f'{k}="{v}"')
    # Off-Site-Schluessel (offsite.py) bleiben beim Speichern der Einstellungen erhalten
    for k in ("OFFSITE_ENABLED", "OFFSITE_ACCOUNT", "OFFSITE_PATH", "OFFSITE_INCLUDE_MIRRORS", "OFFSITE_FOLDERS"):
        if old.get(k) is not None:
            lines.append(f'{k}="{old[k]}"')
    # Rückwärtskompatibilität
    if accounts:
        lines.append(f'REMOTE_NAME="{accounts[0].get("remote","onedrive")}"')
        lines.append(f'QNAP_TARGET="{accounts[0].get("target","/share/Backup/OneDrive")}"')
        lines.append(f'ONEDRIVE_FOLDERS="{accounts[0].get("folders","Dokumente")}"')
        lines.append(f'EMAIL_TO="{accounts[0].get("email","")}"')
    # Alle anderen Schluessel (z. B. IMAP_* aus imap.py) bleiben unveraendert erhalten; Konto-Zeilen schreibt nur diese Seite
    written = set(l.split("=", 1)[0] for l in lines)
    for k, v in old.items():
        if k not in written and not re.match(r"ACCOUNT_\d+_", k) and re.fullmatch(r"[A-Za-z0-9_]+", k):
            lines.append(f'{k}="{v}"')
    # atomar schreiben (kein halb geschriebenes backup.conf bei Abbruch)
    import tempfile
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    mode = 0o600  # enthaelt das Passwort des Mailservers
    fd, tmp = tempfile.mkstemp(prefix=".backup.conf.", dir=os.path.dirname(CONF))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, CONF)

method = os.environ.get("REQUEST_METHOD", "GET")
if method == "POST":
    # gleiche Sperre wie accounts.py: nur ein Schreibvorgang gleichzeitig
    import fcntl
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    _lock = open(os.path.join(os.path.dirname(CONF), ".conf.lock"), "w")
    fcntl.flock(_lock, fcntl.LOCK_EX)
    body = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0)))
    ct = os.environ.get("CONTENT_TYPE", "")
    try:
        if "application/json" in ct:
            payload = json.loads(body)
        else:
            # Legacy form-urlencoded (Rückwärtskompatibilität)
            params = urllib.parse.parse_qs(body)
            d = read_conf()
            # einzelne Felder überschreiben
            for k in ("BACKUP_TIME", "BACKUP_DAYS", "LOG_MAX_MB", "ADMIN_EMAIL",
                      "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "EMAIL_ON_ERROR",
                      "REMOTE_NAME", "QNAP_TARGET", "ONEDRIVE_FOLDERS", "EMAIL_TO",
                      "ACCOUNT_COUNT"):
                if k in params:
                    d[k] = params[k][0]
            for k in list(d.keys()):
                if k.startswith("ACCOUNT_") and k in params:
                    d[k] = params[k][0]
            # leere Felder muessen durchkommen (Git-Felder, Pflichtpruefung der OneDrive-E-Mail)
            git_params = urllib.parse.parse_qs(body, keep_blank_values=True)
            # in neues Format konvertieren
            count = int(d.get("ACCOUNT_COUNT", "1"))
            accounts = []
            for i in range(1, count + 1):
                acc = {"index": i}
                for ak in ACC_KEYS:
                    acc[ak.lower()] = d.get(f"ACCOUNT_{i}_{ak}", "")
                if i == 1 and not acc["remote"]:
                    acc["remote"] = d.get("REMOTE_NAME", "onedrive")
                if i == 1 and not acc["target"]:
                    acc["target"] = d.get("QNAP_TARGET", "/share/Backup/OneDrive")
                if i == 1 and "REMOTE_NAME" in params:
                    acc["remote"] = params["REMOTE_NAME"][0]
                if i == 1 and "QNAP_TARGET" in params:
                    acc["target"] = params["QNAP_TARGET"][0]
                if i == 1 and not acc["folders"]:
                    acc["folders"] = d.get("ONEDRIVE_FOLDERS", "Dokumente")
                if i == 1 and "ONEDRIVE_FOLDERS" in params:
                    acc["folders"] = params["ONEDRIVE_FOLDERS"][0]
                if i == 1 and not acc["email"]:
                    acc["email"] = d.get("EMAIL_TO", "")
                if i == 1 and "ONEDRIVE_EMAIL" in git_params:
                    acc["onedrive_email"] = clean_onedrive_email(git_params["ONEDRIVE_EMAIL"][0])
                accounts.append(acc)
            glob = {k: d.get(k, "") for k in GLOBAL_KEYS}
            # leere Git-Felder muessen durchkommen (Feld geleert = Einstellung aus)
            for k in GIT_KEYS:
                if k in git_params:
                    glob[k] = clean_git_value(k, git_params[k][0])
            payload = {"accounts": accounts, "global": glob}
        write_conf(payload)
        print(json.dumps({"ok": True}))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
else:
    d = read_conf()
    print(json.dumps(conf_to_response(d)))
