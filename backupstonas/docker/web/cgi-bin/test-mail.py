#!/usr/bin/env python3
# Ersteller Torsten Seelinger
# Datum 2026-09-09
# Version 1.1
import json, os, smtplib
from email.mime.text import MIMEText
print("Content-Type: application/json\n")

CONF = "/data/config/backup.conf"
conf = {"EMAIL_TO": "", "SMTP_HOST": "", "SMTP_PORT": "587", "SMTP_USER": "", "SMTP_PASS": ""}
if os.path.exists(CONF):
    for line in open(CONF):
        line = line.strip()
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            conf[k.strip()] = v.strip().strip('"')

if not conf["EMAIL_TO"] or not conf["SMTP_HOST"]:
    print(json.dumps({"ok": False, "error": "E-Mail oder SMTP-Server nicht konfiguriert"}))
    exit()

msg = MIMEText("Dies ist eine Test-Nachricht vom BackupsToNAS System.\n\nKonfiguration funktioniert korrekt.", "plain", "utf-8")
msg["Subject"] = "✅ BackupsToNAS – Test-E-Mail"
msg["From"] = conf["SMTP_USER"] or conf["EMAIL_TO"]
msg["To"] = conf["EMAIL_TO"]

try:
    with smtplib.SMTP(conf["SMTP_HOST"], int(conf["SMTP_PORT"])) as s:
        s.ehlo()
        s.starttls()
        s.ehlo()
        if conf["SMTP_USER"] and conf["SMTP_PASS"]:
            s.login(conf["SMTP_USER"], conf["SMTP_PASS"])
        s.send_message(msg)
    print(json.dumps({"ok": True}))
except Exception as e:
    print(json.dumps({"ok": False, "error": str(e)}))
