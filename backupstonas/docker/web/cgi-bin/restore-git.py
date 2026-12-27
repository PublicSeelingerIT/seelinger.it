#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.1
# Beschreibung: Wiederherstellung der Git-Sicherung fuers Dashboard. Aktionen: repos, dates, refs, preview (nur lesend), run (startet restore-git.sh im Hintergrund), status. Eingaben werden gegen Konfiguration und Bundle-Inhalt geprueft, nie an eine Shell uebergeben, Token wird nie ausgegeben.
import json, os, re, subprocess, sys, tempfile, urllib.parse

print("Content-Type: application/json\n")

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
CONF = os.path.join(DATA, "config", "backup.conf")
ENVF = os.path.join(DATA, "config", "git.env")
RESULT = os.path.join(DATA, "logs", "git_restore.json")
RLOG = os.path.join(DATA, "logs", "git-restore.log")
LOCK = os.environ.get("GIT_LOCK", "/tmp/git-backup.lock")
SCRIPT = os.environ.get("GIT_RESTORE_SCRIPT", "/app/scripts/restore-git.sh")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
DATE_RE = re.compile(r"^(d:\d{4}-\d{2}-\d{2}|m:\d{4}-\d{2})$")
REF_RE = re.compile(r"^refs/(heads|tags)/[A-Za-z0-9._/-]{1,200}$")
GENV = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*",
            GIT_TERMINAL_PROMPT="0", GIT_HTTP_LOW_SPEED_LIMIT="1000", GIT_HTTP_LOW_SPEED_TIME="30")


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


conf = read_kv(CONF)
env = read_kv(ENVF)
TARGET = conf.get("GIT_TARGET", "/share/Backup/repo-backups")
REPOS = {}
for e in conf.get("GIT_REPOS", "").split():
    n, _, u = e.partition("|")
    if NAME_RE.match(n) and u:
        REPOS[n] = u


def bundle_path(repo, date):
    kind, _, val = date.partition(":")
    sub = os.path.join("bundles", val) if kind == "d" else os.path.join("monthly", val, "bundles")
    p = os.path.realpath(os.path.join(TARGET, sub, repo + ".bundle"))
    root = os.path.realpath(TARGET)
    if not p.startswith(root + os.sep) or not os.path.isfile(p):
        return None
    return p


def heads(bundle):
    r = subprocess.run(["git", "bundle", "list-heads", bundle], capture_output=True, text=True, env=GENV, timeout=60)
    out = []
    if r.returncode == 0:
        for line in r.stdout.splitlines():
            h, _, ref = line.partition(" ")
            if re.fullmatch(r"[0-9a-f]{40}", h) and REF_RE.match(ref) and ".." not in ref and "//" not in ref \
                    and not ref.endswith(("/", ".lock", ".")) and "/." not in ref:
                out.append((h, ref))
    return out


def running():
    try:
        os.kill(int(open(os.path.join(LOCK, "pid")).read().strip()), 0)
        return True
    except Exception:
        return False


def info(repo, h):
    m = os.path.join(TARGET, "mirrors", repo + ".git")
    if os.path.isdir(m):
        r = subprocess.run(["git", "-C", m, "log", "-1", "--format=%cs\t%s", h], capture_output=True, text=True, env=GENV, timeout=20)
        if r.returncode == 0 and "\t" in r.stdout:
            d, s = r.stdout.strip().split("\t", 1)
            return d, s[:120]
    return "", ""


def token_for(env, repo):
    """Token je Repo: GIT_TOKEN_<NAME> (gross, Sonderzeichen -> _), sonst GIT_TOKEN."""
    return env.get("GIT_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", repo.upper())) or env.get("GIT_TOKEN") or ""


def with_askpass(repo):
    """Temporaere GIT_ASKPASS-Datei (Token nur aus der Umgebung), None wenn kein Token."""
    tok = token_for(env, repo)
    if not tok:
        return None, GENV
    fd, p = tempfile.mkstemp(prefix="askpass")
    os.write(fd, b'#!/bin/sh\ncase "$1" in\n  Username*) echo x-access-token ;;\n  *) echo "$GIT_TOKEN" ;;\nesac\n')
    os.close(fd)
    os.chmod(p, 0o700)
    return p, dict(GENV, GIT_ASKPASS=p, GIT_TOKEN=tok)


method = os.environ.get("REQUEST_METHOD", "GET")
raw = sys.stdin.read(int(os.environ.get("CONTENT_LENGTH", 0))) if method == "POST" else os.environ.get("QUERY_STRING", "")
P = urllib.parse.parse_qs(raw, keep_blank_values=True)
action = P.get("action", [""])[0]
repo = P.get("repo", [""])[0]
date = P.get("date", [""])[0]

try:
    if action == "repos":
        reply({"repos": sorted(REPOS), "token_present": all(token_for(env, n) for n in REPOS) and bool(REPOS),
               "tokens": dict((n, bool(token_for(env, n))) for n in REPOS), "target": TARGET})

    if action == "status":
        res = {}
        try:
            res = json.load(open(RESULT))
        except Exception:
            pass
        tail = []
        if os.path.exists(RLOG):
            tail = [l.rstrip() for l in open(RLOG, encoding="utf-8", errors="replace").readlines()[-60:]]
        reply({"running": running(), "result": res, "log_tail": tail})

    if action in ("dates", "refs", "preview", "run") and repo not in REPOS:
        reply({"ok": False, "error": "Unbekanntes Repository."})

    if action == "dates":
        out = []
        bd = os.path.join(TARGET, "bundles")
        for d in sorted(os.listdir(bd)) if os.path.isdir(bd) else []:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and bundle_path(repo, "d:" + d):
                out.append({"key": "d:" + d, "label": d + " (Tagesstand)"})
        md = os.path.join(TARGET, "monthly")
        for m in sorted(os.listdir(md)) if os.path.isdir(md) else []:
            if re.fullmatch(r"\d{4}-\d{2}", m) and bundle_path(repo, "m:" + m):
                out.append({"key": "m:" + m, "label": m + " (Monatsstand)"})
        out.sort(key=lambda x: x["key"][2:], reverse=True)
        reply({"dates": out})

    if action in ("refs", "preview", "run"):
        if not DATE_RE.match(date):
            reply({"ok": False, "error": "Ungueltiges Datum."})
        bp = bundle_path(repo, date)
        if not bp:
            reply({"ok": False, "error": "Fuer dieses Datum gibt es kein Bundle."})
        hs = dict((ref, h) for h, ref in heads(bp))
        if not hs:
            reply({"ok": False, "error": "Das Bundle ist leer oder nicht lesbar."})

    if action == "refs":
        out = []
        for ref, h in sorted(hs.items()):
            d, s = info(repo, h)
            out.append({"ref": ref, "kind": "Branch" if ref.startswith("refs/heads/") else "Tag",
                        "name": ref.split("/", 2)[2], "hash": h[:10], "date": d, "subject": s})
        reply({"ok": True, "refs": out})

    sel = P.get("ref", [])
    if action in ("preview", "run"):
        if len(sel) > 500 or any(r not in hs for r in sel):
            reply({"ok": False, "error": "Unbekannte Auswahl."})

    if action == "preview":
        mirror = os.path.join(TARGET, "mirrors", repo + ".git")
        ap, genv = with_askpass(repo)
        try:
            out = []
            for ref in sel:
                r = subprocess.run(["git", "ls-remote", REPOS[repo], ref], capture_output=True, text=True, env=genv, timeout=60)
                if r.returncode != 0:
                    reply({"ok": False, "error": "GitHub nicht erreichbar oder Zugang abgelehnt (Token pruefen)."})
                remote = r.stdout.split("\t")[0].strip() if r.stdout.strip() else ""
                h = hs[ref]
                if not remote:
                    st, txt = "new", "Fehlt auf GitHub, wird angelegt."
                elif remote == h:
                    st, txt = "same", "Unveraendert, nichts zu tun."
                else:
                    ff = subprocess.run(["git", "-C", mirror, "merge-base", "--is-ancestor", remote, h],
                                        capture_output=True, env=GENV, timeout=30)
                    if ff.returncode == 0:
                        st, txt = "ff", "GitHub ist aelter, wird vorgespult."
                    else:
                        st, txt = "branch", "GitHub ist weiter oder anders, wird NICHT ueberschrieben: Ablage als restore/-Kopie."
                out.append({"ref": ref, "status": st, "text": txt})
            reply({"ok": True, "items": out})
        finally:
            if ap:
                os.unlink(ap)

    if action == "run":
        mode = P.get("mode", [""])[0]
        if mode not in ("github", "nas"):
            reply({"ok": False, "error": "Ungueltiges Ziel."})
        if mode == "github":
            if not token_for(env, repo):
                reply({"ok": False, "error": "Kein GitHub-Token fuer dieses Repo hinterlegt."})
            if not sel:
                reply({"ok": False, "error": "Nichts ausgewaehlt."})
        if running():
            reply({"ok": False, "error": "Sicherung oder Wiederherstellung laeuft bereits."})
        fd, refsf = tempfile.mkstemp(prefix="git_restore_refs.", dir=os.path.join(DATA, "logs"))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(sel) + ("\n" if sel else ""))
        subprocess.Popen(["/bin/sh", SCRIPT, repo, date, mode, refsf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        reply({"ok": True})

    reply({"ok": False, "error": "Unbekannte Aktion."})
except SystemExit:
    raise
except Exception as e:
    reply({"ok": False, "error": "Fehler: " + str(e)[:200]})
