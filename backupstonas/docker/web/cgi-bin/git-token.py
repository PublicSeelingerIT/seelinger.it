#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 1.1
# Beschreibung: GitHub-Token je Repository pruefen und hinterlegen (Dashboard, Git-Sicherung -> "Token eintragen").
#   Eingabe: repo Pflicht "Repository" (Name aus GIT_REPOS), token Pflicht "GitHub-Token".
#            action=check Optional: nur pruefen, ob das Repository ohne Token oder mit dem hinterlegten Token lesbar ist (Antwort "private" = Token noetig).
#   Ablauf in Kurzfassung:
#     Pruefung:      Repo bekannt, Zeichen und Laenge, danach Probezugriff auf GitHub (git ls-remote) mit genau diesem Token.
#     Durchfuehrung: nur nach erfolgreicher Probe als GIT_TOKEN_<NAME> in config/git.env (Rechte 600), andere Zeilen bleiben unveraendert.
#     Ergebnis:      JSON ok/Fehlertext. Der Token steht nie in Befehlszeile, Protokoll oder Antwort.
import fcntl, json, os, re, subprocess, sys, tempfile, urllib.parse

print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
ENVF = os.path.join(DATA, "config", "git.env")


def reply(ok, msg):
    print(json.dumps({"ok": ok, "error" if not ok else "message": msg}, ensure_ascii=False))
    raise SystemExit


if os.environ.get("REQUEST_METHOD") != "POST":
    reply(False, "Nur per POST erlaubt.")
P = urllib.parse.parse_qs(sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0) or 0)), keep_blank_values=True)
name, token = P.get("repo", [""])[0], P.get("token", [""])[0].strip()
repos = {}
for line in open(CONF, encoding="utf-8", errors="replace") if os.path.exists(CONF) else []:
    if line.startswith("GIT_REPOS="):
        for e in line.split("=", 1)[1].strip().strip('"').split():
            n, _, u = e.partition("|")
            repos[n] = u
if name not in repos:
    reply(False, "Unbekanntes Repository.")
url = repos[name]
if not re.match(r"https://", url):
    reply(False, "Tokens gibt es nur für HTTPS-Adressen.")
key = "GIT_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", name.upper())


def probe(tok):
    """Lesezugriff testen: None = ok, sonst Fehlertext. Der Token steht nur in der Umgebung dieses einen Aufrufs."""
    ask = tempfile.NamedTemporaryFile("w", prefix="btn-ask-", delete=False)
    try:
        ask.write('#!/bin/sh\ncase "$1" in Username*) echo x-access-token ;; *) echo "$GIT_ASKPASS_TOKEN" ;; esac\n')
        ask.close()
        os.chmod(ask.name, 0o700)
        env = dict(os.environ, GIT_ASKPASS=ask.name if tok else "/bin/false", GIT_ASKPASS_TOKEN=tok, GIT_TERMINAL_PROMPT="0")
        try:
            r = subprocess.run(["git", "-c", "credential.helper=", "ls-remote", "--heads", url], capture_output=True, text=True, env=env, timeout=40, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return "GitHub antwortet nicht."
    finally:
        os.unlink(ask.name)
    if r.returncode == 0:
        return None
    if re.search(r"Could not resolve|Failed to connect|timed out", r.stderr):
        return "GitHub ist nicht erreichbar."
    return "GitHub lehnt den Token für dieses Repository ab. Bitte prüfen: Repository ausgewählt, Recht „Contents: Read-only“, nicht abgelaufen."


if P.get("action", [""])[0] == "check":
    have = {}
    for l in open(ENVF, encoding="utf-8") if os.path.exists(ENVF) else []:
        k, _, v = l.partition("=")
        have[k.strip()] = v.strip().strip('"')
    stored = have.get(key) or have.get("GIT_TOKEN") or ""
    err = probe("")
    if err and stored:
        err = probe(stored)
    if err and "lehnt" not in err:
        reply(False, err)
    print(json.dumps({"ok": True, "private": bool(err)}))
    raise SystemExit
if not re.fullmatch(r"[A-Za-z0-9_]{20,255}", token):
    reply(False, "Das sieht nicht nach einem GitHub-Token aus (beginnt mit github_pat_ oder ghp_).")
err = probe(token)
if err:
    reply(False, err)

lock = open(os.path.join(DATA, "config", ".conf.lock"), "w")
fcntl.flock(lock, fcntl.LOCK_EX)
lines = open(ENVF, encoding="utf-8").read().splitlines() if os.path.exists(ENVF) else []
lines = [l for l in lines if l.split("=", 1)[0].strip() != key] + ['%s="%s"' % (key, token)]
fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(ENVF))
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
os.chmod(tmp, 0o600)
os.replace(tmp, ENVF)
reply(True, "Token geprüft und gespeichert.")
