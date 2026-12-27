#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.1
# Beschreibung: Kopiert die gewaehlten Ordner der NAS taeglich verschluesselt in einen Cloud-Speicher ("Backup to Backup") und haelt die Notfallkopie dort aktuell.
#   Eingabe:
#     tick      ohne Eingabe. Wird jede Minute gerufen: startet den faelligen Lauf, setzt unterbrochene Laeufe fort, prueft einmal taeglich auf Warnungen.
#     run       ohne Eingabe. Sofort kopieren ("Jetzt starten").
#     stop      Optional restart. Haelt einen laufenden Upload an (restart = danach mit neuen Einstellungen weiter).
#     watch     ohne Eingabe. Alter fremder Sicherungen (Proxmox, PBS, Veeam) neu bestimmen.
#     arrivals  ohne Eingabe. Nachsehen, wann in beobachteten Ordnern (z. B. Handy) zuletzt etwas ankam.
#   Ablauf in Kurzfassung:
#     Pruefung:      Auswahl und Ziel vorhanden, nicht angehalten, genug Platz am Ziel, vor dem ersten Lauf Probe-Upload.
#     Durchfuehrung: je Freigabe ein eigenes restic-Archiv. restic liest die NAS als Dienstbenutzer; die Cloud-Zugaenge kennt nur ein getrennter
#                    rclone-Prozess, der auf 127.0.0.1 mit einem Einmal-Zugang lauscht. Danach Stichprobe zurueckholen und vergleichen, Aufbewahrung.
#     Ergebnis:      logs/cloud_copy.json (Status je Freigabe, Fortschritt), Protokoll logs/cloud_copy.log ohne Geheimnisse und ohne Dateinamen.
#   Notbremse: Schrumpft eine Freigabe ploetzlich auf unter die Haelfte, bleiben alle alten Staende erhalten und es kommt eine Mail.
import calendar, contextlib, fcntl, hashlib, json, os, random, re, secrets, shutil, signal, socket, subprocess, sys, tarfile, tempfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import archive as ar  # noqa: E402
import cloud_accounts as ca  # noqa: E402
import imap_vault  # noqa: E402
import nas_scan as ns  # noqa: E402

DATA = ca.DATA
SETTINGS = os.path.join(DATA, "config", "cloud_copy.json")
STATE = os.path.join(DATA, "logs", "cloud_copy.json")
WATCH = os.path.join(DATA, "logs", "watch.json")
ARRIVED = os.path.join(DATA, "logs", "watch_folders.json")
LOG = os.path.join(DATA, "logs", "cloud_copy.log")
RUNLOCK = os.environ.get("COPY_RUNLOCK", "/tmp/cloud-copy.lock")
STOPFILE = os.environ.get("COPY_STOPFILE", "/tmp/cloud-copy.stop")
SEND_MAIL = imap_vault.SEND_MAIL
PROBE_BYTES = int(os.environ.get("COPY_PROBE_BYTES", "1000000000"))
GB = 10 ** 9
DEFAULTS = {"time": "22:00", "night_from": "22:00", "night_to": "06:00", "day_mbit": 10, "night_mbit": 0, "paused": False, "dest": {}, "repos": {}, "watch_ignore": [], "folders": []}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
OWN_SKIP = ("BackupsToNAS-Archiv", "Wiederherstellung")  # unter Backup: Notfallkopie laeuft eigens, Zurueckgeholtes wird nicht wieder gesichert
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(APP, "bau")
ENTRY = "/entrypoint.sh"
README = """NOTFALL: Die NAS ist weg

Du brauchst: diesen Ordner "Notfall", dein Master-Passwort und einen Rechner mit Linux und Internet.

1. Den ganzen Ordner "Notfall" auf den Linux-Rechner herunterladen und entpacken.
2. Docker installieren, falls es fehlt:  curl -fsSL https://get.docker.com | sudo sh
3. Im Ordner "Notfall" starten:           sudo sh notfall.sh
4. Master-Passwort eingeben.
5. Im Browser https://<Adresse dieses Rechners>:18443 oeffnen und anmelden.
6. "Wiederherstellen" > "Ordner der NAS" > Datum > Ordner waehlen.

Die Ordner mit den Daten liegen neben diesem Ordner unter "nas". Sie sind verschluesselt und werden nur ueber Schritt 6 lesbar.
Bitte dort nichts loeschen oder umbenennen.
"""
RETRY = 3600
MAX_TRY = 5
GUEST_NAMES = {}  # Klartextnamen je Gastnummer, z. B. {"100": "Webserver"}. Eingetragene Gaeste gelten als Pflicht und werden rot, wenn die Sicherung fehlt
MAX_AGE = {"guest": 50 * 3600, "pbs": 50 * 3600, "job": 80 * 3600, "config": 50 * 3600}


class CopyError(Exception):
    pass


class Stopped(Exception):
    pass


# --- Einstellungen und Status ---------------------------------------------------------------------------

def settings():
    s = dict(DEFAULTS)
    s.update({k: v for k, v in ns.read_json(SETTINGS).items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
    return s


def save_settings(**kw):
    """Nur die genannten Werte aendern (mit derselben Sperre wie alle anderen Einstellungen)."""
    with ca.conf_lock():
        s = settings()
        for k, v in kw.items():
            if k in ("time", "night_from", "night_to"):
                if not isinstance(v, str) or not TIME_RE.match(v):
                    raise ValueError("Bitte die Uhrzeit als HH:MM eintragen.")
            elif k in ("day_mbit", "night_mbit"):
                if not isinstance(v, int) or not 0 <= v <= 10000:
                    raise ValueError("Bitte eine Zahl von 0 bis 10000 eintragen (Mbit/s, 0 = ohne Grenze).")
            elif k not in DEFAULTS:
                raise ValueError("Unbekannte Einstellung.")
            s[k] = v
        ns.write_json(SETTINGS, s, 0o600)
        return s


_state_lock = threading.Lock()
TZ = os.environ.get("TZ", "Europe/Berlin")  # rclone und restic rechnen Nacht und Tag in Ortszeit


def state():
    s = ns.read_json(STATE)
    for k in ("shares", "probe", "space", "alarms"):
        if not isinstance(s.get(k), dict):
            s[k] = {}
    return s


def update(fn):
    with _state_lock, open(STATE + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        s = state()
        fn(s)
        ns.write_json(STATE, s)
        return s


def log(text):
    with contextlib.suppress(OSError):
        if os.path.exists(LOG) and os.path.getsize(LOG) > 2000000:
            os.replace(LOG, LOG + ".1")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def age(stamp):
    return ns.age_hours(stamp) * 3600


def notify(code, text, every=3 * 86400, key=None):
    """Hinweis-Mail, dieselbe Warnung hoechstens alle drei Tage."""
    key = key or code
    if age(state()["alarms"].get(key)) < every:
        return
    update(lambda s: s["alarms"].update({key: now()}))
    with contextlib.suppress(Exception):
        subprocess.run([sys.executable, SEND_MAIL, "--notice", code, text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


# --- Auswahl ---------------------------------------------------------------------------------------------

def repo_name(share):
    s = re.sub(r"[^a-z0-9]+", "-", share.lower()).strip("-")[:28]
    return "nas-" + (s if s == share.lower() else (s or "x") + "-" + hashlib.sha256(share.encode()).hexdigest()[:6])


def plan(sel=None):
    """Auswahl je Freigabe: {Freigabe: {"include": [...], "exclude": [...]}} (Pfade unterhalb von /nas)."""
    sel = sel or ns.load_selection()
    out = {}
    for kind in ("include", "exclude"):
        for r in sel[kind]:
            out.setdefault(r.split("/")[0], {"include": [], "exclude": []})[kind].append(r)
    return {s: p for s, p in out.items() if p["include"]}


def own(rel):
    p = rel.split("/")
    return p[0].lower() == "backup" and len(p) > 1 and p[1].lower() in [x.lower() for x in OWN_SKIP]


def dest_of(share, sel=None, cfg=None):
    return (cfg or settings())["dest"].get(share) or (sel or ns.load_selection())["account"]


def stores():
    d = ca.read_conf()
    return {a["remote"]: dict(a, base=ca.store_path(d, a)) for a in ca.accounts_from(d) if a["role"] in ("store", "both") and ca.REMOTE_RE.match(a["remote"])}


def glob_escape(p):
    return re.sub(r"([\\*?\[\]])", r"\\\1", p)


def exclude_args(p):
    """Abgewaehlte Ordner als restic-Muster. Liegt darin wieder etwas Gewaehltes, muss der Weg dorthin offen bleiben."""
    pats = []
    for e in sorted(p["exclude"], key=lambda x: x.count("/")):
        back = [i for i in p["include"] if i.startswith(e + "/")]
        if not back:
            pats.append(glob_escape("/nas/" + e))
            continue
        pats.append(glob_escape("/nas/" + e) + "/*")
        for i in sorted(back):
            cur = e
            for part in i[len(e) + 1:].split("/"):
                nxt = cur + "/" + part
                pats.append("!" + glob_escape("/nas/" + nxt))
                if nxt != i:
                    pats.append(glob_escape("/nas/" + nxt) + "/*")
                cur = nxt
    return [x for q in pats for x in ("--exclude", q)]


# --- Prozesse --------------------------------------------------------------------------------------------

class Stopper:
    """Beobachtet die Stopp-Datei und beendet den gerade laufenden Prozess sauber (restic und rclone reagieren auf SIGINT)."""
    def __init__(self):
        self.proc, self.reason, self.lock, self.done = None, "", threading.Lock(), threading.Event()
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        while not self.done.wait(1):
            if os.path.exists(STOPFILE) or settings()["paused"]:
                with self.lock:
                    self.reason = self.reason or "stop"
                    if self.proc and self.proc.poll() is None:
                        with contextlib.suppress(OSError):
                            self.proc.send_signal(signal.SIGINT)

    def check(self):
        if self.reason or os.path.exists(STOPFILE):
            self.reason = self.reason or "stop"
            raise Stopped()


STOP = None


def _attach(p):
    if STOP:
        with STOP.lock:
            STOP.proc = p


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rate(mbit):
    return "off" if not mbit else "%dk" % max(1, round(mbit * 1000 / 8.192))


def bwlimit(cfg):
    day, night = rate(cfg["day_mbit"]), rate(cfg["night_mbit"])
    if cfg["night_from"] == cfg["night_to"] or day == night:
        return night
    return "%s,%s %s,%s" % (cfg["night_from"], night, cfg["night_to"], day)


class Serve:
    """rclone haelt die Cloud-Zugaenge und spricht mit restic nur ueber 127.0.0.1. Benutzer und Kennwort gelten nur fuer diesen einen Prozess."""
    def __init__(self, remote, path, limit="off", wait=120):
        self.remote, self.target, self.limit, self.wait = remote, "%s:%s" % (remote, path), limit, wait

    def __enter__(self):
        self.only = ca.alone(self.remote, self.wait)  # nur bei Jottacloud von Bedeutung
        self.only.__enter__()
        try:
            return self._start()
        except BaseException:
            self.only.__exit__(None, None, None)
            raise

    def _start(self):
        self.port, self.user, self.pw = free_port(), "btn", secrets.token_urlsafe(24)
        self.err = tempfile.NamedTemporaryFile("w+", prefix="btn-serve-", suffix=".log", delete=False)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "TZ": TZ, "RCLONE_USER": self.user, "RCLONE_PASS": self.pw}
        self.p = subprocess.Popen([ca.RCLONE, "serve", "restic", self.target, "--addr", "127.0.0.1:%d" % self.port, "--config", ca.RCLONE_CONF, "--bwlimit", self.limit,
                                   "--low-level-retries", "20", "--timeout", "5m", "--contimeout", "30s"], stdin=subprocess.DEVNULL, stdout=self.err, stderr=self.err, env=env,
                                  start_new_session=True)
        for _ in range(150):
            if self.p.poll() is not None:
                why = self.why()
                self._end()
                raise CopyError(why)
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/" % self.port, timeout=3)
                break
            except urllib.error.HTTPError:
                break  # antwortet (401): bereit
            except OSError:
                time.sleep(0.2)
        else:
            self._end()
            raise CopyError("Die Verbindung zum Cloud-Speicher kam nicht zustande.")
        return self

    def why(self):
        self.err.flush()
        with open(self.err.name, encoding="utf-8", errors="replace") as f:
            tail = f.read()[-20000:]
        for pat, txt in ((r"quotaLimitReached|insufficientStorage|storageQuotaExceeded|507|no space left|disk quota|QuotaExceeded|SSH_FX_NO_SPACE|SSH_FX_QUOTA", "Der Cloud-Speicher nimmt nichts mehr an (voll)."),
                         (r"token.{0,20}expired|invalid_grant|unauthenticated|InvalidAuthenticationToken|fetch token|invalid_client", "Die Anmeldung am Cloud-Speicher ist abgelaufen. Bitte neu verbinden."),
                         (r"key mismatch|knownhosts|host key", "Der Server meldet sich mit einem anderen Fingerabdruck als bei der Einrichtung. Aus Sicherheit wird nichts übertragen."),
                         (r"unable to authenticate|InvalidAccessKeyId|SignatureDoesNotMatch", "Benutzer, Passwort oder Schlüssel des Speichers sind falsch."),
                         (r"didn't find section|not found in config", "Der Cloud-Speicher ist nicht verbunden."),
                         (r"no such host|connection refused|network is unreachable|i/o timeout", "Keine Verbindung zum Cloud-Speicher.")):
            if re.search(pat, tail, re.I):
                return txt
        return ""

    def __exit__(self, *_):
        try:
            self._end()
        finally:
            self.only.__exit__(None, None, None)

    def _end(self):
        with contextlib.suppress(OSError):
            self.p.terminate()
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.err.close()
        with contextlib.suppress(OSError):
            os.unlink(self.err.name)


def cache_dir(as_reader):
    if not as_reader:
        d = os.path.join(DATA, "cache", "restic")
        os.makedirs(d, exist_ok=True)
        return d
    uid, gid, _ = ns.reader_ids()
    d = os.path.join(DATA, "cache-leser")
    try:
        os.makedirs(d, exist_ok=True)
        os.chown(d, uid, gid)
        for n in os.listxattr(d):  # eigener Ordner: geerbte Regeln duerfen den Dienstbenutzer nicht aussperren
            if n.startswith("system."):
                os.removexattr(d, n)
        os.chmod(d, 0o700)
        if ns.ask(["_writable"], {"path": d})["ok"]:
            return d
    except (OSError, ValueError):
        pass
    d = "/tmp/cache-leser"  # /data ist fuer den Dienstbenutzer nicht erreichbar: Zwischenspeicher im Container
    os.makedirs(d, exist_ok=True)
    os.chown(d, uid, gid)
    os.chmod(d, 0o700)
    return d


def restic(srv, name, key, args, as_reader=False, on_json=None, raw=None, timeout=None):
    """restic starten. on_json(Zeile) bekommt jede JSON-Zeile, raw(Block) die Rohdaten (dump). Rueckgabe (Code, Text ohne JSON)."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp", "LANG": "C.UTF-8", "TZ": TZ, "RESTIC_REPOSITORY": "rest:http://127.0.0.1:%d/%s/" % (srv.port, name),
           "RESTIC_REST_USERNAME": srv.user, "RESTIC_REST_PASSWORD": srv.pw, "RESTIC_PASSWORD": key, "RESTIC_CACHE_DIR": cache_dir(as_reader), "RESTIC_PROGRESS_FPS": "0.5"}
    who = {}
    if as_reader:
        uid, gid, gids = ns.reader_ids()
        who = {"user": uid, "group": gid, "extra_groups": gids, "umask": 0o077}
    exe = os.path.join(ns.LESER, "restic") if as_reader else ar.RESTIC
    if as_reader and not os.path.exists(exe):
        ns.prepare()
    if STOP:
        STOP.check()
    try:
        p = subprocess.Popen([exe] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE if raw else subprocess.STDOUT, env=env, cwd="/",
                             start_new_session=True, **who)
    except OSError as e:
        raise CopyError(ns.switch_error(e) if as_reader else "restic lässt sich nicht starten.")
    if as_reader:
        # Rang erst nach dem Start senken (ganze Prozessgruppe, also alle Threads): ionice und nice sind fuer den Dienstbenutzer evtl. gesperrt
        with contextlib.suppress(OSError):
            os.setpriority(os.PRIO_PGRP, p.pid, 19)
            subprocess.run(["ionice", "-c3", "-P", str(p.pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _attach(p)
    timer = threading.Timer(timeout, p.kill) if timeout else None
    if timer:
        timer.start()
    text = []
    try:
        if raw:
            for block in iter(lambda: p.stdout.read(1048576), b""):
                raw(block)
            text = p.stderr.read().decode("utf-8", "replace").splitlines()
        else:
            for line in p.stdout:
                line = line.decode("utf-8", "replace").rstrip("\n")
                if line.startswith("{") and on_json:
                    try:
                        on_json(json.loads(line))
                        continue
                    except ValueError:
                        pass
                text.append(line)
                del text[:-200]
        p.wait()
    finally:
        _attach(None)
        if timer:
            timer.cancel()
        if p.poll() is None:
            p.kill()
            p.wait()
    if STOP:
        STOP.check()
    return p.returncode, "\n".join(text)


def fail(srv, code, text, what):
    log("%s: Code %d" % (what, code))
    raise CopyError(srv.why() or ar.reason(text, code))


def open_repo(srv, name, key):
    code, text = restic(srv, name, key, ["cat", "config"], timeout=600)
    if code == 10:
        code, text = restic(srv, name, key, ["init"], timeout=600)
        if code:
            fail(srv, code, text, "Archiv anlegen")
        log("Archiv %s angelegt." % name)
    elif code:
        fail(srv, code, text, "Archiv oeffnen")
    # nur dieses Programm schreibt in das Archiv und es laeuft hoechstens ein Lauf: uebrig gebliebene Sperren stammen von abgebrochenen Laeufen
    restic(srv, name, key, ["unlock", "--remove-all"], timeout=600)


# --- Ziel pruefen ----------------------------------------------------------------------------------------

def about(remote):
    a = stores().get(remote)
    if a is None:
        raise CopyError("Das gewählte Ziel ist kein Backup-Speicher mehr.")
    try:
        sp = ca.space(a, a["base"], 120)
    except subprocess.TimeoutExpired:
        raise CopyError("Der Cloud-Speicher antwortet nicht.")
    except ValueError as e:
        raise CopyError(str(e) if not isinstance(e, json.JSONDecodeError) else "Der Cloud-Speicher antwortet unverständlich.")
    update(lambda s: s["space"].update({remote: dict(sp, ts=now())}))
    return sp


def have_storage(remote):
    a = stores().get(remote)
    return a if a and a["type"] in ca.STORAGE else None


def upload_probe(remote, base, cfg):
    with ca.alone(remote, 120):
        progress("", "Probe-Upload", 0, PROBE_BYTES, force=True)
        path = "%s:%s/Probe/probe.bin" % (remote, base)
        p = subprocess.Popen([ca.RCLONE, "rcat", path, "--size", str(PROBE_BYTES), "--config", ca.RCLONE_CONF, "--bwlimit", bwlimit(cfg), "--low-level-retries", "5"],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
        _attach(p)
        err = []
        t = threading.Thread(target=lambda: err.append(p.stderr.read().decode("utf-8", "replace")), daemon=True)
        t.start()
        left = PROBE_BYTES
        with contextlib.suppress(BrokenPipeError):
            while left:
                n = min(left, 4194304)
                p.stdin.write(os.urandom(n))
                left -= n
                progress("", "Probe-Upload", PROBE_BYTES - left, PROBE_BYTES)
        with contextlib.suppress(OSError):
            p.stdin.close()
        p.wait()
        t.join(5)
        _attach(None)
        if STOP:
            STOP.check()
        ok = p.returncode == 0
        msg = "" if ok else ca.clean_err("".join(err))
        if ok:
            r = ca.run([ca.RCLONE, "lsjson", path, "--config", ca.RCLONE_CONF], timeout=120)
            with contextlib.suppress(ValueError, IndexError, KeyError, TypeError):
                ok = json.loads(r.stdout)[0]["Size"] == PROBE_BYTES
            msg = "" if ok else "Die Probedatei kam nicht vollständig an."
            ca.run([ca.RCLONE, "purge", "%s:%s/Probe" % (remote, base), "--config", ca.RCLONE_CONF], timeout=120)
    log("Probe-Upload %s: %s" % (remote, "ok" if ok else msg))
    return ok, msg


def rehearsal(remote, base, cfg):
    """Generalprobe mit einem kleinen Archiv: zwei Staende, den alten entfernen, aufraeumen. Danach muss beim Anbieter wirklich weniger liegen
    und der neue Stand vollstaendig zurueckkommen. Rueckgabe (ok, Grund)."""
    path, key, n = base + "/Probe-Archiv", secrets.token_urlsafe(24), [0]

    def step():
        n[0] += 1
        progress("", "Aufräumtest, Schritt %d von 7" % n[0], force=True)

    def stored():
        with ca.alone(remote, 120):
            r = ca.run([ca.RCLONE, "size", "%s:%s" % (remote, path), "--json", "--config", ca.RCLONE_CONF], timeout=300)
        return json.loads(r.stdout)["bytes"] if r.returncode == 0 else None

    def go(srv, args):
        step()
        code, text = restic(srv, "probe", key, args + ["--no-cache"], timeout=1800)
        if code:
            raise CopyError(srv.why() or ar.reason(text, code))

    def drop():
        with ca.alone(remote, 120):
            ca.run([ca.RCLONE, "purge", "%s:%s" % (remote, path), "--config", ca.RCLONE_CONF], timeout=600)
    size = 6000000
    try:
        with tempfile.TemporaryDirectory(prefix="btn-probe-") as tmp:
            src, back = os.path.join(tmp, "daten"), os.path.join(tmp, "zurueck")
            os.mkdir(src)

            def put(name):
                with open(os.path.join(src, name), "wb") as f:
                    f.write(os.urandom(size))
            drop()
            put("bleibt.bin"), put("alt.bin")
            with Serve(remote, path, bwlimit(cfg)) as srv:
                go(srv, ["init"])
                go(srv, ["backup", src])
                os.unlink(os.path.join(src, "alt.bin"))
                put("neu.bin")
                go(srv, ["backup", src])
            before = stored()
            with Serve(remote, path, bwlimit(cfg)) as srv:
                go(srv, ["forget", "--keep-last", "1", "--group-by", "host", "--prune", "--max-unused", "0"])
                go(srv, ["check", "--read-data"])
                go(srv, ["restore", "latest:" + src, "--target", back])
            after = stored()
            step()
            sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
            if sorted(os.listdir(back)) != ["bleibt.bin", "neu.bin"] or any(sha(os.path.join(src, x)) != sha(os.path.join(back, x)) for x in os.listdir(src)):
                return False, "Die zurückgeholten Dateien stimmen nicht mit dem Original überein."
            if before is None or after is None:
                return False, "Der belegte Platz ließ sich nicht feststellen."
            if after > before - size * 0.8:
                return False, "Aufgeräumtes bleibt beim Anbieter liegen (vorher %d MB, danach %d MB)." % (before / 1e6, after / 1e6)
        return True, ""
    except (CopyError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        return False, str(e) if isinstance(e, (CopyError, ValueError)) else "Der Speicher antwortet nicht."
    finally:
        with contextlib.suppress(Exception):
            drop()


def probe(remote, base, cfg):
    """Vor dem ersten Lauf: Nimmt der Speicher eine grosse Datei an, und raeumt er wirklich auf? Alles Probeweise wird danach geloescht."""
    old = state()["probe"].get(remote, {})
    if old.get("ok") and (old.get("clean") or have_storage(remote) is None):
        return
    ok, msg = (True, "") if old.get("ok") else upload_probe(remote, base, cfg)
    if ok and have_storage(remote):
        ok, msg = rehearsal(remote, base, cfg)
        log("Aufraeumtest %s: %s" % (remote, "ok" if ok else msg))
        update(lambda s: s["probe"].update({remote: {"ok": ok, "clean": ok, "ts": now(), "msg": msg}}))
        if not ok:
            raise CopyError("Der Aufräumtest bei diesem Speicher ist gescheitert, es wurde nichts kopiert. Grund: " + msg)
        return
    update(lambda s: s["probe"].update({remote: {"ok": ok, "ts": now(), "msg": msg}}))
    if not ok:
        raise CopyError("Der Probe-Upload ist gescheitert, es wurde nichts kopiert. Grund: " + msg)


def check_space(remote, shares):
    """Reicht der Platz? Fuer Freigaben ohne fertige Kopie zaehlt ihre ganze Groesse."""
    sp = about(remote)
    if sp["free"] is None:
        return
    st, sel, need = state()["shares"], ns.load_selection(), 0
    for s in shares:
        if not st.get(s, {}).get("last_ok") or st[s].get("remote") != remote:
            p = plan(sel).get(s)
            if p:
                need += ns.summary(dict(sel, include=p["include"], exclude=p["exclude"]))["bytes"]
    need -= st_uploaded(remote)
    if need > sp["free"] * 0.97:
        raise CopyError("Zu wenig Platz am Ziel: Es fehlen rund %.0f GB. Bitte Ordner abwählen oder ein anderes Ziel nehmen." % ((need - sp["free"] * 0.97) / GB + 0.5))
    if sp["free"] < 2 * GB or (sp["total"] and sp["free"] < sp["total"] * 0.02):
        raise CopyError("Der Cloud-Speicher ist fast voll.")


def st_uploaded(remote):
    """Schon hochgeladener Teil eines unterbrochenen ersten Laufs (liegt am Ziel, zaehlt dort also nicht mehr als noetig)."""
    return sum(x.get("partial", 0) for x in state()["shares"].values() if x.get("remote") == remote and not x.get("last_ok"))


# --- Fortschritt -----------------------------------------------------------------------------------------

_last = [0.0]


def progress(share, phase, done=0, total=0, left=None, force=False):
    if not force and time.time() - _last[0] < 3:
        return
    _last[0] = time.time()
    update(lambda s: s.update(current={"share": share, "phase": phase, "done": done, "total": total, "left": left, "ts": now()}))


# --- Kopieren --------------------------------------------------------------------------------------------

def sample(srv, name, key, sid, n=int(os.environ.get("COPY_SAMPLE", "5"))):
    """Zufaellige Dateien aus der Cloud zurueckholen und mit dem Original vergleichen. Inzwischen geaenderte Dateien zaehlen nicht."""
    pick, seen, least = [], [0], []

    def line(j):
        if j.get("type") != "file" or not j.get("size") or "\ufffd" in j.get("path", "\ufffd"):
            return
        if j["size"] > 50000000:
            if not least or j["size"] < least[0]["size"]:
                least[:] = [j]  # nur grosse Dateien vorhanden: dann die kleinste davon
        else:
            seen[0] += 1
            if len(pick) < n * 3:
                pick.append(j)
            elif random.randrange(seen[0]) < n * 3:
                pick[random.randrange(n * 3)] = j
    code, text = restic(srv, name, key, ["ls", "--json", sid], on_json=line)
    if code:
        fail(srv, code, text, "Stichprobe")
    pick = pick or [j for j in least if j["size"] < 5 * GB]
    if not pick:
        return 0
    have = ns.ask(["_sha"], {"files": [j["path"][5:] for j in pick]})["sums"]
    good = 0
    for j in pick:
        src = have.get(j["path"][5:])
        if not src or src[0] != j["size"] or abs(src[1] - iso_epoch(j["mtime"])) > 1:
            continue
        h = hashlib.sha256()
        code, text = restic(srv, name, key, ["dump", sid, j["path"]], raw=h.update)
        if code:
            fail(srv, code, text, "Stichprobe")
        if h.hexdigest() != src[2]:
            raise CopyError("Die Stichprobe stimmt nicht mit dem Original überein. Bitte melden, alte Stände bleiben erhalten.")
        good += 1
        if good >= n:
            break
    return good


def iso_epoch(t):
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$", t)
    if not m:
        return -1
    off = 0 if m.group(2) == "Z" else (int(m.group(2)[1:3]) * 3600 + int(m.group(2)[4:6]) * 60) * (1 if m.group(2)[0] == "+" else -1)
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) - off


def record(share, **kw):
    update(lambda s: s["shares"].setdefault(share, {}).update(kw))


def register(share, remote, base):
    """Schluessel und Zuordnung des Archivs festhalten. Beides steckt danach in der Eigensicherung und damit in der Notfallkopie."""
    name, cfg = repo_name(share), settings()
    try:
        key = ar.repo_key(name, create=True)
    except ar.NeedsLogin:
        raise CopyError("Wartet auf eine Anmeldung im Dashboard (Master-Passwort).")
    if cfg["repos"].get(name) != {"share": share, "remote": remote, "path": base + "/nas"}:
        save_settings(repos=dict(cfg["repos"], **{name: {"share": share, "remote": remote, "path": base + "/nas"}}))
    return name, key


def copy_share(srv, share, p, remote, base):
    t0 = time.time()
    name, key = register(share, remote, base)
    progress(share, "Archiv wird geöffnet", force=True)
    open_repo(srv, name, key)
    inc, note = [i for i in p["include"] if not own(i)], []
    gone = sorted(set(inc) - ns.existing(inc))
    inc = [i for i in inc if i not in gone]
    if not inc:
        raise CopyError("Nicht mehr vorhanden oder für den Dienstbenutzer gesperrt: %s." % ", ".join(gone))
    if gone:
        note.append("Nicht mehr vorhanden: %s." % ", ".join(gone))
    skip = [x for n in sorted(ns.SKIP) for x in ("--iexclude", glob_escape(n))]
    if share.lower() == "backup":
        skip += [x for n in OWN_SKIP for x in ("--exclude", glob_escape("/nas/%s/%s" % (share, n)))]
    paths = ["/nas/" + i for i in inc if not any(i.startswith(o + "/") for o in inc)]
    bad, gone_now, shut, summ = [0], [0], [], {}

    def line(j):
        t = j.get("message_type")
        if t == "status":
            progress(share, "wird kopiert", j.get("bytes_done", 0), j.get("total_bytes", 0), j.get("seconds_remaining"))
        elif t == "error" and j.get("during") != "scan":  # restic meldet dieselbe Stelle sonst doppelt (Zaehlen und Lesen)
            if re.search(r"permission denied|operation not permitted", str((j.get("error") or {}).get("message", "")), re.I):
                bad[0] += 1
                if len(shut) < 200:
                    shut.append(str(j.get("item", ""))[5:])
            else:
                gone_now[0] += 1  # waehrend des Laufs geaendert oder verschwunden
        elif t == "summary":
            summ.update(j)
    prev = state()["shares"].get(share, {})
    record(share, remote=remote, last_run=now())
    code, text = restic(srv, name, key, ["backup", "--json", "--one-file-system", "--host", "nas", "--tag", "nas", "--group-by", "host,tags", "--pack-size", "64", "--read-concurrency", "2", "-o", "rest.connections=3"]
                        + skip + exclude_args(p) + ["--"] + paths, as_reader=True, on_json=line)
    if code not in (0, 3):
        fail(srv, code, text, "Kopieren " + share)
    sid, files, size = summ.get("snapshot_id", ""), summ.get("total_files_processed", 0), summ.get("total_bytes_processed", 0)
    if not sid or not files:
        raise CopyError("Der Dienstbenutzer kann hier nichts lesen. Bitte in QTS für diese Freigabe „RO“ geben." if bad[0] else "Die gewählten Ordner sind leer oder nicht mehr da.")
    progress(share, "Stichprobe wird verglichen", force=True)
    good = sample(srv, name, key, sid)
    # Hoechststand seit dem letzten "Auswahl speichern": erst damit gilt eine kleinere Menge als gewollt
    saved = ns.load_selection()["saved"]
    high = prev.get("high", 0) if prev.get("high_saved") == saved else 0
    shrunk = high > GB / 100 and size < high / 2
    record(share, high=max(high, size), high_saved=saved)
    if not good:
        note.append("Es ließ sich keine Datei zum Vergleichen zurückholen, der nächste Lauf versucht es wieder.")
    if bad[0]:
        note.append("%s. Ganze Ordner zählen dabei nur einmal, es kann also viel fehlen. Dem Benutzer backup-leser fehlt dort das Leserecht." % ("1 Eintrag ist gesperrt und fehlt in der Kopie" if bad[0] == 1 else "%d Einträge sind gesperrt und fehlen in der Kopie" % bad[0]))
        notify("copy_partial", "Die Kopie der Freigabe %s ist unvollständig. Für backup-leser gesperrte Ordner und Dateien: %d. Welche das sind, steht im Dashboard unter „Ordner der NAS“." % (share, bad[0]), key="partial:" + share)
    if gone_now[0]:
        note.append("%d Dateien haben sich während des Laufs geändert oder waren kurz nicht erreichbar, der nächste Lauf holt sie nach." % gone_now[0])
    if shrunk:
        note.append("Diese Freigabe ist plötzlich auf unter die Hälfte geschrumpft. Alle alten Stände bleiben erhalten. Bitte prüfen, ob etwas gelöscht oder verschlüsselt wurde. War es Absicht, einmal „Auswahl speichern“ drücken.")
        notify("copy_shrunk", "Die Freigabe %s ist seit der letzten Kopie auf unter die Hälfte geschrumpft. Bitte prüfen, ob Daten gelöscht oder von Schadsoftware verschlüsselt wurden. Die alten Stände in der Cloud bleiben erhalten. War es Absicht, im Dashboard unter „Ordner der NAS“ einmal „Auswahl speichern“ drücken." % share, 86400, "shrunk:" + share)
    else:
        progress(share, "Aufbewahrung", force=True)
        code, text = restic(srv, name, key, ["forget", "--host", "nas", "--tag", "nas", "--group-by", "host,tags"] + ar.KEEP)
        if code:
            fail(srv, code, text, "Aufbewahrung")
        if age(prev.get("pruned")) > 7 * 86400 and prev.get("last_ok"):
            progress(share, "wöchentliche Prüfung", force=True)
            for args in (["prune", "--max-unused", "10%", "--max-repack-size", "5G"], ["check", "--read-data-subset", "500M"]):
                code, text = restic(srv, name, key, args)
                if code:
                    fail(srv, code, text, args[0])
            record(share, pruned=now())
        elif not prev.get("pruned"):
            record(share, pruned=now())
    snaps = []
    code, text = restic(srv, name, key, ["snapshots", "--json", "--no-lock"])
    with contextlib.suppress(ValueError):
        snaps = json.loads(text.splitlines()[-1]) if text else []
    record(share, status="partial" if bad[0] else "warn" if note else "ok", locked=sorted(shut), message=" ".join(note), last_ok=now(), verified=now() if good else prev.get("verified", ""), sampled=good, files=files, bytes=size,
           snapshots=len(snaps), added=summ.get("data_added_packed", 0), unreadable=bad[0], partial=0, duration_sec=int(time.time() - t0),
           selection=sorted(p["include"] + p["exclude"]))
    log("%s: ok, %d Dateien, %d Byte neu, %d nicht lesbar, Stichprobe %d." % (share, files, summ.get("data_added_packed", 0), bad[0], good))


def save_emergency(remote, base):
    progress("", "Notfallkopie", force=True)
    if ar.run_self() not in (0, 3):
        raise CopyError("Die Eigensicherung ist gescheitert, die Notfallkopie blieb deshalb unverändert.")
    emergency(remote, base)


def emergency(remote, base):
    """Notfallkopie: der (verschluesselte) Archiv-Ordner von BackupsToNAS als normale Dateien, damit er im Browser herunterladbar ist."""
    if not os.path.exists(os.path.join(ar.ROOT, "vault.json")):
        return
    top = "%s:%s/Notfall" % (remote, base)
    dst, flt = top + "/BackupsToNAS-Archiv", ["--exclude", "/self/locks/**", "--exclude", ".*"]
    with ca.alone(remote, 120), tempfile.TemporaryDirectory(prefix="btn-notfall-") as tmp:
        # Programm und Anleitung gehoeren dazu: Im Notfall gibt es weder NAS noch Zugang zu GitHub
        if os.path.isdir(BUILD):
            with tarfile.open(os.path.join(tmp, "programm.tar.gz"), "w:gz") as t:
                keep = lambda i: None if "__pycache__" in i.name else i
                for src, name in ((os.path.join(APP, "scripts"), "scripts"), (os.path.join(APP, "web"), "web"), (ENTRY, "entrypoint.sh"), (os.path.join(BUILD, "Dockerfile"), "Dockerfile"),
                                  (os.path.join(BUILD, "notfall.sh"), "notfall.sh")):
                    t.add(src, name, filter=keep)
            shutil.copy2(os.path.join(BUILD, "notfall.sh"), tmp)
        with open(os.path.join(tmp, "LIESMICH.txt"), "w", encoding="utf-8", newline="\r\n") as f:
            f.write(README)
        r = ca.run([ca.RCLONE, "copy", tmp, top, "--config", ca.RCLONE_CONF], timeout=600)
        if r.returncode:
            raise CopyError("Die Notfallkopie ist unvollständig: " + ca.clean_err(r.stderr))
    with ca.alone(remote, 120), open(ar.RUNLOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        for cmd in (["copy"], ["check", "--one-way", "--size-only"]):
            r = ca.run([ca.RCLONE] + cmd + [ar.ROOT, dst, "--config", ca.RCLONE_CONF] + flt, timeout=1800)
            if r.returncode:
                raise CopyError("Die Notfallkopie ist unvollständig: " + ca.clean_err(r.stderr))
    update(lambda s: s.setdefault("emergency", {}).update({remote: now()}))


# --- Lauf ------------------------------------------------------------------------------------------------

def last_slot(cfg):
    t = time.localtime()
    h, m = map(int, cfg["time"].split(":"))
    day = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, h, m, 0, 0, 0, -1))
    if day > time.time():
        day = time.mktime((t.tm_year, t.tm_mon, t.tm_mday - 1, h, m, 0, 0, 0, -1))
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(day))


def lock(wait=0):
    """wait: Sekunden Geduld. Eine Statusabfrage haelt die Sperre fuer einen Augenblick, das darf keinen Start verhindern."""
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


def run():
    rc = _run()
    while rc == "restart":  # neue Einstellungen: sofort weiter
        rc = _run()
    return rc


def _run():
    global STOP
    lk = lock(5)
    if lk is None:
        return 3
    with contextlib.suppress(OSError):
        os.unlink(STOPFILE)
    if ns.reader_ids() is None:
        return 0
    cfg, sel = settings(), ns.load_selection()
    todo, slot = plan(sel), last_slot(cfg)
    if not todo or cfg["paused"]:
        return 0
    STOP = Stopper()
    update(lambda s: s.update(running=True, started=now(), slot=s.get("slot"), current={"share": "", "phase": "startet", "done": 0, "total": 0, "left": None, "ts": now()}))
    log("Lauf gestartet: " + ", ".join(sorted(todo)))
    errors, have, t_start = {}, stores(), now()
    try:
        groups, own_only = {}, []
        for s in sorted(todo, key=lambda x: (x.lower() != "backup", x.lower())):  # die kleinen, wichtigen Sicherungen zuerst
            r = dest_of(s, sel, cfg)
            if r not in have:
                errors[s] = "Es ist kein Ziel gewählt." if not r else "Das gewählte Ziel ist kein Backup-Speicher mehr."
            elif not [i for i in todo[s]["include"] if not own(i)]:
                groups.setdefault(r, [])
                own_only.append((s, r))
            else:
                groups.setdefault(r, []).append(s)
        for r, shares in groups.items():
            base = have[r]["base"]
            try:
                probe(r, base, cfg)
                if shares:
                    check_space(r, shares)
                    for s in shares:
                        register(s, r, base)
                    if age((state().get("emergency") or {}).get(r)) > 20 * 3600:
                        save_emergency(r, base)  # schon vorab: der erste Lauf dauert Tage
                    with Serve(r, base + "/nas", bwlimit(cfg)) as srv:
                        for s in shares:
                            try:
                                copy_share(srv, s, todo[s], r, base)
                            except (CopyError, ar.ArchiveError, ValueError) as e:
                                errors[s] = str(e)
                                if srv.p.poll() is not None:
                                    raise CopyError(srv.why() or "Die Verbindung zum Cloud-Speicher ist abgebrochen.")
                save_emergency(r, base)
                for s in [s for s, d in own_only if d == r]:
                    record(s, status="ok", message="Liegt in der Notfallkopie.", last_ok=now(), last_run=now(), remote=r, bytes=0, files=0, partial=0)
                sp = about(r)
                if sp["total"] and sp["free"] is not None and sp["free"] < sp["total"] * 0.1:
                    notify("target_full", "Der Cloud-Speicher %s ist zu %d %% belegt. Bitte Platz schaffen, sonst stoppt die Kopie außer Haus." % (have[r]["onedrive_email"] or r, 100 - 100 * sp["free"] // sp["total"]), key="full:" + r)
            except (CopyError, ar.ArchiveError, ValueError, OSError, subprocess.TimeoutExpired) as e:
                msg = str(e) if isinstance(e, (CopyError, ar.ArchiveError, ValueError)) else "Zeitüberschreitung beim Cloud-Speicher." if isinstance(e, subprocess.TimeoutExpired) else "Dateifehler: " + (e.strerror or "?")
                done = [s for s in shares if s not in errors and state()["shares"].get(s, {}).get("last_ok", "") >= t_start]
                for s in shares:
                    if s not in done:
                        errors.setdefault(s, msg)
                if done:
                    errors[""] = msg  # die Kopien selbst sind fertig, nur der Abschluss nicht
                for s in [s for s, d in own_only if d == r]:
                    errors[s] = msg
    except Stopped:
        log("Lauf angehalten.")
        c = state().get("current") or {}
        if c.get("share"):
            record(c["share"], partial=max(c.get("done", 0) if c.get("phase") == "wird kopiert" else 0, state()["shares"].get(c["share"], {}).get("partial", 0)))
        with contextlib.suppress(OSError):
            with open(STOPFILE) as f:
                restart = f.read().strip() == "restart"
            os.unlink(STOPFILE)
            if restart and not settings()["paused"]:
                return "restart"
        update(lambda s: s.update(running=False, current=None))
        return 5
    except Exception as e:  # nie in einer Schleife haengen bleiben: als Fehler melden, spaeter neu versuchen
        errors[""] = "Interner Fehler: " + e.__class__.__name__
    finally:
        STOP.done.set()
        STOP = None
    for s, msg in errors.items():
        if s:
            record(s, status="error", message=msg)
        log("%s: FEHLER %s" % (s or "Ziel", msg))

    def finish(s):
        tries = 0 if not errors else s.get("tries", 0) + 1
        s.update(running=False, current=None, finished=now(), tries=tries, error=errors.get("", ""))
        if not errors or tries >= MAX_TRY:
            # wurde inzwischen die Uhrzeit geaendert, zaehlt die neue
            new = settings()
            s.update(slot=slot if new["time"] == cfg["time"] else last_slot(new), tries=0, next_try=0)
        else:
            s["next_try"] = time.time() + RETRY
    update(finish)
    if errors:
        notify("copy_error", "Die Kopie außer Haus ist nicht vollständig. " + " ".join("%s: %s" % (k or "Ziel", v) for k, v in sorted(errors.items())), 86400)
    log("Lauf beendet" + (" mit Fehlern." if errors else "."))
    return 1 if errors else 0


def stop(mode="stop"):
    with open(STOPFILE, "w") as f:
        f.write(mode)
    if not running():
        with contextlib.suppress(OSError):
            os.unlink(STOPFILE)


# --- Fremde Sicherungen ------------------------------------------------------------------------------------

def add_folder(title, rel, days):
    """Ordner beobachten, in den ein Geraet selbst hochlaedt (z. B. das Handy ueber Immich oder Nextcloud)."""
    title = " ".join(str(title).split())
    if not 1 <= len(title) <= 40 or not ns.clean(title):
        raise ValueError("Bezeichnung: 1 bis 40 Zeichen.")
    if not str(days).isdigit() or not 1 <= int(days) <= 90:
        raise ValueError("Tage: bitte 1 bis 90 eintragen.")
    rel = str(rel).replace("\\", "/").strip().strip("/")
    if not ns.valid(rel) or rel not in ns.existing([rel]):
        raise ValueError("Diesen Ordner gibt es auf der NAS nicht. Bitte so eintragen: Freigabe/Ordner.")
    fs = settings()["folders"]
    if len(fs) >= 20 or any(f["rel"] == rel for f in fs):
        raise ValueError("Dieser Ordner wird schon beobachtet." if len(fs) < 20 else "Höchstens 20 Ordner.")
    save_settings(folders=fs + [{"id": secrets.token_hex(4), "title": title, "rel": rel, "days": int(days)}])


def drop_folder(fid):
    save_settings(folders=[f for f in settings()["folders"] if f.get("id") != fid])


def arrivals():
    """Ordner einzeln und mit niedrigster Prioritaet durchsehen (kann bei vielen Fotos dauern, deshalb nur im Hintergrund)."""
    rels = [f["rel"] for f in settings()["folders"]]
    if not rels:
        return
    try:
        p = ns.reader(["_newest"], {"rels": rels}, low=True)
        out = p.stdout.read()
        p.stdout.close()
        p.wait(60)
        ns.write_json(ARRIVED, {"folders": json.loads(out)["folders"], "ts": now()})
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired):
        log("Beobachtete Ordner liessen sich nicht pruefen.")


def watch(fresh=False):
    """Zustand der Sicherungen anderer Programme (nur beobachten). Ergebnis hoechstens zehn Minuten alt."""
    w = ns.read_json(WATCH)
    if fresh or age(w.get("ts")) > 600:
        try:
            w = dict(ns.ask(["_watch"]), ts=now(), locked_shares=ns.locked_shares())
        except (ValueError, subprocess.TimeoutExpired):
            return {"items": [], "locked": [], "ts": "", "new_shares": ns.new_shares(), "locked_shares": []}
        ns.write_json(WATCH, w)
    ign, items = set(settings()["watch_ignore"]), []

    def add(iid, kind, title, ts, src=""):
        st = "ignored" if iid in ign else "missing" if not ts else "old" if time.time() - ts > MAX_AGE[kind] else "ok"
        items.append({"id": iid, "kind": kind, "title": title, "ts": int(ts or 0), "source": src, "state": st})
    guests = w.get("guests", {})
    if guests:
        for g in sorted(set(guests) | set(GUEST_NAMES), key=int):
            ts, src = guests.get(g, [0, ""])
            add("guest:" + g, "guest", "%s (%s)" % (GUEST_NAMES[g], g) if g in GUEST_NAMES else "Gast " + g, ts, src)
    if w.get("pbs") is not None:
        add("pbs", "pbs", "Proxmox Backup Server (PBS)", w["pbs"])
    for j, ts in sorted(w.get("jobs", {}).items()):
        add("job:" + j, "job", j, ts, "Veeam")
    if w.get("config") is not None:
        add("config", "config", "Einstellungen der Proxmox-Hosts", w["config"])
    seen = ns.read_json(ARRIVED).get("folders", {})
    for f in settings()["folders"]:
        got = seen.get(f["rel"], "offen")
        st = "ignored" if "folder:" + f["id"] in ign else "wait" if got == "offen" else "missing" if not got or not got["ts"] else "old" if time.time() - got["ts"] > f["days"] * 86400 else "ok"
        items.append({"id": "folder:" + f["id"], "kind": "folder", "title": f["title"], "ts": got["ts"] if isinstance(got, dict) else 0, "source": f["rel"], "state": st, "days": f["days"]})
    return {"items": items, "locked": w.get("locked", []), "ts": w.get("ts", ""), "new_shares": ns.new_shares(), "locked_shares": w.get("locked_shares", [])}


def daily_check():
    s, sel = state(), plan()
    late = [x for x in sel if age(s["shares"].get(x, {}).get("last_ok")) > 3 * 86400]
    first = ns.load_selection()["saved"]
    # ein laufender erster Upload darf laenger dauern, und eine frische Auswahl hat noch keine Kopie
    if late and not s.get("running") and age(first) > 3 * 86400 and not settings()["paused"]:
        notify("copy_old", "Seit mehr als drei Tagen gibt es keine neue Kopie außer Haus von: %s." % ", ".join(sorted(late)))
    arrivals()
    w = watch(True)
    dev = ["%s (seit %s)" % (i["title"], time.strftime("%d.%m.%Y", time.localtime(i["ts"])) if i["ts"] else "Beginn nichts") for i in w["items"] if i["kind"] == "folder" and i["state"] in ("old", "missing")]
    if dev:
        notify("device_old", "Es kommen keine neuen Dateien mehr an von: %s. Bitte am Gerät die App öffnen und prüfen, ob das Hochladen im Hintergrund erlaubt ist." % ", ".join(dev))
    if w["new_shares"] or w["locked_shares"]:
        notify("share_new", " ".join((["Neu und noch nicht eingebunden: %s. Bitte auf der NAS nas-rebuild.sh --freigaben ausführen." % ", ".join(w["new_shares"])] if w["new_shares"] else [])
                                     + (["Für backup-leser gesperrt: %s. Bitte der Lesegruppe in QTS „RO“ geben." % ", ".join(w["locked_shares"])] if w["locked_shares"] else [])))
    old = [i["title"] for i in w["items"] if i["kind"] != "folder" and i["state"] in ("old", "missing")]
    if old:
        notify("foreign_old", "Diese Sicherungen anderer Programme sind veraltet oder fehlen: %s. Was nicht mehr gebraucht wird, lässt sich im Dashboard unter „Andere Sicherungen“ ausblenden." % ", ".join(old[:30]))


def tick():
    if ns.reader_ids() is None:
        return 0
    s, cfg = state(), settings()
    if time.localtime().tm_hour >= 8 and s.get("checked") != time.strftime("%Y-%m-%d"):
        update(lambda x: x.update(checked=time.strftime("%Y-%m-%d")))
        daily_check()
    if running():
        return 0
    if not plan() or cfg["paused"]:
        if s.get("running"):
            update(lambda x: x.update(running=False, current=None))
        return 0
    if s.get("running"):
        return run()  # unterbrochen (Neustart, neue Einstellungen): sofort fortsetzen
    slot = last_slot(cfg)
    if s.get("slot") is None:
        update(lambda x: x.update(slot=slot))  # neu eingerichtet: erster Lauf zur eingestellten Uhrzeit oder per "Jetzt starten"
        return 0
    if s["slot"] != slot and time.time() >= s.get("next_try", 0):
        return run()
    # neues Master-Passwort: die Notfallkopie muss dazu passen
    v = os.path.join(ar.ROOT, "vault.json")
    have = stores()
    for r, ts in (s.get("emergency") or {}).items():
        if r in have and os.path.exists(v) and time.time() - os.path.getmtime(v) < age(ts) - 60 and time.time() >= s.get("next_emergency", 0):
            try:
                emergency(r, have[r]["base"])
            except (CopyError, subprocess.TimeoutExpired):
                update(lambda x: x.update(next_emergency=time.time() + RETRY))
    return 0


def main(argv):
    os.umask(0o022)
    a = argv[1:]
    if a == ["tick"]:
        return tick()
    if a == ["run"]:
        return run()
    if a in (["stop"], ["stop", "restart"]):
        stop(a[-1])
        return 0
    if a == ["arrivals"]:
        arrivals()
        return 0
    if a == ["watch"]:
        print(json.dumps(watch(True), ensure_ascii=False))
        return 0
    print("Aufruf: cloud_copy.py tick | run | stop [restart] | watch | arrivals", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
