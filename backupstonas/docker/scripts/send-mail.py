#!/usr/bin/env python3
# Ersteller Torsten Seelinger
# Datum 2026-09-09
# Version 2.8
# Ab 2.8: Abschnitte "Kopie ausser Haus" und "Andere Sicherungen" im Admin-Report.
# Ab 2.5: IMAP-Abschnitt im Admin-Report (imap_status.json) und Hinweis-Mail an den Admin (--notice <Code> <Text>, z. B. Sperre des IMAP-Vaults).
import html as _html, os, sys, smtplib, json, re, time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication

DATA_DIR = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA_DIR, "config", "backup.conf")
STATUS_FILE = os.path.join(DATA_DIR, "logs", "status.json")
LOG_FILE = os.path.join(DATA_DIR, "logs", "backup.log")
IMAP_STATUS_FILE = os.path.join(DATA_DIR, "logs", "imap_status.json")
NOTICE_TITLES = {"vault_lockout": "Vault: zu viele Fehlversuche beim Entsperren",
                 "web_lockout": "Dashboard: zu viele Fehlversuche bei der Anmeldung",
                 "vault_locked": "Bitte einmal anmelden (Neustart)",
                 "app_expiring": "App-Geheimnis läuft ab",
                 "copy_error": "Kopie außer Haus: Fehler",
                 "copy_partial": "Kopie außer Haus ist unvollständig",
                 "copy_old": "Kopie außer Haus ist veraltet",
                 "copy_shrunk": "Freigabe plötzlich viel kleiner",
                 "target_full": "Cloud-Speicher fast voll",
                 "foreign_old": "Andere Sicherungen sind veraltet",
                 "device_old": "Handy: Es kommt nichts mehr an",
                 "share_new": "Freigabe der NAS wird nicht gesichert"}
NOTICE_HINTS = {"vault_locked": "Diese Mail kommt nach jedem Neustart der NAS oder des Containers.",
                "app_expiring": "Diese Mail kommt 30 und 7 Tage vor dem Ablauf und am Ablauftag.",
                "copy_error": "Es wird stündlich neu versucht. Diese Mail kommt höchstens einmal am Tag.",
                "copy_partial": "Diese Mail kommt höchstens alle drei Tage.",
                "copy_old": "Diese Mail kommt höchstens alle drei Tage.",
                "copy_shrunk": "Die alten Stände werden nicht aufgeräumt, solange das so ist.",
                "target_full": "Diese Mail kommt höchstens alle drei Tage.",
                "foreign_old": "BackupsToNAS beobachtet diese Sicherungen nur. Diese Mail kommt höchstens alle drei Tage.",
                "device_old": "Diese Mail kommt höchstens alle drei Tage.",
                "share_new": "Diese Mail kommt höchstens alle drei Tage."}

SEELINGER_LOGO = """
<table cellpadding="0" cellspacing="0" border="0" width="100%"
  style="background:linear-gradient(135deg,#1a1d2e 0%,#0f1117 100%);border-radius:12px 12px 0 0">
  <tr>
    <td style="padding:20px 28px">
      <table cellpadding="0" cellspacing="0" border="0">
        <tr>
          <td style="padding-right:12px;vertical-align:middle">
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="36" height="36">
              <ellipse cx="50" cy="50" rx="38" ry="15" transform="rotate(-26 50 50)"
                fill="none" stroke="#FFFFFF" stroke-width="3.5" opacity="0.4"/>
              <path d="M68 34 C68 24 60 18 50 18 C40 18 32 24 32 33 C32 42 40 46 50 49 C60 52 68 56 68 66 C68 76 60 82 50 82 C40 82 32 76 32 66"
                fill="none" stroke="#FFFFFF" stroke-width="10" stroke-linecap="round"/>
              <circle cx="80" cy="34" r="6" fill="#14B8D4"/>
            </svg>
          </td>
          <td style="vertical-align:middle;padding-right:16px">
            <span style="font-size:20px;font-weight:700;color:#ffffff;font-family:sans-serif;letter-spacing:-0.3px">
              Seelinger<span style="color:#14B8D4">.IT</span>
            </span>
          </td>
          <td style="padding:0 16px;vertical-align:middle">
            <div style="width:1px;height:24px;background:rgba(255,255,255,0.2)"></div>
          </td>
          <td style="vertical-align:middle">
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="28" height="28" style="margin-right:8px;vertical-align:middle">
              <defs><linearGradient id="od" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#28A8E8"/><stop offset="100%" stop-color="#0078D4"/>
              </linearGradient></defs>
              <path d="M13 48c-5 0-9-4-9-9 0-4.5 3.2-8.2 7.5-8.9C12.2 26.8 16.7 24 22 24c3.2 0 6.1 1.2 8.3 3.1C32 23 36.2 20 41 20c7.2 0 13 5.8 13 13 0 .7-.1 1.4-.2 2.1C57.6 36.5 60 40 60 44c0 5.5-4.5 10-10 10H13z" fill="url(#od)"/>
            </svg>
            <span style="font-size:14px;font-weight:600;color:rgba(255,255,255,0.8);font-family:sans-serif;vertical-align:middle">BackupsToNAS</span>
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
"""

FOOTER_HTML = """
<table cellpadding="0" cellspacing="0" border="0" width="100%"
  style="background:#1a1d2e;border-radius:0 0 12px 12px;margin-top:0">
  <tr>
    <td style="padding:14px 28px;text-align:center;color:#64748b;font-size:11px;font-family:sans-serif">
      OneDrive &nbsp;·&nbsp; Backup &nbsp;·&nbsp; Seelinger<span style="color:#14B8D4">.IT</span>
    </td>
  </tr>
</table>
"""

def load_conf():
    d = {
        "ACCOUNT_COUNT": "1",
        "ACCOUNT_1_NAME": "OneDrive", "ACCOUNT_1_REMOTE": "onedrive",
        "ACCOUNT_1_TARGET": "/share/Backup/OneDrive", "ACCOUNT_1_FOLDERS": "Dokumente",
        "ACCOUNT_1_EMAIL": "", "ACCOUNT_1_CRYPT": "0",
        "ADMIN_EMAIL": "",
        "SMTP_HOST": "", "SMTP_PORT": "587", "SMTP_USER": "", "SMTP_PASS": "",
        "EMAIL_ON_ERROR": "0",
    }
    if os.path.exists(CONF):
        for line in open(CONF):
            line = line.strip()
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                d[k.strip()] = v.strip().strip('"')
    return d

def load_status():
    if os.path.exists(STATUS_FILE):
        try:
            return json.load(open(STATUS_FILE))
        except:
            pass
    return {"status": "unknown", "last_run": "-", "duration_sec": 0, "accounts": []}

def get_log_errors(start_marker=None):
    errors = []
    summary = []
    if not os.path.exists(LOG_FILE):
        return summary, errors
    lines = open(LOG_FILE, encoding="utf-8", errors="replace").readlines()
    start_idx = 0
    if start_marker:
        for i, l in enumerate(lines):
            if start_marker in l:
                start_idx = i
    else:
        for i, l in enumerate(lines):
            if "=== Backup Start" in l:
                start_idx = i
    section = [l.rstrip() for l in lines[start_idx:]]
    for l in section:
        if any(k in l for k in ("Transferred:", "Checks:", "Elapsed time:", "=== Backup", "--- Account")):
            summary.append(l)
        if "FEHLER" in l or "CRITICAL" in l or ("ERROR" in l and "level" not in l.lower()):
            errors.append(l)
    return summary, errors

def extract_account_log(idx):
    if not os.path.exists(LOG_FILE):
        return ""
    lines = open(LOG_FILE, encoding="utf-8", errors="replace").readlines()
    start_marker = f"--- Account {idx}:"
    end_marker = f"--- Account {idx} Ende:"
    start_idx = -1
    for i, l in enumerate(lines):
        if start_marker in l:
            start_idx = i
    if start_idx == -1:
        return ""
    end_idx = len(lines)
    for i in range(start_idx + 1, len(lines)):
        if end_marker in lines[i]:
            end_idx = i + 1
            break
    return "".join(lines[start_idx:end_idx])

def parse_folder_stats(log_text):
    import re
    folders = []
    current = None
    for line in log_text.splitlines():
        m = re.search(r'Sync: [^:\s]+:(.*?) -> ', line)
        if m:
            if current:
                folders.append(current)
            current = {"folder": m.group(1), "transferred": "0 B", "checks": "0", "elapsed": "-"}
            continue
        if current is None:
            continue
        m = re.search(r'Transferred:\s+([\d.]+ \w+)\s*/', line)
        if m:
            current["transferred"] = m.group(1)
            continue
        m = re.search(r'Checks:\s+(\d+)\s*/\s*\d+', line)
        if m:
            current["checks"] = m.group(1)
            continue
        m = re.search(r'Elapsed time:\s+(\S+)', line)
        if m:
            current["elapsed"] = m.group(1)
    if current:
        folders.append(current)
    return folders

def fmt_duration(secs):
    secs = int(secs)
    m, s = divmod(secs, 60)
    return f"{m}m {s}s" if m else f"{s}s"

def folders_text(raw):
    """Ordnerauswahl eines Kontos fuer den Bericht ("*" = alles)."""
    names = [x for x in raw.split('|') if x] if '|' in raw else raw.split()
    return 'alle, auch künftige' if names == ['*'] else _html.escape(', '.join(names)) or '-'

def note_html(note):
    return f'<div style="background:#fffbeb;border:1px solid #fcd34d;border-radius:6px;padding:10px 12px;font-family:sans-serif;font-size:12px;color:#92400e;margin-top:10px;line-height:1.6">{_html.escape(note)}</div>' if note else ''

def status_badge(st):
    if st == "ok":
        return '<span style="background:#dcfce7;color:#16a34a;border:1px solid #86efac;padding:3px 10px;border-radius:12px;font-size:12px;font-weight:700;font-family:sans-serif">✓ OK</span>'
    return '<span style="background:#fee2e2;color:#dc2626;border:1px solid #fca5a5;padding:3px 10px;border-radius:12px;font-size:12px;font-weight:700;font-family:sans-serif">✗ Fehler</span>'

def send_html_mail(smtp_cfg, to_addr, subject, html_body, filename="backup-report.html", log_text=None):
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = smtp_cfg["SMTP_USER"] or to_addr
    msg["To"] = to_addr
    msg.attach(MIMEText("BackupsToNAS-Report als HTML-Anhang beigefügt.", "plain", "utf-8"))
    attachment = MIMEApplication(html_body.encode("utf-8"), Name=filename)
    attachment["Content-Disposition"] = f'attachment; filename="{filename}"'
    msg.attach(attachment)
    if log_text:
        log_att = MIMEApplication(log_text.encode("utf-8"), Name="report.txt")
        log_att["Content-Disposition"] = 'attachment; filename="report.txt"'
        msg.attach(log_att)
    with smtplib.SMTP(smtp_cfg["SMTP_HOST"], int(smtp_cfg["SMTP_PORT"])) as s:
        s.ehlo(); s.starttls(); s.ehlo()
        if smtp_cfg["SMTP_USER"] and smtp_cfg["SMTP_PASS"]:
            s.login(smtp_cfg["SMTP_USER"], smtp_cfg["SMTP_PASS"])
        s.send_message(msg)

def build_account_html(acc_info, acc_folders, log_text, errors):
    st = acc_info.get("status", "unknown")
    icon = "✅" if st == "ok" else "❌"
    rows_html = f"""
    <tr>
      <td style="padding:10px 14px;color:#64748b;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0;white-space:nowrap">Status</td>
      <td style="padding:10px 14px;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0">{status_badge(st)}</td>
    </tr>
    <tr>
      <td style="padding:10px 14px;color:#64748b;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0">Zeitpunkt</td>
      <td style="padding:10px 14px;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0;color:#0f172a">{acc_info.get('last_run','-')}</td>
    </tr>
    <tr>
      <td style="padding:10px 14px;color:#64748b;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0">Dauer</td>
      <td style="padding:10px 14px;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0;color:#0f172a">{fmt_duration(acc_info.get('duration_sec',0))}</td>
    </tr>
    <tr>
      <td style="padding:10px 14px;color:#64748b;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0">Ordner</td>
      <td style="padding:10px 14px;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0;color:#0f172a">{folders_text(acc_folders)} ({acc_info.get('folders_count',0)} gesichert)</td>
    </tr>
    <tr>
      <td style="padding:10px 14px;color:#64748b;font-size:13px;font-family:sans-serif">Remote</td>
      <td style="padding:10px 14px;font-size:13px;font-family:sans-serif;color:#0f172a">{acc_info.get('remote','')}</td>
    </tr>
    """
    summary_html = note_html(acc_info.get("note", ""))
    folder_stats = parse_folder_stats(log_text)
    if folder_stats:
        th = '<th style="padding:8px 12px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0;background:#f8fafc">'
        td = 'style="padding:8px 12px;font-size:12px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0"'
        folder_rows = "".join(
            f'<tr><td {td}>{_html.escape(f["folder"])}</td><td {td}>{f["transferred"]}</td><td {td}>{f["checks"]}</td><td {td}>{f["elapsed"]}</td></tr>'
            for f in folder_stats
        )
        summary_html += f"""
        <div style="margin:20px 0 8px;font-weight:600;font-size:13px;font-family:sans-serif;color:#475569;text-transform:uppercase;letter-spacing:0.5px">Ordner-Übersicht</div>
        <table cellpadding="0" cellspacing="0" border="0" width="100%" style="border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;border-collapse:collapse">
          <thead><tr>{th}Ordner</th>{th}Übertragen</th>{th}Geprüft</th>{th}Dauer</th></tr></thead>
          <tbody>{folder_rows}</tbody>
        </table>
        """
    errors_html = ""
    if errors:
        err_lines = "".join(f'<div style="margin:2px 0">{_html.escape(l)}</div>' for l in errors)
        errors_html = f"""
        <div style="margin:16px 0 8px;font-weight:600;font-size:13px;font-family:sans-serif;color:#dc2626;text-transform:uppercase;letter-spacing:0.5px">Fehler</div>
        <div style="background:#fff5f5;border:1px solid #fca5a5;border-radius:8px;padding:14px;font-family:monospace;font-size:11px;color:#dc2626;line-height:1.6">{err_lines}</div>
        """
    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8"></head><body style="margin:0;padding:20px;background:#f1f5f9">
<div style="max-width:600px;margin:0 auto">
{SEELINGER_LOGO}
<div style="background:#ffffff;padding:28px;border:1px solid #e2e8f0;border-top:none">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:20px">
    <span style="font-size:28px">{icon}</span>
    <div>
      <div style="font-size:20px;font-weight:700;color:#0f172a;font-family:sans-serif">{acc_info.get('name','Backup')}</div>
      <div style="font-size:13px;color:#64748b;font-family:sans-serif">BackupsToNAS-Report</div>
    </div>
  </div>
  <table cellpadding="0" cellspacing="0" border="0" width="100%"
    style="border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;border-collapse:collapse">
    {rows_html}
  </table>
  {summary_html}
  {errors_html}
</div>
{FOOTER_HTML}
</div></body></html>"""


IMAP_LABEL = {"ok": ("#16a34a", "#dcfce7", "✓ OK"), "error": ("#dc2626", "#fee2e2", "✗ Fehler"),
              "locked": ("#a16207", "#fef9c3", "🔒 Wartet auf Anmeldung")}

def build_imap_html(conf):
    """IMAP-Abschnitt fuer den Admin-Report: (html, Anzahl Probleme). Leer, wenn keine IMAP-Konten eingerichtet sind."""
    try:
        n = int(conf.get("IMAP_COUNT", "0") or 0)
    except ValueError:
        n = 0
    if n <= 0:
        return "", 0
    try:
        st = json.load(open(IMAP_STATUS_FILE, encoding="utf-8"))
    except Exception:
        st = {"accounts": {}}
    res = st.get("accounts", {}) if isinstance(st.get("accounts"), dict) else {}
    rows, bad, locked = "", 0, False
    for i in range(1, min(n, 50) + 1):
        if conf.get("IMAP_%d_ENABLED" % i, "1") == "0":
            continue
        r = res.get(conf.get("IMAP_%d_ID" % i, ""), {})
        state = r.get("status", "never")
        if state != "ok":
            bad += 1
        locked = locked or state == "locked"
        fg, bg, label = IMAP_LABEL.get(state, ("#64748b", "#f1f5f9", "Noch kein Lauf"))
        rows += (f'<tr><td style="padding:10px 14px;font-size:13px;font-family:sans-serif;font-weight:600;color:#0f172a;border-bottom:1px solid #e2e8f0">'
                 f'{_html.escape(conf.get("IMAP_%d_ADDRESS" % i, ""))}</td>'
                 f'<td style="padding:10px 14px;border-bottom:1px solid #e2e8f0"><span style="background:{bg};color:{fg};padding:3px 10px;border-radius:12px;font-size:12px;font-weight:700;font-family:sans-serif">{label}</span></td>'
                 f'<td style="padding:10px 14px;font-size:13px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0">{_html.escape(str(r.get("last_run", "-")))}</td>'
                 f'<td style="padding:10px 14px;font-size:13px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0">{int(r.get("new", 0) or 0)}</td>'
                 f'<td style="padding:10px 14px;font-size:12px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0">{_html.escape(str(r.get("message", "")))}</td></tr>')
    if not rows:
        return "", 0
    warn = ""
    if locked:
        warn = ('<div style="background:#fef9c3;border:1px solid #fde047;border-radius:8px;padding:12px 14px;font-size:13px;font-family:sans-serif;color:#713f12;margin-bottom:12px">'
                '<b>IMAP-Sicherung pausiert:</b> Der Passwort-Vault ist gesperrt (z. B. nach einem Neustart der NAS oder des Containers). '
                'Bitte einmal am Dashboard anmelden, das entsperrt ihn.</div>')
    th = 'style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0"'
    html = f"""
  <div style="font-weight:600;font-size:13px;font-family:sans-serif;color:#475569;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:12px">E-Mail-Postfächer (IMAP)</div>
  {warn}
  <table cellpadding="0" cellspacing="0" border="0" width="100%" style="border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;border-collapse:collapse;margin-bottom:24px">
    <thead><tr style="background:#f8fafc"><th {th}>Postfach</th><th {th}>Status</th><th {th}>Zeitpunkt</th><th {th}>Neu</th><th {th}>Hinweis</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>"""
    return html, bad

def build_copy_html():
    """Abschnitte "Kopie ausser Haus" und "Andere Sicherungen" fuer den Admin-Report: (html, Anzahl Probleme)."""
    try:
        import cloud_copy as cc
        st, todo = cc.state()["shares"], cc.plan()
        items = [i for i in cc.watch()["items"] if i["state"] not in ("ignored", "wait")]
    except Exception:
        return "", 0
    td = 'style="padding:10px 14px;font-size:13px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0"'
    cap = 'style="font-weight:600;font-size:13px;font-family:sans-serif;color:#475569;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:12px"'
    tab = '<table cellpadding="0" cellspacing="0" border="0" width="100%" style="border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;border-collapse:collapse;margin-bottom:24px"><tbody>'
    pill = lambda fg, bg, t: f'<span style="background:{bg};color:{fg};padding:3px 10px;border-radius:12px;font-size:12px;font-weight:700;font-family:sans-serif;white-space:nowrap">{t}</span>'
    GOOD, WARN, BAD = ("#16a34a", "#dcfce7"), ("#a16207", "#fef9c3"), ("#dc2626", "#fee2e2")
    bad, out = 0, ""
    if todo:
        rows = ""
        for s in sorted(todo, key=str.lower):
            e = st.get(s, {})
            late = cc.age(e.get("last_ok")) > 3 * 86400
            c, t = (BAD, "Fehler") if e.get("status") == "error" else (WARN, "Noch keine Kopie") if not e.get("last_ok") else (BAD, "Veraltet") if late else (BAD, "Unvollständig") if e.get("status") == "partial" else (WARN, "Hinweis") if e.get("status") == "warn" else (GOOD, "OK")
            bad += c is BAD
            rows += f'<tr><td {td}><b>{_html.escape(s)}</b></td><td {td}>{pill(*c, t)}</td><td {td}>{_html.escape(e.get("last_ok") or "-")}</td><td {td}>{_html.escape(e.get("message") or "")}</td></tr>'
        out += f'<div {cap}>Kopie außer Haus</div>{tab}{rows}</tbody></table>'
    old = [i for i in items if i["state"] != "ok"]
    if items:
        bad += len(old)
        rows = "".join(f'<tr><td {td}><b>{_html.escape(i["title"])}</b></td><td {td}>{pill(*BAD, "Fehlt" if i["state"] == "missing" else "Veraltet")}</td><td {td}>{time.strftime("%d.%m.%Y %H:%M", time.localtime(i["ts"])) if i["ts"] else "-"}</td></tr>' for i in old)
        rows = rows or f'<tr><td {td}>Alle {len(items)} beobachteten Sicherungen sind frisch.</td><td {td}>{pill(*GOOD, "OK")}</td></tr>'
        out += f'<div {cap}>Andere Sicherungen (Proxmox, PBS, Veeam, Handy)</div>{tab}{rows}</tbody></table>'
    return out, bad

def send_notice(smtp_cfg, admin_email, code, text):
    title = NOTICE_TITLES[code]
    body = (f'<html><body style="font-family:sans-serif;background:#f1f5f9;padding:24px"><div style="max-width:640px;margin:0 auto;background:#fff;border-radius:12px;padding:24px">'
            f'<h2 style="margin:0 0 12px;font-size:18px;color:#0f172a">⚠️ {_html.escape(title)}</h2>'
            f'<p style="font-size:14px;color:#334155;line-height:1.6">{_html.escape(text)}</p>'
            f'<p style="font-size:12px;color:#64748b">{_html.escape(NOTICE_HINTS.get(code, "Wenn das nicht Sie waren: Zugänge der NAS prüfen und das Master-Passwort ändern."))}</p></div></body></html>')
    send_html_mail(smtp_cfg, admin_email, "⚠️ BackupsToNAS – " + title, body, "hinweis.html")

def build_admin_html(status, conf):
    imap_html, _ = build_imap_html(conf)
    copy_html, copy_bad = build_copy_html()
    accounts = status.get("accounts", [])
    total = len(accounts)
    errors_count = sum(1 for a in accounts if a.get("status") != "ok") + copy_bad
    global_ok = errors_count == 0

    overall_badge = (
        '<span style="background:#dcfce7;color:#16a34a;border:1px solid #86efac;padding:4px 14px;border-radius:14px;font-size:13px;font-weight:700;font-family:sans-serif">✓ Alle OK</span>'
        if global_ok else
        f'<span style="background:#fee2e2;color:#dc2626;border:1px solid #fca5a5;padding:4px 14px;border-radius:14px;font-size:13px;font-weight:700;font-family:sans-serif">✗ {errors_count} {"Problem" if errors_count == 1 else "Probleme"}</span>'
    )

    rows = ""
    for a in accounts:
        st = a.get("status", "unknown")
        bg = "#f0fdf4" if st == "ok" else "#fff5f5"
        rows += f"""
        <tr style="background:{bg}">
          <td style="padding:12px 14px;font-size:13px;font-family:sans-serif;font-weight:600;color:#0f172a;border-bottom:1px solid #e2e8f0">{conf.get('ACCOUNT_%s_ONEDRIVE_EMAIL' % a.get('index',1), '') or a.get('name','')}</td>
          <td style="padding:12px 14px;font-size:13px;font-family:sans-serif;border-bottom:1px solid #e2e8f0">{status_badge(st)}</td>
          <td style="padding:12px 14px;font-size:13px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0">{a.get('last_run','-')}</td>
          <td style="padding:12px 14px;font-size:13px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0">{fmt_duration(a.get('duration_sec',0))}</td>
          <td style="padding:12px 14px;font-size:13px;font-family:sans-serif;color:#475569;border-bottom:1px solid #e2e8f0">{a.get('folders_count',0)} Ordner</td>
          <td style="padding:12px 14px;font-size:12px;font-family:monospace;color:#64748b;border-bottom:1px solid #e2e8f0">{a.get('email','')}</td>
        </tr>"""

    detail_sections = ""
    for a in accounts:
        idx = a.get("index", 1)
        st = a.get("status", "unknown")
        border_color = "#86efac" if st == "ok" else "#fca5a5"
        acc_conf_folders = conf.get(f"ACCOUNT_{idx}_FOLDERS", "")
        _, acc_errors = get_log_errors(f"--- Account {idx}:")
        err_html = ""
        if acc_errors:
            err_lines = "".join(f'<div style="margin:2px 0">{_html.escape(l)}</div>' for l in acc_errors)
            err_html = f'<div style="background:#fff5f5;border:1px solid #fca5a5;border-radius:6px;padding:12px;font-family:monospace;font-size:11px;color:#dc2626;margin-top:10px;line-height:1.6">{err_lines}</div>'
        detail_sections += f"""
        <div style="border:1px solid {border_color};border-radius:8px;margin-bottom:12px;overflow:hidden">
          <div style="background:#f8fafc;padding:12px 16px;font-weight:600;font-size:13px;font-family:sans-serif;color:#0f172a;display:flex;justify-content:space-between;align-items:center">
            <span>{conf.get('ACCOUNT_%s_ONEDRIVE_EMAIL' % idx, '') or a.get('name','')} <span style="color:#64748b;font-weight:400;font-size:12px">({a.get('remote','')})</span></span>
            {status_badge(st)}
          </div>
          <div style="padding:12px 16px;font-size:12px;font-family:sans-serif;color:#475569">
            Ordner: {folders_text(acc_conf_folders)} &nbsp;·&nbsp; Dauer: {fmt_duration(a.get('duration_sec',0))} &nbsp;·&nbsp; Zeitpunkt: {a.get('last_run','-')}
          </div>
          {note_html(a.get('note', ''))}
          {err_html}
        </div>"""

    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8"></head><body style="margin:0;padding:20px;background:#f1f5f9">
<div style="max-width:680px;margin:0 auto">
{SEELINGER_LOGO}
<div style="background:#ffffff;padding:28px;border:1px solid #e2e8f0;border-top:none">
  <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:20px;flex-wrap:wrap;gap:10px">
    <div>
      <div style="font-size:20px;font-weight:700;color:#0f172a;font-family:sans-serif">Admin-Gesamtreport</div>
      <div style="font-size:13px;color:#64748b;font-family:sans-serif">{status.get('last_run','-')} &nbsp;·&nbsp; {total} Account{'s' if total!=1 else ''} &nbsp;·&nbsp; Gesamt: {fmt_duration(status.get('duration_sec',0))}</div>
    </div>
    {overall_badge}
  </div>

  <table cellpadding="0" cellspacing="0" border="0" width="100%"
    style="border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;border-collapse:collapse;margin-bottom:24px">
    <thead>
      <tr style="background:#f8fafc">
        <th style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0">Account</th>
        <th style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0">Status</th>
        <th style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0">Zeitpunkt</th>
        <th style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0">Dauer</th>
        <th style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0">Ordner</th>
        <th style="padding:10px 14px;text-align:left;font-size:11px;font-family:sans-serif;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;border-bottom:1px solid #e2e8f0">E-Mail</th>
      </tr>
    </thead>
    <tbody>{rows}</tbody>
  </table>

  {imap_html}
  {copy_html}
  <div style="font-weight:600;font-size:13px;font-family:sans-serif;color:#475569;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:12px">Details pro Account</div>
  {detail_sections}
</div>
{FOOTER_HTML}
</div></body></html>"""

def main():
    args = sys.argv[1:]
    conf = load_conf()
    status = load_status()

    if not conf["SMTP_HOST"]:
        print("Kein SMTP konfiguriert.", flush=True)
        return

    smtp_cfg = {k: conf[k] for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS")}

    if len(args) == 3 and args[0] == "--notice":
        if args[1] not in NOTICE_TITLES or not conf.get("ADMIN_EMAIL", ""):
            return
        try:
            send_notice(smtp_cfg, conf["ADMIN_EMAIL"], args[1], args[2][:500])
            print("Hinweis-Mail gesendet", flush=True)
        except Exception as e:
            print(f"Hinweis-Mail Fehler: {e}", flush=True)
        return

    if "--account" in args:
        idx = int(args[args.index("--account") + 1])
        acc_name = (conf.get(f"ACCOUNT_{idx}_ONEDRIVE_EMAIL", "")
                    or conf.get(f"ACCOUNT_{idx}_NAME", "") or f"Account {idx}")
        acc_email = conf.get(f"ACCOUNT_{idx}_EMAIL", "") or conf.get("EMAIL_TO", "")
        acc_folders = conf.get(f"ACCOUNT_{idx}_FOLDERS", "")

        if not acc_email:
            print(f"Account {idx}: keine E-Mail konfiguriert.", flush=True)
            return

        # Account-Info aus status.json
        acc_info = {"name": acc_name, "status": "unknown", "last_run": "-",
                    "duration_sec": 0, "folders_count": 0,
                    "remote": conf.get(f"ACCOUNT_{idx}_REMOTE", "onedrive"), "email": acc_email}
        for a in status.get("accounts", []):
            if a.get("index") == idx:
                acc_info.update(a)
                break
        acc_info["name"] = acc_name  # Anzeige: Konto-E-Mail statt "Account N"

        if conf["EMAIL_ON_ERROR"] == "1" and acc_info["status"] == "ok":
            print(f"Account {idx}: nur Fehler-Mail aktiv, Status ok — übersprungen.", flush=True)
            return

        _, errors = get_log_errors()
        log_text = extract_account_log(idx)
        html = build_account_html(acc_info, acc_folders, log_text, errors)
        icon = "✅" if acc_info["status"] == "ok" else "❌"
        subject = f"{icon} BackupsToNAS – {acc_name} – {acc_info['last_run']} – {acc_info['status'].upper()}"

        try:
            send_html_mail(smtp_cfg, acc_email, subject, html,
                           "backup-report-" + re.sub(r"[^a-z0-9._@-]+", "-", acc_name.lower()) + ".html",
                           log_text=log_text)
            print(f"Account {idx} Mail gesendet an {acc_email}", flush=True)
        except Exception as e:
            print(f"Account {idx} Mail Fehler: {e}", flush=True)

    elif "--admin" in args:
        admin_email = conf.get("ADMIN_EMAIL", "")
        if not admin_email:
            print("Admin-E-Mail nicht konfiguriert.", flush=True)
            return

        html = build_admin_html(status, conf)
        global_st = status.get("status", "unknown")
        _, imap_bad = build_imap_html(conf)
        _, copy_bad = build_copy_html()
        icon = "✅" if global_st == "ok" and not imap_bad and not copy_bad else "❌"
        subject = f"{icon} BackupsToNAS Admin-Report – {status.get('last_run','-')} – {global_st.upper()}"
        if imap_bad:
            subject += f" – IMAP: {imap_bad} Problem(e)"
        if copy_bad:
            subject += f" – Kopien: {copy_bad} Problem(e)"

        try:
            send_html_mail(smtp_cfg, admin_email, subject, html, "backup-report-admin.html")
            print(f"Admin-Report gesendet an {admin_email}", flush=True)
        except Exception as e:
            print(f"Admin-Mail Fehler: {e}", flush=True)

    else:
        # Rückwärtskompatibilität: altes Verhalten ohne Argumente
        email_to = conf.get("EMAIL_TO", "") or conf.get("ACCOUNT_1_EMAIL", "")
        if not email_to:
            return
        if conf["EMAIL_ON_ERROR"] == "1" and status.get("status") == "ok":
            return
        summary, errors = get_log_errors()
        acc_info = {
            "name": conf.get("ACCOUNT_1_NAME", "OneDrive"),
            "status": status.get("status", "unknown"),
            "last_run": status.get("last_run", "-"),
            "duration_sec": status.get("duration_sec", 0),
            "folders_count": 0,
            "remote": conf.get("ACCOUNT_1_REMOTE", "onedrive"),
            "email": email_to,
            "index": 1,
        }
        for a in status.get("accounts", []):
            if a.get("index") == 1:
                acc_info.update(a)
                break
        html = build_account_html(acc_info, conf.get("ACCOUNT_1_FOLDERS", ""), summary, errors)
        icon = "✅" if acc_info["status"] == "ok" else "❌"
        subject = f"{icon} BackupsToNAS – {acc_info['last_run']} – {acc_info['status'].upper()}"
        try:
            send_html_mail(smtp_cfg, email_to, subject, html)
            print("Mail gesendet", flush=True)
        except Exception as e:
            print(f"Mail Fehler: {e}", flush=True)

main()
