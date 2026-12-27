#!/usr/bin/env python3
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 1.0
# Beschreibung: Findet den IMAP-Server zu einer E-Mail-Adresse (Dashboard, "Postfach hinzufuegen").
#   Eingabe: address Pflicht "E-Mail-Adresse". Ein Passwort wird hier weder angenommen noch gesendet.
#   Ablauf in Kurzfassung:
#     Pruefung:      Adresse; Abfragen nur per HTTPS, nur an oeffentliche Adressen, feste Zeitlimits, keine Weiterleitung auf andere Protokolle.
#     Durchfuehrung: 1. Autoconfig der Domain, 2. Thunderbird-Datenbank, 3. dasselbe fuer den Mailanbieter hinter der Domain (MX), 4. imap.<domain>.
#                    Jeder Treffer muss auf dem Port mit gueltigem Zertifikat als IMAP-Server antworten.
#     Ergebnis:      JSON host, port, security, user, hint - oder ein Fehlertext. An die Datenbank geht nur der Teil hinter dem @.
import http.client, json, os, re, secrets, socket, ssl, struct, sys, urllib.parse
import ipaddress
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

ISPDB = os.environ.get("MAIL_ISPDB", "https://autoconfig.thunderbird.net/v1.1/")
RESOLV = os.environ.get("MAIL_RESOLV", "/etc/resolv.conf")
DOM_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
ADDR_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}$")
MAX_XML = 131072
# Anbieter, bei denen das normale Kennwort nicht reicht
HINTS = ((r"(^|\.)(gmail|googlemail|google)\.com$", "Google verlangt ein App-Passwort: myaccount.google.com/apppasswords"),
         (r"(^|\.)gmx\.(net|de|at|ch)$|(^|\.)web\.de$", "GMX und Web.de: Den IMAP-Zugriff zuerst im Webmail unter „E-Mail-Einstellungen → POP3/IMAP“ einschalten. Mit Zwei-Faktor-Anmeldung ist ein App-Passwort nötig."),
         (r"(^|\.)(icloud|me|mac)\.com$|(^|\.)mail\.me\.com$", "Apple verlangt ein App-Passwort: account.apple.com → Anmeldung und Sicherheit"),
         (r"(^|\.)yahoo\.(com|de)$", "Yahoo verlangt ein App-Passwort (Kontosicherheit)."))
MS_RE = re.compile(r"(^|\.)((outlook|hotmail|live|msn|office365)\.[a-z]{2,3}|mx\.microsoft)$")
MS_TEXT = "Dieses Postfach liegt bei Microsoft. Microsoft erlaubt dort keine Anmeldung mit Passwort, es lässt sich so noch nicht sichern."


def public_ip(host):
    """Erste oeffentliche Adresse eines Namens oder None (interne Ziele werden nie angesprochen)."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    ips = [i[4][0] for i in infos]
    if not ips or not all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in ips):
        return None
    return sorted(ips, key=lambda ip: ":" in ip)[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    """Verbindet genau mit der geprueften Adresse (der Name kann sich zwischen Pruefung und Abruf nicht aendern), Zertifikat gilt fuer den Namen."""
    def connect(self):
        ip = public_ip(self.host)
        if not ip:
            raise OSError("keine oeffentliche Adresse")
        raw = socket.create_connection((ip, self.port), self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


def fetch(url):
    for _ in range(3):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not DOM_RE.match((u.hostname or "").lower()) or u.port not in (None, 443):
            return None
        c = PinnedHTTPS(u.hostname, timeout=5)
        try:
            c.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""), headers={"User-Agent": "BackupsToNAS", "Accept": "text/xml, application/xml"})
            r = c.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urllib.parse.urljoin(url, r.getheader("Location"))
                continue
            data = r.read(MAX_XML + 1)
            return data if r.status == 200 and len(data) <= MAX_XML else None
        except (OSError, http.client.HTTPException, ValueError):
            return None
        finally:
            c.close()
    return None


def parse(data, address):
    """IMAP-Eintraege aus einer Autoconfig-Datei, SSL vor STARTTLS. Unverschluesselte Eintraege werden verworfen."""
    if not data or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return []
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    local, _, dom = address.partition("@")
    out = []
    for s in root.iter("incomingServer"):
        if (s.get("type") or "").lower() != "imap":
            continue
        t = lambda k: (s.findtext(k) or "").strip()
        sec = {"SSL": "ssl", "STARTTLS": "starttls"}.get(t("socketType").upper())
        host = t("hostname").lower().replace("%emaildomain%", dom)
        user = t("username") or "%EMAILADDRESS%"
        for k, v in (("%EMAILADDRESS%", address), ("%EMAILLOCALPART%", local), ("%EMAILDOMAIN%", dom)):
            user = user.replace(k, v)
        if sec and DOM_RE.match(host) and t("port").isdigit() and 1 <= int(t("port")) <= 65535 and re.fullmatch(r"[A-Za-z0-9._%+@-]{1,128}", user):
            out.append({"host": host, "port": int(t("port")), "security": sec, "user": "" if user == address else user})
    return sorted(out, key=lambda e: e["security"] != "ssl")


def lookup_mx(domain):
    """MX-Namen ueber den eingestellten DNS-Server (Python hat dafuer nichts Eingebautes)."""
    servers = []
    try:
        for l in open(RESOLV):
            p = l.split()
            if len(p) > 1 and p[0] == "nameserver":
                servers.append(p[1])
    except OSError:
        pass

    def name(b, i, depth=0):
        parts, end = [], None
        while depth < 20:
            n = b[i]
            if n & 0xC0 == 0xC0:
                end = end or i + 2
                i = struct.unpack("!H", b[i:i + 2])[0] & 0x3FFF
                depth += 1
                continue
            i += 1
            if n == 0:
                return ".".join(parts), end or i
            parts.append(b[i:i + n].decode("ascii"))
            i += n
        raise ValueError
    for srv in servers[:3]:
        try:
            host, _, port = srv.partition("#")
            qid = secrets.token_bytes(2)
            q = qid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + b"".join(bytes([len(x)]) + x.encode("ascii") for x in domain.split(".")) + b"\x00\x00\x0f\x00\x01"
            with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(3)
                s.connect((host, int(port or 53)))
                s.send(q)
                b = s.recv(4096)
            if b[:2] != qid:
                continue
            i = 12
            for _ in range(struct.unpack("!H", b[4:6])[0]):
                i = name(b, i)[1] + 4
            out = []
            for _ in range(struct.unpack("!H", b[6:8])[0]):
                i = name(b, i)[1]
                typ, _, _, ln = struct.unpack("!HHIH", b[i:i + 10])
                i += 10
                if typ == 15:
                    out.append((struct.unpack("!H", b[i:i + 2])[0], name(b, i + 2)[0].lower()))
                i += ln
            return [m for _, m in sorted(out) if DOM_RE.match(m)]
        except (OSError, ValueError, IndexError, struct.error, UnicodeError):
            continue
    return []


def alive(e):
    """Antwortet dort wirklich ein IMAP-Server mit gueltigem Zertifikat?"""
    ip = public_ip(e["host"])
    if not ip:
        return False
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((ip, e["port"]), 5) as raw:
            if e["security"] == "ssl":
                with ctx.wrap_socket(raw, server_hostname=e["host"]) as s:
                    return s.recv(200).startswith(b"* ")
            return raw.recv(200).startswith(b"* ")
    except OSError:
        return False


def base_domain(host):
    p = host.split(".")
    # genuegt fuer die ueblichen Endungen; bei co.uk usw. drei Teile
    return ".".join(p[-3:] if len(p) > 2 and len(p[-1]) == 2 and p[-2] in ("co", "com", "net", "org", "ac", "gv", "or") else p[-2:])


def find(address):
    dom = address.split("@")[1].lower()
    if MS_RE.search(dom):
        return {"ok": False, "error": MS_TEXT}
    with ThreadPoolExecutor(max_workers=6) as ex:
        def configs(d, own):
            urls = (["https://autoconfig.%s/mail/config-v1.1.xml" % d, "https://%s/.well-known/autoconfig/mail/config-v1.1.xml" % d] if own else []) + [ISPDB + d]
            return [e for data in ex.map(fetch, urls) for e in parse(data, address)]
        mxf = ex.submit(lookup_mx, dom)
        cand = configs(dom, True)
        mx = mxf.result()
        provider = base_domain(mx[0]) if mx else ""
        if mx and MS_RE.search(mx[0]):
            return {"ok": False, "error": MS_TEXT}
        guess = lambda h: {"host": h, "port": 993, "security": "ssl", "user": ""}
        if not cand and provider and provider != dom:
            cand = configs(provider, True) + [guess("imap." + provider)]
        cand += [guess("imap." + dom), guess("mail." + dom)]
        uniq = list({(e["host"], e["port"]): e for e in reversed(cand)}.values())[::-1][:8]
        for e, ok in zip(uniq, ex.map(alive, uniq)):
            if ok:
                e["hint"] = next((t for p, t in HINTS if any(re.search(p, x) for x in (dom, provider, e["host"]) if x)), "")
                return dict(e, ok=True)
    return {"ok": False, "error": "Zu dieser Adresse ließ sich kein Server finden. Bitte unter „Erweitert“ eintragen (steht in der Hilfe des Mailanbieters)."}


def main():
    print("Content-Type: application/json\n")
    if os.environ.get("REQUEST_METHOD") != "POST":
        print(json.dumps({"ok": False, "error": "Nur per POST erlaubt."}))
        return
    P = urllib.parse.parse_qs(sys.stdin.read(min(4096, int(os.environ.get("CONTENT_LENGTH", 0) or 0))))
    a = P.get("address", [""])[0].strip()
    if not ADDR_RE.match(a) or not DOM_RE.match(a.split("@")[1].lower()):
        print(json.dumps({"ok": False, "error": "Bitte eine gültige E-Mail-Adresse eintragen."}, ensure_ascii=False))
        return
    print(json.dumps(find(a), ensure_ascii=False))


if __name__ == "__main__":
    main()
