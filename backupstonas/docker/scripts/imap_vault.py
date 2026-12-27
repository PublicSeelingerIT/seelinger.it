#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-10
# Version 1.1
# Beschreibung: Passwort-Vault der IMAP-Sicherung (BackupsToNAS). Bibliothek (get_password, status) und Kommandozeile.
#   Ab 1.1: gemeinsamer Tresor fuer BackupsToNAS 2.0. Die Passphrase ist zugleich das Master-Passwort der Oberflaeche (web/server.py nutzt init_vault, unlock,
#     change_passphrase). Neben IMAP-Passwoertern liegen dort benannte Geheimnisse (put_secret/get_secret, z. B. Schluessel der restic-Archive).
#   Eingabe (alle Geheimnisse NUR ueber stdin, je Zeile ein Wert, nie als Argument):
#     init               Pflicht stdin: Zeile 1 Master-Passphrase, Zeile 2 Wiederholung (mind. 16 Zeichen). Legt den Vault an und entsperrt ihn.
#     unlock             Pflicht stdin: Master-Passphrase. Legt nur den abgeleiteten Schluessel in den RAM (/dev/shm, Rechte 600).
#     lock               ohne Eingabe. Entfernt den Schluessel aus dem RAM.
#     status             ohne Eingabe. JSON: vorhanden, entsperrt, Konto-IDs mit Passwort, Sperre (keine Geheimnisse).
#     set <KontoId>      Pflicht stdin: IMAP-Passwort des Kontos (KontoId = 8 Hex-Zeichen aus dem Dashboard). Vault muss entsperrt sein.
#     delete <KontoId>   ohne Eingabe. Entfernt das gespeicherte Passwort des Kontos.
#     change-passphrase  Pflicht stdin: alte Passphrase, neue Passphrase, Wiederholung. Verschluesselt alle Eintraege neu.
#   Ablauf in Kurzfassung:
#     Pruefung: Eingaben (Zeichen, Laenge), Sperre nach Fehlversuchen (5 Fehlversuche -> 15 min, danach verdoppelt, Mail an den Admin).
#     Durchfuehrung: Schluessel per scrypt (n=2^17, r=8, p=1) aus der Passphrase, je Passwort AES-256-GCM mit Konto-ID als Zusatzdaten.
#     Ergebnis: Vault-Datei /data/config/imap_vault.json (Rechte 600). Die Passphrase wird nie gespeichert; nach einem Container-Neustart ist der Vault gesperrt.
import base64, fcntl, hashlib, json, os, re, secrets, subprocess, sys, tempfile, time, unicodedata

DATA = os.environ.get("BACKUP_DATA_DIR", "/data")
VAULT = os.path.join(DATA, "config", "imap_vault.json")
GUARD = os.path.join(DATA, "config", "imap_vault_guard.json")
KEYFILE = os.environ.get("IMAP_VAULT_KEYFILE", "/dev/shm/imap_vault.key")
SEND_MAIL = os.environ.get("IMAP_SEND_MAIL", "/app/scripts/send-mail.py")
ID_RE = re.compile(r"^[0-9a-f]{8}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]{0,63}$")
MIN_PASS = 16
MAX_LEN = 1024
KDF_N, KDF_R, KDF_P = 2 ** 17, 8, 1
MAXMEM = 256 * 1024 * 1024
CHECK_PLAIN = b"BackupsToNAS-IMAP-Vault-v1"
FAIL_LIMIT = 5
LOCK_BASE = 15 * 60
LOCK_MAX = 24 * 3600


class VaultError(Exception):
    pass


class VaultLocked(VaultError):
    pass


def _aesgcm(key):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise VaultError("Paket 'cryptography' fehlt im Container (Image 1.19.0 oder neuer noetig).")
    return AESGCM(key)


def _b64(b):
    return base64.b64encode(b).decode("ascii")


def _unb64(s):
    return base64.b64decode(s.encode("ascii"), validate=True)


def _derive(passphrase, salt, n, r, p):
    # Grenzen gegen manipulierte Vault-Dateien (Speicher/Laufzeit)
    if not (2 ** 14 <= n <= 2 ** 20 and n & (n - 1) == 0 and r == 8 and p == 1):
        raise VaultError("Vault-Datei hat ungueltige Parameter.")
    pw = unicodedata.normalize("NFC", passphrase).encode("utf-8")
    return hashlib.scrypt(pw, salt=salt, n=n, r=r, p=p, maxmem=MAXMEM, dklen=32)


def _atomic_write(path, data, mode=0o600):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load():
    if not os.path.exists(VAULT):
        return None
    try:
        v = json.load(open(VAULT, encoding="utf-8"))
        if v.get("version") != 1 or not isinstance(v.get("entries"), dict):
            raise ValueError
        return v
    except (ValueError, OSError):
        raise VaultError("Vault-Datei ist beschaedigt.")


def _save(v):
    _atomic_write(VAULT, json.dumps(v, indent=1, sort_keys=True) + "\n")


def _write_key(key):
    d = os.path.dirname(KEYFILE)
    if not os.path.isdir(d):
        raise VaultError("RAM-Ablage %s fehlt." % d)
    try:
        os.unlink(KEYFILE)
    except FileNotFoundError:
        pass
    fd = os.open(KEYFILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)


def _read_key():
    try:
        st = os.lstat(KEYFILE)
    except FileNotFoundError:
        return None
    if not os.path.isfile(KEYFILE) or os.path.islink(KEYFILE) or st.st_size != 32 or st.st_mode & 0o077:
        return None
    with open(KEYFILE, "rb") as f:
        return f.read()


def _check_key(v, key):
    try:
        _aesgcm(key).decrypt(_unb64(v["check"]["nonce"]), _unb64(v["check"]["ct"]), b"check")
        return True
    except VaultError:
        raise
    except Exception:
        return False


def _vault_lock():
    os.makedirs(os.path.dirname(VAULT), exist_ok=True)
    f = open(VAULT + ".lock", "a")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


# --- Sperre nach Fehlversuchen -------------------------------------------------

def _guard():
    try:
        g = json.load(open(GUARD, encoding="utf-8"))
        return {"fails": int(g.get("fails", 0)), "until": float(g.get("until", 0))}
    except Exception:
        return {"fails": 0, "until": 0.0}


def _guard_check():
    g = _guard()
    if g["until"] > time.time():
        raise VaultError("Zu viele Fehlversuche. Vault gesperrt bis %s Uhr." % time.strftime("%d.%m.%Y %H:%M", time.localtime(g["until"])))


def _guard_fail():
    g = _guard()
    g["fails"] += 1
    if g["fails"] >= FAIL_LIMIT:
        g["until"] = time.time() + min(LOCK_MAX, LOCK_BASE * 2 ** (g["fails"] - FAIL_LIMIT))
        _notify("vault_lockout", "%d Fehlversuche beim Entsperren des IMAP-Vaults. Gesperrt bis %s Uhr." % (
            g["fails"], time.strftime("%d.%m.%Y %H:%M", time.localtime(g["until"]))))
    _atomic_write(GUARD, json.dumps(g) + "\n")


def _guard_reset():
    if os.path.exists(GUARD):
        _atomic_write(GUARD, json.dumps({"fails": 0, "until": 0}) + "\n")


def _notify(code, text):
    # Hinweis-Mail an den Admin; Fehler beim Versand blockieren nichts
    try:
        subprocess.run([sys.executable, SEND_MAIL, "--notice", code, text], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except Exception:
        pass


# --- Bibliothek ---------------------------------------------------------------

def status():
    """Zustand ohne Geheimnisse (fuer Dashboard und Kommandozeile)."""
    try:
        v = _load()
    except VaultError as e:
        return {"exists": True, "unlocked": False, "entries": [], "error": str(e), "locked_until": None}
    if v is None:
        return {"exists": False, "unlocked": False, "entries": [], "locked_until": None}
    key = _read_key()
    unlocked = False
    if key is not None:
        try:
            unlocked = _check_key(v, key)
        except VaultError:
            unlocked = False
    g = _guard()
    return {"exists": True, "unlocked": unlocked, "entries": sorted(v["entries"].keys()),
            "locked_until": time.strftime("%d.%m.%Y %H:%M", time.localtime(g["until"])) if g["until"] > time.time() else None}


def get_password(acc_id):
    """Klartext-Passwort eines Kontos (nur im Speicher verwenden). VaultLocked, wenn gesperrt."""
    if not ID_RE.match(acc_id or ""):
        raise VaultError("Ungueltige Konto-ID.")
    v = _load()
    if v is None:
        raise VaultLocked("Vault ist noch nicht eingerichtet.")
    key = _read_key()
    if key is None or not _check_key(v, key):
        raise VaultLocked("Vault ist gesperrt (nach Neustart einmal entsperren).")
    e = v["entries"].get(acc_id)
    if not e:
        raise VaultError("Fuer dieses Konto ist kein Passwort hinterlegt.")
    try:
        return _aesgcm(key).decrypt(_unb64(e["nonce"]), _unb64(e["ct"]), b"imap:" + acc_id.encode("ascii")).decode("utf-8")
    except VaultError:
        raise
    except Exception:
        raise VaultError("Gespeichertes Passwort laesst sich nicht entschluesseln (Eintrag beschaedigt).")


def delete_entry(acc_id):
    if not ID_RE.match(acc_id or ""):
        raise VaultError("Ungueltige Konto-ID.")
    with _vault_lock():
        v = _load()
        if v is None or acc_id not in v["entries"]:
            return False
        del v["entries"][acc_id]
        _save(v)
        return True


def _open_key(v):
    if v is None:
        raise VaultError("Vault ist noch nicht eingerichtet (zuerst init).")
    key = _read_key()
    if key is None or not _check_key(v, key):
        raise VaultLocked("Vault ist gesperrt (zuerst entsperren).")
    return key


def set_password(acc_id, pw):
    """IMAP-Passwort eines Kontos verschluesselt ablegen (Vault muss entsperrt sein)."""
    if not ID_RE.match(acc_id or ""):
        raise VaultError("Ungueltige Konto-ID (8 Zeichen 0-9 a-f).")
    _check_text("IMAP-Passwort", pw, 1)
    with _vault_lock():
        v = _load()
        key = _open_key(v)
        nonce = secrets.token_bytes(12)
        ct = _aesgcm(key).encrypt(nonce, pw.encode("utf-8"), b"imap:" + acc_id.encode("ascii"))
        v["entries"][acc_id] = {"nonce": _b64(nonce), "ct": _b64(ct), "changed": time.strftime("%Y-%m-%d %H:%M:%S")}
        _save(v)


def put_secret(name, value):
    """Benanntes Geheimnis ablegen (Name z. B. "archiv:self")."""
    if not NAME_RE.match(name or ""):
        raise VaultError("Ungueltiger Name des Geheimnisses.")
    _check_text("Geheimnis", value, 1)
    with _vault_lock():
        v = _load()
        key = _open_key(v)
        nonce = secrets.token_bytes(12)
        ct = _aesgcm(key).encrypt(nonce, value.encode("utf-8"), b"secret:" + name.encode("ascii"))
        v.setdefault("secrets", {})[name] = {"nonce": _b64(nonce), "ct": _b64(ct), "changed": time.strftime("%Y-%m-%d %H:%M:%S")}
        _save(v)


def _decrypt_secret(v, key, name):
    e = v.get("secrets", {}).get(name)
    if not e:
        return None
    try:
        return _aesgcm(key).decrypt(_unb64(e["nonce"]), _unb64(e["ct"]), b"secret:" + name.encode("ascii")).decode("utf-8")
    except VaultError:
        raise
    except Exception:
        raise VaultError("Geheimnis laesst sich nicht entschluesseln (Eintrag beschaedigt).")


def get_secret(name):
    """Benanntes Geheimnis im Klartext oder None, wenn es nicht existiert."""
    if not NAME_RE.match(name or ""):
        raise VaultError("Ungueltiger Name des Geheimnisses.")
    v = _load()
    return _decrypt_secret(v, _open_key(v), name)


def secret_from_copy(path, passphrase, name):
    """Geheimnis aus einer Kopie der Vault-Datei holen (Notfall: neues System, nur Archiv-Ordner und Master-Passwort vorhanden)."""
    try:
        v = json.load(open(path, encoding="utf-8"))
        k = v["kdf"]
        key = _derive(passphrase, _unb64(k["salt"]), int(k["n"]), int(k["r"]), int(k["p"]))
    except VaultError:
        raise
    except Exception:
        raise VaultError("Vault-Kopie fehlt oder ist beschaedigt.")
    if not _check_key(v, key):
        raise VaultError("Master-Passwort falsch.")
    return _decrypt_secret(v, key, name)


# --- Kommandozeile -------------------------------------------------------------

def _check_text(what, s, minlen):
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise VaultError("%s enthaelt Steuerzeichen." % what)
    if len(s) < minlen or len(s) > MAX_LEN:
        raise VaultError("%s: %d bis %d Zeichen." % (what, minlen, MAX_LEN))
    return s


def _read_secret(what, minlen=1):
    raw = sys.stdin.buffer.readline(MAX_LEN * 4 + 8)
    if not raw:
        raise VaultError("Keine Eingabe fuer %s erhalten." % what)
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise VaultError("%s: ungueltige Zeichenkodierung (UTF-8 erwartet)." % what)
    s = s.lstrip("\ufeff")
    if s.endswith("\n"):
        s = s[:-1]
    if s.endswith("\r"):
        s = s[:-1]
    return _check_text(what, s, minlen)


def init_vault(passphrase):
    """Neuen Vault anlegen und entsperren."""
    _check_text("Passphrase", passphrase, MIN_PASS)
    with _vault_lock():
        if _load() is not None:
            raise VaultError("Vault existiert bereits. Zum Aendern: change-passphrase.")
        salt = secrets.token_bytes(16)
        key = _derive(passphrase, salt, KDF_N, KDF_R, KDF_P)
        nonce = secrets.token_bytes(12)
        v = {"version": 1, "kdf": {"name": "scrypt", "n": KDF_N, "r": KDF_R, "p": KDF_P, "salt": _b64(salt)},
             "check": {"nonce": _b64(nonce), "ct": _b64(_aesgcm(key).encrypt(nonce, CHECK_PLAIN, b"check"))},
             "entries": {}, "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        _save(v)
        _write_key(key)


def _cmd_init():
    p1 = _read_secret("Passphrase", MIN_PASS)
    p2 = _read_secret("Passphrase (Wiederholung)", MIN_PASS)
    if p1 != p2:
        raise VaultError("Die beiden Passphrasen stimmen nicht ueberein.")
    init_vault(p1)
    print("OK: Vault eingerichtet und entsperrt.")


def _unlock_key(v, passphrase, guard=True):
    # guard=False: Aufrufer (Web-Anmeldung) hat eine eigene Sperre je Absender, damit Fremde nicht den Notzugang per SSH mitsperren
    if guard:
        _guard_check()
    k = v["kdf"]
    key = _derive(passphrase, _unb64(k["salt"]), int(k["n"]), int(k["r"]), int(k["p"]))
    if not _check_key(v, key):
        if not guard:
            raise VaultError("Master-Passwort falsch.")
        _guard_fail()
        g = _guard()
        rest = FAIL_LIMIT - g["fails"]
        raise VaultError("Passphrase falsch." + (" Noch %d Versuch(e) bis zur Sperre." % rest if rest > 0 else " Vault ist jetzt voruebergehend gesperrt."))
    if guard:
        _guard_reset()
    return key


def unlock(passphrase, guard=True):
    """Passphrase pruefen und den Schluessel in den RAM legen. VaultError bei falscher Passphrase."""
    v = _load()
    if v is None:
        raise VaultError("Vault ist noch nicht eingerichtet (zuerst init).")
    _write_key(_unlock_key(v, passphrase, guard))


def _cmd_unlock():
    p = _read_secret("Passphrase")
    unlock(p)
    print("OK: Vault entsperrt (Schluessel nur im RAM, bis zum naechsten Neustart).")


def _cmd_lock():
    try:
        if not os.path.islink(KEYFILE):
            with open(KEYFILE, "r+b") as f:
                f.write(b"\0" * 32)
        os.unlink(KEYFILE)
    except FileNotFoundError:
        pass
    print("OK: Vault gesperrt.")


def _cmd_set(acc_id):
    if not ID_RE.match(acc_id or ""):
        raise VaultError("Ungueltige Konto-ID (8 Zeichen 0-9 a-f).")
    pw = _read_secret("IMAP-Passwort")
    set_password(acc_id, pw)
    print("OK: Passwort fuer Konto %s gespeichert." % acc_id)


def _cmd_delete(acc_id):
    print("OK: Passwort fuer Konto %s entfernt." % acc_id if delete_entry(acc_id) else "Hinweis: fuer Konto %s war kein Passwort gespeichert." % acc_id)


def change_passphrase(old, new, guard=True):
    """Passphrase wechseln und alle Eintraege neu verschluesseln. Gibt die Zahl der IMAP-Passwoerter zurueck."""
    _check_text("neue Passphrase", new, MIN_PASS)
    with _vault_lock():
        v = _load()
        if v is None:
            raise VaultError("Vault ist noch nicht eingerichtet (zuerst init).")
        old_key = _unlock_key(v, old, guard)
        a_old = _aesgcm(old_key)
        plain = {}
        for i, e in v["entries"].items():
            plain[i] = a_old.decrypt(_unb64(e["nonce"]), _unb64(e["ct"]), b"imap:" + i.encode("ascii"))
        named = dict((n, _decrypt_secret(v, old_key, n)) for n in v.get("secrets", {}))
        salt = secrets.token_bytes(16)
        key = _derive(new, salt, KDF_N, KDF_R, KDF_P)
        a = _aesgcm(key)
        nonce = secrets.token_bytes(12)
        v["kdf"] = {"name": "scrypt", "n": KDF_N, "r": KDF_R, "p": KDF_P, "salt": _b64(salt)}
        v["check"] = {"nonce": _b64(nonce), "ct": _b64(a.encrypt(nonce, CHECK_PLAIN, b"check"))}
        for i, pw in plain.items():
            n = secrets.token_bytes(12)
            v["entries"][i] = {"nonce": _b64(n), "ct": _b64(a.encrypt(n, pw, b"imap:" + i.encode("ascii"))),
                               "changed": v["entries"][i].get("changed", "")}
        for name, val in named.items():
            n = secrets.token_bytes(12)
            v["secrets"][name] = {"nonce": _b64(n), "ct": _b64(a.encrypt(n, val.encode("utf-8"), b"secret:" + name.encode("ascii"))),
                                  "changed": v["secrets"][name].get("changed", "")}
        _save(v)
        _write_key(key)
    return len(plain)


def _cmd_change():
    old = _read_secret("alte Passphrase")
    p1 = _read_secret("neue Passphrase", MIN_PASS)
    p2 = _read_secret("neue Passphrase (Wiederholung)", MIN_PASS)
    if p1 != p2:
        raise VaultError("Die beiden neuen Passphrasen stimmen nicht ueberein.")
    n = change_passphrase(old, p1)
    print("OK: Passphrase geaendert, %d Passwort(e) neu verschluesselt, Vault entsperrt." % n)


def main(argv):
    os.umask(0o077)
    cmd = argv[1] if len(argv) > 1 else ""
    try:
        if cmd == "init" and len(argv) == 2:
            _cmd_init()
        elif cmd == "unlock" and len(argv) == 2:
            _cmd_unlock()
        elif cmd == "lock" and len(argv) == 2:
            _cmd_lock()
        elif cmd == "status" and len(argv) == 2:
            print(json.dumps(status()))
        elif cmd == "set" and len(argv) == 3:
            _cmd_set(argv[2])
        elif cmd == "delete" and len(argv) == 3:
            _cmd_delete(argv[2])
        elif cmd == "change-passphrase" and len(argv) == 2:
            _cmd_change()
        else:
            print("Aufruf: imap_vault.py init|unlock|lock|status|change-passphrase  oder  set|delete <KontoId>", file=sys.stderr)
            return 2
    except VaultLocked as e:
        print("FEHLER: " + str(e), file=sys.stderr)
        return 4
    except VaultError as e:
        print("FEHLER: " + str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
