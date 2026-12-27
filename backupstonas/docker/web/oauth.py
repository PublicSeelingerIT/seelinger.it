#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 1.0
# Beschreibung: Cloud-Konten per Anmeldung beim Anbieter verbinden (Microsoft, Google). Wird von server.py eingebunden, kein eigener Aufruf.
#   Eingabe (JSON per POST aus dem Dashboard, nur mit gueltiger Sitzung und gleicher Herkunft):
#     app:    provider Pflicht (microsoft|google), client_id Pflicht, client_secret Pflicht, expires Optional (JJJJ-MM-TT, Ablauf des Geheimnisses)
#     start:  provider Pflicht (bei Neuverbinden aus dem Konto), acct Optional (Kontonummer = neu verbinden)
#     finish: code und state Pflicht, oder url (eingefuegte Adresse der Zielseite, Ersatzweg ohne Domain)
#   Ablauf in Kurzfassung:
#     Pruefung:      einmaliger state, 10 Minuten gueltig, an die Sitzung gebunden; PKCE; Ruecksprung nur auf die eigene Adresse oder localhost.
#     Durchfuehrung: Code gegen Token tauschen, Adresse und Laufwerksart beim Anbieter abfragen, Konto anlegen oder neu verbinden (cloud_accounts.connect).
#     Ergebnis:      Antwort ohne Geheimnisse. App-Geheimnisse liegen verschluesselt im Vault; fuer die Erneuerung der Token braucht rclone sie auch in rclone.conf (600).
import base64, datetime, hashlib, json, os, re, secrets, shutil, threading, time, urllib.error, urllib.parse, urllib.request

import cloud_accounts as ca
import imap_vault

APPS = os.path.join(ca.DATA, "config", "oauth_apps.json")  # nur Client-ID und Ablaufdatum, keine Geheimnisse
MS = os.environ.get("OAUTH_MS_BASE", "https://login.microsoftonline.com/common/oauth2/v2.0")
GRAPH = os.environ.get("OAUTH_GRAPH_BASE", "https://graph.microsoft.com/v1.0")
GOOGLE_AUTH = os.environ.get("OAUTH_GOOGLE_AUTH", "https://accounts.google.com/o/oauth2/v2/auth")
GOOGLE_TOKEN = os.environ.get("OAUTH_GOOGLE_TOKEN", "https://oauth2.googleapis.com/token")
GOOGLE_API = os.environ.get("OAUTH_GOOGLE_API", "https://www.googleapis.com/drive/v3")
PROVIDERS = {
    "microsoft": {"label": "Microsoft", "auth": MS + "/authorize", "token": MS + "/token", "scope": "Files.ReadWrite User.Read offline_access"},
    "google": {"label": "Google", "auth": GOOGLE_AUTH, "token": GOOGLE_TOKEN, "scope": "https://www.googleapis.com/auth/drive"},
}
# Ersatzweg: hier lauscht nichts, der Browser zeigt eine leere Seite, deren Adresse ins Dashboard kopiert wird
LOCAL_REDIRECT = "http://localhost:53682/"
TTL = 600
MAX_PENDING = 50
WARN_DAYS = (30, 7, 0)

_lock = threading.Lock()
_pending = {}


class OAuthError(Exception):
    pass


# --- App-Daten (je Anbieter einmal) --------------------------------------------------------------------

def _apps():
    try:
        with open(APPS, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def apps(host):
    """Zustand fuer die Einstellungen, ohne Geheimnisse."""
    a = _apps()
    out = {}
    for p, meta in PROVIDERS.items():
        e = a.get(p) or {}
        out[p] = {"label": meta["label"], "ready": bool(e.get("client_id")), "client_id": e.get("client_id", ""), "expires": e.get("expires", "")}
    return {"ok": True, "apps": out, "redirects": [r for r in (auto_redirect(host), LOCAL_REDIRECT) if r], "auto": bool(auto_redirect(host))}


def save_app(d):
    p, cid, sec, exp = (str(d.get(k) or "").strip() for k in ("provider", "client_id", "client_secret", "expires"))
    if p not in PROVIDERS:
        raise OAuthError("Unbekannter Anbieter.")
    if not ca.CLIENT_RE.match(cid) or (p == "google" and not cid.endswith(".apps.googleusercontent.com")) \
            or (p == "microsoft" and not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", cid)):
        raise OAuthError("Die Client-ID passt nicht zu %s." % PROVIDERS[p]["label"])
    if not ca.CLIENT_RE.match(sec):
        raise OAuthError("Das Geheimnis enthält unerwartete Zeichen. Bitte den „Wert“ kopieren, nicht die ID des Geheimnisses.")
    if exp:
        try:
            datetime.date.fromisoformat(exp)
        except ValueError:
            raise OAuthError("Das Ablaufdatum ist ungültig.")
    # Probe mit einem erfundenen Code: ein falsches Geheimnis beantwortet der Anbieter mit invalid_client, alles andere heisst, dass die App bekannt ist
    try:
        _token_call(p, {"client_id": cid, "client_secret": sec, "grant_type": "authorization_code", "code": "probe", "redirect_uri": LOCAL_REDIRECT})
    except _ProviderError as e:
        if e.code in ("invalid_client", "unauthorized_client"):
            raise OAuthError("%s lehnt diese App-Daten ab. Bitte ID und Geheimnis prüfen." % PROVIDERS[p]["label"])
    except OAuthError:
        pass  # Anbieter gerade nicht erreichbar: trotzdem speichern
    imap_vault.put_secret("oauth:" + p, json.dumps({"client_id": cid, "client_secret": sec}))
    with _lock:
        a = _apps()
        a[p] = {"client_id": cid, "expires": exp, "saved": time.strftime("%Y-%m-%d")}
        ca._replace(APPS, json.dumps(a, indent=1) + "\n", 0o600)
    # neues Geheimnis derselben App: bestehende Konten laufen ohne neue Anmeldung weiter
    return {"ok": True, "renewed": ca.renew_secret(cid, sec)}


def _app(p):
    raw = imap_vault.get_secret("oauth:" + p)
    if not raw:
        return None
    return json.loads(raw)


def check_expiry(notify, today=None):
    """Einmal taeglich: 30 und 7 Tage vor Ablauf und am Ablauftag je eine Mail."""
    today = today or datetime.date.today()
    with _lock:
        a, dirty = _apps(), False
        for p, e in a.items():
            try:
                left = (datetime.date.fromisoformat(e.get("expires") or "") - today).days
            except (ValueError, AttributeError):
                continue
            due = [w for w in WARN_DAYS if left <= w]
            if due and e.get("warned", 999) > min(due):
                e["warned"], dirty = min(due), True
                notify("app_expiring", "Das Geheimnis der %s-App %s. Danach stoppt die Sicherung dieser Konten. Neues Geheimnis erzeugen und unter Einstellungen, Anbieter eintragen. Die Konten müssen nicht neu angemeldet werden." % (
                    PROVIDERS.get(p, {}).get("label", p), "läuft in %d Tagen ab (%s)" % (left, e["expires"]) if left > 0 else "ist am %s abgelaufen" % e["expires"]))
        if dirty:
            ca._replace(APPS, json.dumps(a, indent=1) + "\n", 0o600)


# --- Anmeldung ------------------------------------------------------------------------------------------

def auto_redirect(host):
    """Ruecksprung auf das Dashboard selbst: nur mit echtem Namen ohne Port (Google erlaubt keine IP-Adressen und keine internen Namen)."""
    h = (host or "").lower()
    if len(h) <= 253 and re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}", h) and not re.search(r"\.(local|lan|home|internal|intern|box|localdomain|test|example|invalid)$", h):
        return "https://" + h + "/oauth/callback"
    return None


def start(d, session, host):
    acct = d.get("acct")
    hint = ""
    p = str(d.get("provider") or "")
    if acct is not None:
        a = next((x for x in ca.accounts_from(ca.read_conf()) if str(x["idx"]) == str(acct)), None)
        if a is None:
            raise OAuthError("Unbekanntes Konto.")
        p, hint = "google" if a["type"] == "drive" else "microsoft", a["onedrive_email"]
    if p not in PROVIDERS:
        raise OAuthError("Unbekannter Anbieter.")
    app = _app(p)
    if app is None:
        return {"ok": False, "need_app": p, "error": "Für %s fehlt noch die einmalige Einrichtung." % PROVIDERS[p]["label"]}
    redirect = auto_redirect(host) if d.get("mode") != "paste" else None
    mode = "auto" if redirect else "paste"
    redirect = redirect or LOCAL_REDIRECT
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    q = {"client_id": app["client_id"], "response_type": "code", "redirect_uri": redirect, "scope": PROVIDERS[p]["scope"], "state": state,
         "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256"}
    if p == "google":
        q.update({"access_type": "offline", "prompt": "consent select_account"})
    else:
        q.update({"response_mode": "query", "prompt": "select_account"})
    if hint:
        q["login_hint"] = hint
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if v["until"] < now]:
            del _pending[k]
        while len(_pending) >= MAX_PENDING:
            del _pending[min(_pending, key=lambda k: _pending[k]["until"])]
        _pending[state] = {"provider": p, "verifier": verifier, "redirect": redirect, "session": session, "acct": acct, "until": now + TTL}
    return {"ok": True, "mode": mode, "url": PROVIDERS[p]["auth"] + "?" + urllib.parse.urlencode(q)}


class _ProviderError(OAuthError):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def _http(req):
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read(1048576).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read(65536).decode("utf-8", "replace"))
        except ValueError:
            j = {}
        j = j if isinstance(j, dict) else {}
        err = j.get("error")
        code = err if isinstance(err, str) else str((err or {}).get("code") or e.code)
        desc = str(j.get("error_description") or ((err or {}).get("message") if isinstance(err, dict) else "") or "")
        raise _ProviderError(re.sub(r"[^A-Za-z0-9_.-]", "", code)[:60], explain(code, desc))
    except (OSError, ValueError):
        raise OAuthError("Der Anbieter ist gerade nicht erreichbar. Bitte noch einmal versuchen.")


def explain(code, desc):
    """Fehler des Anbieters in einen Satz mit Loesung uebersetzen."""
    t = "%s %s" % (code, desc)
    for pat, txt in (
            (r"AADSTS(65001|65004|90094|900941|90097)|admin_policy_enforced|consent_required", "Die Firma erlaubt diese App noch nicht. Ein Administrator muss einmal zustimmen, danach klappt die Anmeldung."),
            (r"access_denied|AADSTS50126", "Die Anmeldung wurde abgebrochen."),
            (r"AADSTS50011|redirect_uri_mismatch", "Die Adresse des Dashboards ist in der App nicht eingetragen (Einstellungen → Anbieter)."),
            (r"AADSTS7000222|AADSTS7000215|invalid_client|unauthorized_client|AADSTS700016", "Das Geheimnis der App ist ungültig oder abgelaufen. Bitte unter Einstellungen → Anbieter neu eintragen."),
            (r"invalid_grant", "Die Anmeldung ist abgelaufen. Bitte noch einmal starten."),
            (r"mysite|itemNotFound|ResourceNotFound|SPO license", "Dieses Konto hat kein OneDrive (keine Lizenz oder noch nie geöffnet)."),
            (r"accessNotConfigured|SERVICE_DISABLED|has not been used in project", "Im Google-Projekt ist die Google Drive API nicht aktiviert.")):
        if re.search(pat, t, re.I):
            return txt
    m = re.search(r"AADSTS\d+", t)
    return "Der Anbieter meldet einen Fehler (%s)." % (m.group(0) if m else re.sub(r"[^A-Za-z0-9_.-]", "", code)[:60] or "unbekannt")


def _token_call(p, form):
    return _http(urllib.request.Request(PROVIDERS[p]["token"], data=urllib.parse.urlencode(form).encode(), headers={"Accept": "application/json", "User-Agent": "BackupsToNAS"}))


def _get(url, token):
    return _http(urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json", "User-Agent": "BackupsToNAS"}))


def _identity(p, access):
    if p == "google":
        j = _get(GOOGLE_API + "/about?fields=user(emailAddress),storageQuota(usageInDrive)", access)
        return {"type": "drive", "email": (j.get("user") or {}).get("emailAddress"), "used": (j.get("storageQuota") or {}).get("usageInDrive")}
    me = _get(GRAPH + "/me?$select=mail,userPrincipalName", access)
    drv = _get(GRAPH + "/me/drive", access)
    kind = drv.get("driveType")
    if kind not in ("personal", "business"):
        raise OAuthError("Dieses Konto hat kein eigenes OneDrive.")
    mail = next((m for m in (me.get("mail"), me.get("userPrincipalName")) if isinstance(m, str) and ca.EMAIL_RE.match(m)), None)
    return {"type": "onedrive" if kind == "personal" else "onedrive-business", "email": mail, "drive_id": drv.get("id"), "used": (drv.get("quota") or {}).get("used")}


def finish(d, session):
    """Code einloesen und Konto eintragen."""
    if d.get("url"):
        u = urllib.parse.urlparse(str(d["url"]).strip()[:8192])
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if "state" not in q:
            raise OAuthError("In dieser Adresse fehlt die Anmeldung. Bitte die ganze Adresse der leeren Seite kopieren.")
    else:
        q = d
    code, state, err = (str(q.get(k) or "") for k in ("code", "state", "error"))
    with _lock:
        e = _pending.get(state)
        # an die Sitzung gebunden: ein fremder Aufruf verbraucht den Vorgang nicht
        if e and secrets.compare_digest(e["session"], session):
            del _pending[state]
        else:
            e = None
    if e is None or e["until"] < time.time():
        raise OAuthError("Diese Anmeldung ist abgelaufen oder wurde schon benutzt. Bitte noch einmal starten.")
    if err:
        raise OAuthError(explain(err, str(q.get("error_description") or "")))
    if not code or len(code) > 4096:
        raise OAuthError("Der Anbieter hat keine Anmeldung geliefert. Bitte noch einmal starten.")
    p = e["provider"]
    app = _app(p)
    if app is None:
        raise OAuthError("Die App-Daten fehlen (Einstellungen → Anbieter).")
    t = _token_call(p, {"client_id": app["client_id"], "client_secret": app["client_secret"], "grant_type": "authorization_code", "code": code,
                        "redirect_uri": e["redirect"], "code_verifier": e["verifier"]})
    if not all(isinstance(t.get(k), str) and t[k] for k in ("access_token", "refresh_token")):
        raise OAuthError("Der Anbieter hat keinen dauerhaften Zugang geliefert. Bitte noch einmal anmelden und alle Rechte erlauben.")
    if p == "google" and PROVIDERS[p]["scope"] not in str(t.get("scope", "")).split():
        raise OAuthError("Der Zugriff auf Google Drive wurde nicht erlaubt. Bitte noch einmal anmelden und das Häkchen setzen.")
    info = _identity(p, t["access_token"])
    exp = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=max(60, int(t.get("expires_in") or 3600) - 60))
    token = {"access_token": t["access_token"], "token_type": "Bearer", "refresh_token": t["refresh_token"], "expiry": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}
    idx, created = ca.connect(info, token, app["client_id"], app["client_secret"], e["acct"])
    a = next(x for x in ca.accounts_from(ca.read_conf()) if x["idx"] == idx)
    ok, msg = ca.test_remote(a["remote"])
    try:
        used = int(info.get("used") or 0)
    except (TypeError, ValueError):
        used = 0
    try:
        free = shutil.disk_usage(ca.BACKUP_ROOT).free
    except OSError:
        free = 0
    return {"ok": True, "idx": idx, "created": created, "email": a["onedrive_email"], "tested": ok, "test_msg": msg, "used": used, "free": free}


def api(action, d, session, host):
    """Einstieg fuer server.py. Rueckgabe (HTTP-Status, Antwort)."""
    try:
        if action == "apps":
            return 200, apps(host)
        if action == "app":
            return 200, save_app(d)
        if action == "start":
            return 200, start(d, session, host)
        if action == "finish":
            return 200, finish(d, session)
        return 404, {"ok": False, "error": "Unbekannte Aktion."}
    except (OAuthError, ValueError) as e:
        return 200, {"ok": False, "error": str(e)}
    except imap_vault.VaultLocked:
        return 200, {"ok": False, "error": "Der Passwort-Vault ist gesperrt. Bitte ab- und wieder anmelden."}
    except imap_vault.VaultError as e:
        return 200, {"ok": False, "error": str(e)}
