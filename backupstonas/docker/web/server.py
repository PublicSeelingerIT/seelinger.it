#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 2.3
# Beschreibung: Web-Server der Oberflaeche. Ab 2.0 nur noch ueber HTTPS, mit Anmeldeseite, Sitzung und einem Master-Passwort (= Passphrase des Vaults).
#   Eingabe (Umgebungsvariablen, alle Optional):
#     BACKUP_HTTPS_PORT   Port fuer HTTPS (Standard 18443)
#     BACKUP_WEB_PORT     Port fuer HTTP (Standard 18080), leitet nur auf HTTPS um
#     BACKUP_PUBLIC_URL   feste Adresse hinter einem Reverse-Proxy, z. B. https://backup.example.com (Ziel der Umleitung)
#     BACKUP_CERT_NAMES   Namen/IPs im selbst erstellten Zertifikat, mit Komma getrennt (z. B. 192.168.1.10,nas)
#     BACKUP_TRUSTED_PROXY IP des Reverse-Proxys; nur von dort wird X-Forwarded-For fuer die Fehlversuchssperre ausgewertet
#                          (ohne Neustart aenderbar: dieselbe IP in /data/config/trusted_proxy schreiben)
#   Ab 2.1: Cloud-Konten per Anmeldung beim Anbieter (/api/oauth/*, Ruecksprung /oauth/callback, siehe oauth.py).
#   Ablauf in Kurzfassung:
#     Pruefung:      Sitzung (Cookie __Host-btn: Secure, HttpOnly, SameSite=Strict), bei POST zusaetzlich gleiche Herkunft (Origin Pflicht), Pfade nur unter static/ und cgi-bin/.
#     Durchfuehrung: Anmelden prueft das Master-Passwort am Vault und entsperrt ihn; Ersteinrichtung nur mit altem Dashboard-Login oder Einrichtungs-Code aus dem Container-Protokoll.
#     Ergebnis:      Dateien aus static/, Ausgabe der CGI-Skripte. Passwoerter stehen nie in Protokoll, URL oder Umgebung.
import signal
import base64, datetime, hashlib, hmac, html, http.server, ipaddress, json, os, re, secrets, socket, ssl, subprocess, sys, threading, time
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.environ.get('BACKUP_SCRIPTS', os.path.join(os.path.dirname(BASE), 'scripts'))
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, BASE)
import imap_vault  # noqa: E402
import oauth  # noqa: E402

DATA = os.environ.get('BACKUP_DATA_DIR', '/data')
CONFIG = os.path.join(DATA, 'config')
LEGACY_AUTH = os.path.join(CONFIG, 'web_auth.json')
SETUP_CODE = os.path.join(CONFIG, 'setup_code')
MASTER_SEEN = os.path.join(CONFIG, 'master_seen')  # Merker: schon einmal mit dem Master-Passwort angemeldet (Umstellungshinweis entfaellt)
TLS_DIR = os.path.join(CONFIG, 'tls')
PORT = int(os.environ.get('BACKUP_WEB_PORT', '18080'))
PORT_TLS = int(os.environ.get('BACKUP_HTTPS_PORT', '18443'))
PUBLIC_URL = os.environ.get('BACKUP_PUBLIC_URL', '').rstrip('/')
TRUSTED_PROXY = os.environ.get('BACKUP_TRUSTED_PROXY', '')
STATIC_ROOT = os.path.realpath(os.path.join(BASE, 'static'))
CGI_ROOT = os.path.realpath(os.path.join(BASE, 'cgi-bin'))
COOKIE = '__Host-btn'
SESSION_MAX = 12 * 3600
MAX_BODY = 1048576
FAIL_LIMIT = 5
FAIL_LOCK = 15 * 60
# ohne Anmeldung erreichbar (Anmeldeseite)
PUBLIC_FILES = ('/static/login.html',)

MIME = {
    '.html': 'text/html; charset=utf-8',
    '.css': 'text/css',
    '.js': 'application/javascript',
    '.json': 'application/json',
    '.png': 'image/png',
    '.svg': 'image/svg+xml',
    '.ico': 'image/x-icon',
    '.ps1': 'text/plain; charset=utf-8',
    '.txt': 'text/plain; charset=utf-8',
}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


def trusted_proxy():
    out = {TRUSTED_PROXY} if TRUSTED_PROXY else set()
    try:
        with open(os.path.join(CONFIG, 'trusted_proxy'), encoding='ascii') as f:
            out.add(str(ipaddress.ip_address(f.read(64).strip())))
    except (OSError, ValueError):
        pass
    return out


def inside(path, root):
    """True, wenn der aufgeloeste Pfad unterhalb von root liegt (schuetzt vor ../ und Symlinks)."""
    p = os.path.realpath(path)
    return p == root or p.startswith(root + os.sep)


# --- Sitzungen (nur im Speicher: nach einem Neustart ist jeder abgemeldet und der Vault gesperrt) ---

class Sessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {}

    @staticmethod
    def _h(token):
        return hashlib.sha256(token.encode('ascii', 'ignore')).hexdigest()

    def create(self):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            self.data = {k: v for k, v in self.data.items() if v > now}
            self.data[self._h(token)] = now + SESSION_MAX
        return token

    def valid(self, token):
        with self.lock:
            return bool(token) and self.data.get(self._h(token), 0) > time.time()

    def drop(self, token):
        with self.lock:
            self.data.pop(self._h(token or ''), None)

    def clear(self):
        with self.lock:
            self.data = {}


class Throttle:
    """Sperre je Absender: 5 Fehlversuche -> 15 min, danach verdoppelt (hoechstens 24 h)."""
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {}

    def wait(self, who):
        with self.lock:
            return max(0, int(self.data.get(who, (0, 0))[1] - time.time()))

    def fail(self, who):
        """Zaehlt einen Fehlversuch; True, wenn damit eine Sperre beginnt."""
        with self.lock:
            if len(self.data) > 5000:
                now = time.time()
                self.data = {k: v for k, v in self.data.items() if v[1] > now}
            n = self.data.get(who, (0, 0))[0] + 1
            until = time.time() + min(86400, FAIL_LOCK * 2 ** (n - FAIL_LIMIT)) if n >= FAIL_LIMIT else 0
            self.data[who] = (n, until)
            return n >= FAIL_LIMIT

    def ok(self, who):
        with self.lock:
            self.data.pop(who, None)


SESSIONS = Sessions()
THROTTLE = Throttle()
# scrypt braucht 128 MB je Pruefung: nie mehrere gleichzeitig, kurze Warteschlange
AUTH_GATE = threading.BoundedSemaphore(4)
AUTH_ONE = threading.Lock()


def notify(code, text):
    def go():
        try:
            subprocess.run([sys.executable, imap_vault.SEND_MAIL, '--notice', code, text], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


# --- Anmeldung ------------------------------------------------------------------------------------

def legacy_ok(user, pw):
    """Prueft das alte Dashboard-Login (bis 1.19) - nur noch fuer die einmalige Umstellung."""
    try:
        a = json.load(open(LEGACY_AUTH, encoding='utf-8'))
        calc = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), bytes.fromhex(a['salt']), int(a['iter'])).hex()
        return hmac.compare_digest(user.encode('utf-8'), a['user'].encode('utf-8')) & hmac.compare_digest(calc.encode(), a['hash'].encode())
    except Exception:
        return False


def setup_code():
    """Einrichtungs-Code fuer eine neue Installation: verhindert, dass Fremde im Netz zuerst ein Passwort setzen."""
    try:
        c = open(SETUP_CODE, encoding='ascii').read().strip()
        if re.fullmatch(r'[A-Z2-9]{4}-[A-Z2-9]{4}', c):
            return c
    except OSError:
        pass
    abc = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    c = '-'.join(''.join(secrets.choice(abc) for _ in range(4)) for _ in range(2))
    os.makedirs(CONFIG, exist_ok=True)
    fd = os.open(SETUP_CODE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(c + '\n')
    return c


def auth_state():
    """'login' = Vault vorhanden, 'upgrade' = altes Dashboard-Login vorhanden, 'setup' = neue Installation."""
    if os.path.exists(imap_vault.VAULT):
        return 'login'
    return 'upgrade' if os.path.exists(LEGACY_AUTH) else 'setup'


def do_auth(action, d, who):
    """Fuehrt login/setup aus. Rueckgabe (Status, Antwort, angemeldet?)."""
    wait = THROTTLE.wait(who)
    if wait:
        return 429, {'ok': False, 'error': 'Zu viele Fehlversuche. Bitte in %d Minuten erneut versuchen.' % (wait // 60 + 1)}, False
    if not AUTH_GATE.acquire(blocking=False):
        return 429, {'ok': False, 'error': 'Gerade laufen mehrere Anmeldungen. Bitte kurz warten.'}, False
    try:
        with AUTH_ONE:
            st = auth_state()
            pw = str(d.get('password', ''))
            if action == 'login':
                if st != 'login':
                    return 409, {'ok': False, 'error': 'Zuerst ein Master-Passwort festlegen.'}, False
                try:
                    imap_vault.unlock(pw, guard=False)
                except imap_vault.VaultError as e:
                    wrong = 'falsch' in str(e)
                    if wrong and THROTTLE.fail(who):
                        notify('web_lockout', '%d Fehlversuche bei der Anmeldung am Dashboard, Absender %s.' % (FAIL_LIMIT, who))
                    return 403, {'ok': False, 'error': 'Das Master-Passwort stimmt nicht.' if wrong else str(e)}, False
            else:
                if st == 'login':
                    return 409, {'ok': False, 'error': 'Das Master-Passwort ist schon festgelegt.'}, False
                if st == 'upgrade':
                    ok, msg = legacy_ok(str(d.get('old_user', '')), str(d.get('old_password', ''))), 'Das bisherige Dashboard-Login stimmt nicht.'
                else:
                    ok = hmac.compare_digest(str(d.get('code', '')).strip().upper().encode(), setup_code().encode())
                    msg = 'Der Einrichtungs-Code stimmt nicht.'
                if not ok:
                    THROTTLE.fail(who)
                    return 403, {'ok': False, 'error': msg}, False
                if pw != str(d.get('password2', '')):
                    return 400, {'ok': False, 'error': 'Die beiden Eingaben stimmen nicht überein.'}, False
                if len(pw) < imap_vault.MIN_PASS:
                    return 400, {'ok': False, 'error': 'Das Master-Passwort braucht mindestens %d Zeichen.' % imap_vault.MIN_PASS}, False
                try:
                    imap_vault.init_vault(pw)
                except imap_vault.VaultError as e:
                    return 400, {'ok': False, 'error': str(e)}, False
                try:
                    os.unlink(SETUP_CODE)
                except OSError:
                    pass
            THROTTLE.ok(who)
            open(MASTER_SEEN, 'w').close()
            self_backup(20)
            return 200, {'ok': True}, True
    finally:
        AUTH_GATE.release()


def self_backup(older=None):
    """Eigensicherung im Hintergrund anstossen (nach Anmeldung bzw. Passwortwechsel, damit die Notfallkopie zum Master-Passwort passt)."""
    cmd = [sys.executable, os.path.join(SCRIPTS, 'archive.py'), 'self'] + (['--if-older', str(older)] if older else [])
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def change_master(d):
    pw = str(d.get('password', ''))
    if pw != str(d.get('password2', '')):
        return 400, {'ok': False, 'error': 'Die beiden neuen Eingaben stimmen nicht überein.'}
    if len(pw) < imap_vault.MIN_PASS:
        return 400, {'ok': False, 'error': 'Das Master-Passwort braucht mindestens %d Zeichen.' % imap_vault.MIN_PASS}
    with AUTH_ONE:
        try:
            imap_vault.change_passphrase(str(d.get('old_password', '')), pw, guard=False)
        except imap_vault.VaultError as e:
            return 403, {'ok': False, 'error': 'Das bisherige Master-Passwort stimmt nicht.' if 'falsch' in str(e) else str(e)}
    self_backup()
    return 200, {'ok': True}


# --- HTTP -----------------------------------------------------------------------------------------

class Base(http.server.BaseHTTPRequestHandler):
    server_version = 'BackupsToNAS'
    sys_version = ''
    timeout = 60

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)

    def log_request(self, code='-', size='-'):
        # nur Pfad ohne Parameter protokollieren
        print('%s %s %s %s' % (self.client_address[0], self.command, (self.path or '').split('?')[0][:200], getattr(code, 'value', code)), flush=True)


class Redirect(Base):
    """HTTP-Port: liefert nichts aus, leitet nur auf HTTPS um."""
    def go(self):
        if self.path == '/healthz':
            body = b'ok\n'
            self.send_response(200)
        else:
            host = (self.headers.get('Host') or '').rsplit(':', 1)[0] if not (self.headers.get('Host') or '').endswith(']') else self.headers.get('Host')
            if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:]+\]', host or ''):
                host = 'localhost'
            body = b''
            self.send_response(307)
            self.send_header('Location', (PUBLIC_URL or 'https://%s:%d' % (host, PORT_TLS)) + '/')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    do_GET = do_POST = do_HEAD = go


class Handler(Base):
    def setup(self):
        # TLS-Handshake erst im Arbeits-Thread, damit eine haengende Verbindung den Server nicht blockiert
        self.request.settimeout(self.timeout)
        self.request.do_handshake()
        super().setup()

    def client(self):
        ip = self.client_address[0]
        if ip in trusted_proxy():
            fwd = (self.headers.get('X-Forwarded-For') or '').split(',')[-1].strip()
            try:
                return str(ipaddress.ip_address(fwd))
            except ValueError:
                pass
        return ip

    def token(self):
        for part in (self.headers.get('Cookie') or '').split(';'):
            k, _, v = part.strip().partition('=')
            if k == COOKIE:
                return v
        return ''

    def same_origin(self):
        """POST nur von der eigenen Seite: Browser senden Origin immer mit, fehlt es, wird abgelehnt."""
        o = urlparse(self.headers.get('Origin') or '')
        if o.scheme != 'https' or not o.netloc:
            return False
        allowed = {self.headers.get('Host', '')}
        if PUBLIC_URL:
            allowed.add(urlparse(PUBLIC_URL).netloc)
        return o.netloc in allowed

    def headers_common(self, ctype, length):
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(length))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', CSP)

    def send_json(self, code, obj, cookie=None):
        b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.headers_common('application/json; charset=utf-8', len(b))
        if cookie is not None:
            self.send_header('Set-Cookie', '%s=%s; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=%d' % (COOKIE, cookie, SESSION_MAX if cookie else 0))
        self.end_headers()
        self.wfile.write(b)

    def redirect(self, to):
        self.send_response(303)
        self.send_header('Location', to)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def body(self):
        try:
            n = int(self.headers.get('Content-Length', 0))
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            return None
        return self.rfile.read(n)

    def serve_static(self, path):
        if not os.path.isfile(path):
            self.send_error(404)
            return
        with open(path, 'rb') as f:
            data = f.read()
        self.send_response(200)
        self.headers_common(MIME.get(os.path.splitext(path)[1], 'application/octet-stream'), len(data))
        self.end_headers()
        self.wfile.write(data)

    def run_cgi(self, script, body):
        env = os.environ.copy()
        env['REQUEST_METHOD'] = self.command
        env['QUERY_STRING'] = self.path.split('?', 1)[1] if '?' in self.path else ''
        env['CONTENT_LENGTH'] = str(len(body))
        env['CONTENT_TYPE'] = self.headers.get('Content-Type', '')
        try:
            r = subprocess.run([sys.executable, script], input=body, capture_output=True, env=env, timeout=300 if script.endswith("nas-restore.py") else 120)
        except subprocess.TimeoutExpired:
            self.send_json(504, {'ok': False, 'error': 'Zeitüberschreitung.'})
            return
        out = r.stdout.replace(b'\r\n', b'\n')
        _, sep, payload = out.partition(b'\n\n')
        if not sep:
            print('CGI-Fehler %s: %s' % (os.path.basename(script), r.stderr.decode(errors='replace').strip()[-300:]), flush=True)
            self.send_json(500, {'ok': False, 'error': 'Interner Fehler.'})
            return
        self.send_response(200)
        self.headers_common('application/json; charset=utf-8', len(payload))
        self.end_headers()
        self.wfile.write(payload)

    def api_auth(self, action, body):
        if self.command == 'GET' and action == 'state':
            self.send_json(200, {'ok': True, 'state': auth_state(), 'signed_in': SESSIONS.valid(self.token()), 'hint': os.path.exists(LEGACY_AUTH) and not os.path.exists(MASTER_SEEN), 'min': imap_vault.MIN_PASS})
            return
        if self.command != 'POST':
            self.send_json(405, {'ok': False, 'error': 'Nur per POST.'})
            return
        if action == 'logout':
            SESSIONS.drop(self.token())
            self.send_json(200, {'ok': True}, cookie='')
            return
        try:
            d = json.loads(body.decode('utf-8'))
            if not isinstance(d, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            self.send_json(400, {'ok': False, 'error': 'Ungültige Anfrage.'})
            return
        if action in ('login', 'setup'):
            code, obj, ok = do_auth(action, d, self.client())
            self.send_json(code, obj, cookie=SESSIONS.create() if ok else None)
            return
        if action == 'change':
            if not SESSIONS.valid(self.token()):
                self.send_json(401, {'ok': False, 'error': 'Bitte neu anmelden.', 'login': True})
                return
            code, obj = change_master(d)
            if code == 200:
                # alle anderen Sitzungen beenden, diese erneuern
                SESSIONS.clear()
                self.send_json(code, obj, cookie=SESSIONS.create())
            else:
                self.send_json(code, obj)
            return
        self.send_json(404, {'ok': False, 'error': 'Unbekannte Aktion.'})

    def api_oauth(self, action, body):
        token = self.token()
        if not SESSIONS.valid(token):
            self.send_json(401, {'ok': False, 'error': 'Bitte neu anmelden.', 'login': True})
            return
        if (self.command == 'GET') != (action == 'apps'):
            self.send_json(405, {'ok': False, 'error': 'Falsche Methode.'})
            return
        try:
            d = json.loads(body.decode('utf-8')) if body else {}
            if not isinstance(d, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            self.send_json(400, {'ok': False, 'error': 'Ungültige Anfrage.'})
            return
        try:
            code, obj = oauth.api(action, d, Sessions._h(token), self.headers.get('Host', ''))
        except Exception as e:
            # nur die Art des Fehlers, keine Werte (koennten Token enthalten)
            print('Fehler in oauth/%s: %s' % (re.sub(r'[^a-z]', '', action)[:20], type(e).__name__), flush=True)
            code, obj = 500, {'ok': False, 'error': 'Interner Fehler.'}
        self.send_json(code, obj)

    def handle_path(self):
        path = self.path.split('?')[0]
        if path == '/healthz':
            self.send_json(200, {'ok': True})
            return
        body = b''
        if self.command == 'POST':
            body = self.body()
            if body is None:
                self.send_json(413, {'ok': False, 'error': 'Anfrage zu groß.'})
                return
            if not self.same_origin():
                self.send_json(403, {'ok': False, 'error': 'Fremde Herkunft.'})
                return
        if path.startswith('/api/auth/'):
            self.api_auth(path[len('/api/auth/'):], body)
            return
        if path.startswith('/api/oauth/'):
            self.api_oauth(path[len('/api/oauth/'):], body)
            return
        if path == '/oauth/callback' and self.command == 'GET':
            # Rueckkehr vom Anbieter: kommt ohne Cookie an (SameSite=Strict). Die Seite ist statisch und loest den Code mit Sitzung per POST ein.
            self.serve_static(os.path.join(STATIC_ROOT, 'oauth.html'))
            return
        if path in PUBLIC_FILES or path == '/login':
            self.serve_static(os.path.join(STATIC_ROOT, 'login.html'))
            return
        if not SESSIONS.valid(self.token()):
            if path.startswith('/cgi-bin/'):
                self.send_json(401, {'ok': False, 'error': 'Bitte neu anmelden.', 'login': True})
            else:
                self.redirect('/login')
            return
        if path == '/':
            path = '/static/index.html'
        full = os.path.join(BASE, path.lstrip('/'))
        if path.startswith('/cgi-bin/') and path.endswith('.py') and os.path.isfile(full) and inside(full, CGI_ROOT):
            self.run_cgi(full, body)
        elif self.command == 'GET' and inside(full, STATIC_ROOT):
            self.serve_static(full)
        else:
            self.send_error(404)

    do_GET = do_POST = handle_path


# --- Zertifikat -----------------------------------------------------------------------------------

def ensure_cert():
    """Eigenes Zertifikat (fuer den direkten Zugang ohne Reverse-Proxy). Eigene Dateien cert.pem/key.pem werden nicht ueberschrieben."""
    crt, key = os.path.join(TLS_DIR, 'cert.pem'), os.path.join(TLS_DIR, 'key.pem')
    if os.path.exists(crt) and os.path.exists(key):
        return crt, key
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    names = [n.strip() for n in os.environ.get('BACKUP_CERT_NAMES', '').split(',') if n.strip()] + ['backupstonas', 'localhost', '127.0.0.1']
    sans = []
    for n in dict.fromkeys(names):
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            if re.fullmatch(r'[A-Za-z0-9.-]{1,253}', n):
                sans.append(x509.DNSName(n))
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'BackupsToNAS')])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=3650))
         .add_extension(x509.SubjectAlternativeName(sans), False)
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
         .sign(k, hashes.SHA256()))
    os.makedirs(TLS_DIR, mode=0o700, exist_ok=True)
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with open(crt, 'wb') as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))
    return crt, key


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # abgebrochene Verbindungen und fehlgeschlagene TLS-Handshakes (z. B. unbekanntes Zertifikat) nicht als Stacktrace protokollieren
        e = sys.exc_info()[1]
        if not isinstance(e, (OSError, ssl.SSLError)):
            super().handle_error(request, client_address)


def daily():
    """Einmal taeglich: an ablaufende App-Geheimnisse erinnern."""
    while True:
        try:
            oauth.check_expiry(notify)
        except Exception as e:
            print('Ablaufpruefung: %s' % type(e).__name__, flush=True)
        time.sleep(86400)


def main():
    os.umask(0o022)
    # als erster Prozess im Container wuerde SIGTERM sonst ignoriert und jedes Stoppen dauerte 60 Sekunden
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(*ensure_cert())
    https = Server(('0.0.0.0', PORT_TLS), Handler)
    https.socket = ctx.wrap_socket(https.socket, server_side=True, do_handshake_on_connect=False)
    plain = Server(('0.0.0.0', PORT), Redirect)
    threading.Thread(target=plain.serve_forever, daemon=True).start()
    threading.Thread(target=daily, daemon=True).start()
    if auth_state() == 'setup':
        print('Neue Installation. Einrichtungs-Code fuer die erste Anmeldung: %s' % setup_code(), flush=True)
    print('Oberflaeche: HTTPS auf Port %d, HTTP auf Port %d leitet um.' % (PORT_TLS, PORT), flush=True)
    https.serve_forever()


if __name__ == '__main__':
    main()
