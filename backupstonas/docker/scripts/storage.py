#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.0
# Beschreibung: Online-Speicher ohne Anmeldeseite als Ziel fuer die Kopie ausser Haus: SFTP (z. B. Hetzner Storage Box), S3-kompatibel und Jottacloud.
#   Eingabe (Dashboard: "+ Hinzufuegen" > "Online-Speicher"):
#     Beide: name "Bezeichnung" Pflicht, limit "Groesse in GB" (S3 Pflicht, SFTP Optional: nur falls der Server keine Auskunft gibt)
#     SFTP:  host "Server", user "Benutzer", password "Passwort" Pflicht; port "Port" (Standard 22), folder "Ordner" Optional
#     S3:    endpoint "Adresse (Endpoint)", bucket "Bucket", key "Access Key", secret "Secret Key" Pflicht; region "Region" Optional
#     Jottacloud: logintoken "Personal login token" Pflicht (gilt einmal, wird nicht gespeichert), folder "Ordner" Optional, limit "Warnen ab GB" Optional
#   Ablauf in Kurzfassung:
#     Pruefung:      Werte streng, bei SFTP zuerst Fingerabdruck des Servers holen, den der Benutzer bestaetigt.
#     Durchfuehrung: Verbindung in einer Zwischendatei testen (schreiben, lesen, loeschen), erst danach speichern.
#     Ergebnis:      Konto mit Verwendung "store" in backup.conf, Zugang nur in rclone.conf (600). Geheimnisse gehen nie als Argument an ein Programm.
#   Der Schluessel des SFTP-Servers wird festgehalten (config/sftp_known_hosts). Aendert er sich, bricht jede Verbindung ab.
import base64, contextlib, ipaddress, json, os, re, secrets, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cloud_accounts as ca  # noqa: E402

KNOWN = os.path.join(ca.DATA, "config", "sftp_known_hosts")
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._@+-]{0,63}$")
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
REGION_RE = re.compile(r"^[a-z0-9-]{0,40}$")
KEY_RE = re.compile(r"^[A-Za-z0-9/+=._~-]{8,200}$")
FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}(/[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}){0,4}$")
KEYTYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")


def text(v, label, rx, msg):
    v = str(v or "").strip()
    if not rx.match(v):
        raise ValueError("%s: %s" % (label, msg))
    return v


def port_of(v):
    v = str(v or "").strip() or "22"
    if not v.isdigit() or not 1 <= int(v) <= 65535:
        raise ValueError("Port: bitte eine Zahl von 1 bis 65535 eintragen.")
    return int(v)


def host_of(v):
    v = str(v or "").strip()
    try:
        return str(ipaddress.IPv4Address(v))
    except ValueError:
        return text(v, "Server", HOST_RE, "bitte nur den Namen eintragen, zum Beispiel u123456.your-storagebox.de.").lower()


def limit_of(v, needed):
    v = str(v or "").strip()
    if not v and not needed:
        return ""
    if not v.isdigit() or not 10 <= int(v) <= 1000000:
        raise ValueError("Größe in GB: bitte eine Zahl ab 10 eintragen (5 TB = 5000).")
    return str(int(v))


def scan(host, port):
    """Schluessel des Servers holen: [(Zeile fuer known_hosts, Fingerabdruck)]. Ob er stimmt, bestaetigt der Benutzer."""
    try:
        r = ca.run(["ssh-keyscan", "-T", "10", "-p", str(port), "-t", "ed25519,ecdsa,rsa", "--", host], timeout=45)
    except subprocess.TimeoutExpired:
        raise ValueError("Der Server antwortet nicht.")
    lines = []
    for l in r.stdout.splitlines():
        p = l.split()
        if len(p) == 3 and p[1] in KEYTYPES and re.fullmatch(r"[A-Za-z0-9+/=]{40,4000}", p[2]):
            lines.append("%s %s %s" % (host if port == 22 else "[%s]:%d" % (host, port), p[1], p[2]))
    if not lines:
        raise ValueError("Unter dieser Adresse antwortet kein SFTP-Server. Bitte Server und Port prüfen.")
    out = []
    for l in sorted(set(lines), key=lambda x: KEYTYPES.index(x.split()[1])):
        f = subprocess.run(["ssh-keygen", "-lf", "-"], input=l + "\n", capture_output=True, text=True, timeout=15).stdout.split()
        if len(f) < 2 or not f[1].startswith("SHA256:"):
            raise ValueError("Der Fingerabdruck des Servers ließ sich nicht bestimmen.")
        out.append((l, f[1]))
    return out


def obscure(pw):
    r = subprocess.run([ca.RCLONE, "obscure", "-"], input=pw, capture_output=True, text=True, timeout=20)
    if r.returncode or not r.stdout.strip():
        raise ValueError("Das Passwort ließ sich nicht speichern.")
    return r.stdout.strip()


def _known(remove, add):
    try:
        with open(KNOWN, encoding="utf-8") as f:
            old = [l for l in f.read().splitlines() if l.strip()]
    except OSError:
        old = []
    ca._replace(KNOWN, "\n".join([l for l in old if l.split()[0] != remove] + add) + "\n", 0o600)


def values_sftp(q, old):
    host, port = host_of(q.get("host")), port_of(q.get("port"))
    user = text(q.get("user"), "Benutzer", USER_RE, "enthält unerlaubte Zeichen.")
    pw = q.get("password") or ""
    if not pw and not old.get("pass"):
        raise ValueError("Bitte das Passwort eintragen.")
    if len(pw) > 200 or any(ord(c) < 32 for c in pw):
        raise ValueError("Das Passwort enthält unerlaubte Zeichen.")
    if not pw and (old.get("host"), old.get("port"), old.get("user")) != (host, str(port), user):
        raise ValueError("Server oder Benutzer sind neu, bitte das Passwort dazu eintragen.")
    folder = str(q.get("folder") or "").strip().strip("/")
    if folder:
        text(folder, "Ordner", FOLDER_RE, "enthält unerlaubte Zeichen.")
    return {"type": "sftp", "host": host, "port": str(port), "user": user, "pass": obscure(pw) if pw else old["pass"], "known_hosts_file": KNOWN,
            "shell_type": "none", "md5sum_command": "none", "sha1sum_command": "none"}, folder


def values_s3(q, old):
    ep = str(q.get("endpoint") or "").strip().rstrip("/")
    m = re.fullmatch(r"(?:https://)?([^/:]+)(:\d{1,5})?", ep)
    if ep.startswith("http://") or not m:
        raise ValueError("Adresse (Endpoint): bitte wie https://s3.anbieter.de eintragen, nur verschlüsselt.")
    host = host_of(m.group(1))
    if m.group(2):
        port_of(m.group(2)[1:])
    key = text(q.get("key"), "Access Key", KEY_RE, "enthält unerlaubte Zeichen.")
    sec = str(q.get("secret") or "").strip()
    url = "https://" + host + (m.group(2) or "")
    if not sec and (old.get("access_key_id"), old.get("endpoint")) == (key, url):
        sec = old.get("secret_access_key", "")
    text(sec, "Secret Key", KEY_RE, "fehlt oder enthält unerlaubte Zeichen.")
    bucket = text(q.get("bucket"), "Bucket", BUCKET_RE, "nur Kleinbuchstaben, Zahlen, Punkt und Bindestrich.")
    return {"type": "s3", "provider": "Other", "access_key_id": key, "secret_access_key": sec, "endpoint": url,
            "region": text(q.get("region"), "Region", REGION_RE, "enthält unerlaubte Zeichen."), "no_check_bucket": "true"}, bucket


def _rc(port, auth, cmd, body):
    r = urllib.request.Request("http://127.0.0.1:%d/%s" % (port, cmd), json.dumps(body).encode(), {"Content-Type": "application/json", "Authorization": "Basic " + auth})
    try:
        with urllib.request.urlopen(r, timeout=60) as f:
            return json.loads(f.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = str(json.loads(e.read()).get("error", ""))
        except ValueError:
            msg = ""
        if re.search(r"oauth token|invalid_grant|unauthorized|401|400", msg, re.I):
            raise ValueError("Jottacloud nimmt dieses Token nicht an. Es gilt nur einmal, bitte dort ein neues erzeugen.")
        raise ValueError("Anmeldung bei Jottacloud fehlgeschlagen: " + ca.clean_err(msg))
    except OSError:
        raise ValueError("Die Anmeldung bei Jottacloud kam nicht zustande.")


def jotta_login(token):
    """Das einmalige Token gegen eine dauerhafte Anmeldung tauschen. rclone macht das selbst; es bekommt das Token nur ueber 127.0.0.1, nie als Argument."""
    token = "".join(str(token or "").split())
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{40,6000}", token):
            raise ValueError
        j = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        link = j["well_known_link"]
    except (ValueError, KeyError, TypeError):
        raise ValueError("Das ist kein Personal login token von Jottacloud. Bitte vollständig kopieren.")
    if not re.match(r"https://([a-z0-9-]+\.)*jottacloud\.com/", str(link)):
        raise ValueError("Dieses Token gehört nicht zu jottacloud.com.")
    with tempfile.TemporaryDirectory(prefix="btn-speicher-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None) as tmp:
        cf, pw = os.path.join(tmp, "r.conf"), secrets.token_urlsafe(24)
        ca._replace(cf, "", 0o600)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = dict(os.environ, RCLONE_RC_USER="btn", RCLONE_RC_PASS=pw)
        p = subprocess.Popen([ca.RCLONE, "rcd", "--rc-addr", "127.0.0.1:%d" % port, "--config", cf, "--contimeout", "15s", "--timeout", "30s"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        auth = base64.b64encode(("btn:" + pw).encode()).decode()
        try:
            for _ in range(100):
                with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
                    break
                time.sleep(0.1)
            answers = {"config_type": "standard", "config_login_token": token, "config_non_standard": "false", "config_fs_advanced": "false"}
            r = _rc(port, auth, "config/create", {"name": "t", "type": "jottacloud", "parameters": {}, "opt": {"nonInteractive": True}})
            for _ in range(12):
                if not r.get("State"):
                    break
                name = (r.get("Option") or {}).get("Name", "")
                if name not in answers:
                    raise ValueError("Jottacloud verlangt bei der Anmeldung etwas Unbekanntes (%s). Bitte melden." % name[:40])
                r = _rc(port, auth, "config/update", {"name": "t", "parameters": {}, "opt": {"nonInteractive": True, "continue": True, "state": r["State"], "result": answers[name]}})
        finally:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        with open(cf, encoding="utf-8") as f:
            v = ca._kv(f.read().splitlines())
    if not v.get("token") or v.get("type") != "jottacloud":
        raise ValueError("Jottacloud hat keine Anmeldung geliefert. Bitte ein neues Token erzeugen.")
    return {k: v[k] for k in ("type", "configVersion", "client_id", "tokenURL", "token") if v.get(k)}


def values_jotta(q, old):
    folder = str(q.get("folder") or "").strip().strip("/")
    if folder:
        text(folder, "Ordner", FOLDER_RE, "enthält unerlaubte Zeichen.")
    if not str(q.get("logintoken") or "").strip():
        if not old.get("token"):
            raise ValueError("Bitte das Personal login token einfügen.")
        return None, folder  # Anmeldung bleibt, geprueft wird mit der vorhandenen
    # hard_delete: sonst landet Aufgeraeumtes im Papierkorb und zaehlt weiter zum Speicher
    return dict(jotta_login(q["logintoken"]), hard_delete="true"), folder


def try_out(values, base, known, remote=None):
    """Schreiben, lesen und loeschen mit genau diesen Zugangsdaten, bevor etwas gespeichert wird. Alles liegt nur in einem privaten Ordner.
    remote: vorhandene Anmeldung in rclone.conf pruefen, statt sie zu kopieren (eine Kopie wuerde die Anmeldung bei Jottacloud sperren).
    Rueckgabe: die Zugangsdaten, wie sie nach der Pruefung gelten (Jottacloud tauscht den Anmeldeschluessel unterwegs aus)."""
    with tempfile.TemporaryDirectory(prefix="btn-speicher-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None) as tmp:
        v = dict(values or {})
        if v.get("type") == "sftp":
            v["known_hosts_file"] = os.path.join(tmp, "known")
            with open(v["known_hosts_file"], "w") as f:
                f.write("\n".join(known) + "\n")
        cf, name = os.path.join(tmp, "r.conf"), "BackupsToNAS-Test-" + secrets.token_hex(4) + ".txt"
        if remote:
            cf = ca.RCLONE_CONF
        else:
            ca._replace(cf, "[t]\n" + "".join("%s = %s\n" % kv for kv in v.items()), 0o600)
        dst = (remote or "t") + ":" + (base + "/" if base else "") + name
        opt = ["--config", cf, "--contimeout", "15s", "--timeout", "30s", "--retries", "1", "--low-level-retries", "2"]
        mark = secrets.token_hex(16)
        r = None
        try:
            r = subprocess.run([ca.RCLONE, "rcat", dst] + opt, input=mark, capture_output=True, text=True, timeout=90)
            if r.returncode == 0:
                g = ca.run([ca.RCLONE, "cat", dst] + opt, timeout=60)
                if g.returncode or g.stdout != mark:
                    raise ValueError("Schreiben ging, Lesen nicht: " + ca.clean_err(g.stderr))
                x = ca.run([ca.RCLONE, "deletefile", dst] + opt, timeout=60)
                if x.returncode:
                    raise ValueError("Löschen ist nicht erlaubt. Ohne dieses Recht lassen sich alte Stände nicht aufräumen.")
        except subprocess.TimeoutExpired:
            raise ValueError("Der Speicher antwortet nicht.")
        if r.returncode:
            raise ValueError("Verbindung fehlgeschlagen: " + ca.clean_err(r.stderr) + (" Das Token ist damit verbraucht, bitte ein neues erzeugen." if v.get("type") == "jottacloud" else ""))
        if not remote and v.get("type") == "jottacloud":
            with open(cf, encoding="utf-8") as f:
                values = dict(values, token=ca._kv(f.read().splitlines())["token"])
    return values


def check(kind, q):
    """Nur ansehen: Fingerabdruecke des SFTP-Servers."""
    if kind != "sftp":
        return []
    return [f for _, f in scan(host_of(q.get("host")), port_of(q.get("port")))]


def save(kind, q, idx=None):
    """Speicher anlegen oder (idx) aendern. Rueckgabe: Kontonummer."""
    if kind not in ca.STORAGE:
        raise ValueError("Unbekannte Speicherart.")
    name = " ".join(str(q.get("name") or "").split())
    if not name or len(name) > 60 or any(c in ca.BAD_CONF_CHARS or ord(c) < 32 for c in name):
        raise ValueError("Bezeichnung: 1 bis 60 Zeichen, ohne Anführungszeichen, $, | und Backslash.")
    limit, cur = limit_of(q.get("limit"), kind == "s3"), None
    if idx:
        cur = next((a for a in ca.accounts_from(ca.read_conf()) if str(a["idx"]) == str(idx)), None)
        if cur is None or cur["type"] != kind:
            raise ValueError("Unbekannter Speicher.")
    with ca.alone(cur["remote"] if cur else "", 3):
        return _save(kind, q, name, limit, cur)


def _save(kind, q, name, limit, cur):
    values, root = {"sftp": values_sftp, "s3": values_s3, "jotta": values_jotta}[kind](q, ca.section(cur["remote"]) if cur else {})
    known = []
    if kind == "sftp":
        found = scan(values["host"], int(values["port"]))
        if not q.get("fingerprint") or q["fingerprint"] not in [f for _, f in found]:
            raise ValueError("Der Fingerabdruck des Servers wurde nicht bestätigt oder hat sich geändert. Bitte noch einmal prüfen.")
        known = [l for l, _ in found]
    values = try_out(values, root, known, cur["remote"] if values is None else None)
    with ca.conf_lock():
        d = ca.read_conf()
        accs = ca.accounts_from(d)
        if cur:
            cur = next((a for a in accs if a["remote"] == cur["remote"]), None)
            if cur is None:
                raise ValueError("Unbekannter Speicher.")
            if (cur["root"] or "") != root and any(v.get("remote") == cur["remote"] for v in _repos().values()):
                raise ValueError("Dort liegen schon Kopien. Für einen anderen Ordner oder Bucket bitte einen neuen Speicher anlegen.")
        else:
            if len(accs) >= ca.MAX_ACCOUNTS:
                raise ValueError("Höchstens %d Konten." % ca.MAX_ACCOUNTS)
            remote, target = ca._unique_names(re.sub(r"[^A-Za-z0-9.-]+", "-", name).strip("-.") or kind, accs)
            cur = {"idx": len(accs) + 1, "remote": remote, "target": target, "folders": "", "email": "", "crypt": "0", "onedrive_email": "", "type": kind, "role": "store"}
            accs.append(cur)
        cur.update(name=name, root=root, limit_gb=limit)
        if kind == "sftp":
            _known(known[0].split()[0], known)
        if values is not None:
            ca.write_section(cur["remote"], values)
        ca.set_accounts(d, accs)
        ca.write_conf(d)
    ca.save_conn(cur["remote"], True, "Verbunden")
    return cur["idx"]


def _repos():
    try:
        with open(os.path.join(ca.DATA, "config", "cloud_copy.json"), encoding="utf-8") as f:
            r = json.load(f).get("repos", {})
        return {k: v for k, v in r.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def public(a):
    """Angaben zum Anzeigen und Bearbeiten, ohne Passwort und Secret."""
    s = ca.section(a["remote"])
    if a["type"] == "sftp":
        return {"host": s.get("host", ""), "port": s.get("port", "22"), "user": s.get("user", ""), "folder": a["root"], "limit": a["limit_gb"]}
    if a["type"] == "jotta":
        return {"folder": a["root"], "limit": a["limit_gb"]}
    return {"endpoint": s.get("endpoint", ""), "bucket": a["root"], "region": s.get("region", ""), "key": s.get("access_key_id", ""), "limit": a["limit_gb"]}
