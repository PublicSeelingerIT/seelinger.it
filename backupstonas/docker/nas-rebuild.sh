#!/bin/sh
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.5
# Beschreibung: Baut das BackupsToNAS-Image auf der QNAP neu und tauscht den Container sicher aus. Der alte Container bleibt als Archiv erhalten.
#   Wer:   Administrator der QNAP (darf docker ausfuehren). Wo: SSH-Sitzung auf dem QNAP-NAS (sh, nicht PowerShell). Womit: sh + docker.
#   Eingabe:
#     $1  Pflicht  "Version" des neuen Images, z. B. 1.19.0   - oder -  --zurueck  (Rueckweg zum Archiv-Container)
#         - oder -  --freigaben  neue Freigaben und Gruppen uebernehmen: gleiche Version, ohne Neubau, etwa zwei Minuten
#   Ablauf in Kurzfassung:
#     Pruefung:      Version, docker, Daten-Ordner, keine laufende Sicherung.
#     Durchfuehrung: CRLF entfernen -> docker build --no-cache (alter Container laeuft dabei weiter) -> Image-Selbsttest ->
#                    alten Container stoppen und in "backupstonas-archiv-<alte Version>" umbenennen (Neustart-Regel aus) -> neuen Container
#                    mit denselben Optionen starten (HTTPS 18443, HTTP 18080 nur Umleitung, /data, /share/Backup, unless-stopped).
#                    Jede Freigabe der NAS wird einzeln und NUR LESEND als /nas/<Name> eingebunden (Auswahl "Ordner der NAS").
#     Ergebnis:      Gesundheitspruefung (Oberflaeche antwortet, Vault-Modul laeuft). Schlaegt sie fehl: automatischer Rueckweg
#                    zum Archiv-Container. Es wird nie ein Daten-Ordner geloescht; das Archiv wird nicht automatisch entfernt.
#   Optionen (nur fuer Tests): DOCKER, NAS_DATA, NAS_BACKUP, NAS_PORT, NAS_NAME, NAS_SHARES als Umgebungsvariablen. NAS_READER: Name des Dienstbenutzers. NAS_CERT_NAMES: Namen/IPs im Zertifikat (Standard: Adresse der NAS, wird ermittelt).

# Docker liegt bei der Container Station nicht im Suchpfad, deshalb auf allen Datentraegern nachsehen
D="${DOCKER:-$(ls -d /share/CACHEDEV*_DATA/.qpkg/container-station/usr/bin/.libs/docker 2>/dev/null | head -n 1)}"
D="${D:-docker}"
# Daten neben den Freigaben ablegen, nie in einer: sonst waeren sie ueber das Netz und fuer die Kopie sichtbar
VOL="${D%%/.qpkg/*}"; [ "${VOL}" = "${D}" ] && VOL=/share/CACHEDEV1_DATA
DATA="${NAS_DATA:-${VOL}/backupstonas-data}"
BACKUP="${NAS_BACKUP:-/share/Backup}"
SHARES="${NAS_SHARES:-/share}"
LESER="${NAS_READER:-backup-leser}"
PORT="${NAS_PORT:-18080}"
NAME="${NAS_NAME:-backupstonas}"
PORT_TLS="${NAS_PORT_TLS:-18443}"
CERT_NAMES="${NAS_CERT_NAMES:-$(ip route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')}"
CERT_NAMES="${CERT_NAMES:-localhost}"
MERKER="${DATA}/config/letztes_archiv"
# zuletzt gesicherter Container (bis 1.19 hiess er immer "<Name>-archiv")
ARCHIV=$(cat "${MERKER}" 2>/dev/null)
case "${ARCHIV}" in "${NAME}-archiv"*) ;; *) ARCHIV="${NAME}-archiv" ;; esac
CTX=$(cd "$(dirname "$0")" && pwd)

say() { printf '%s %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "ABBRUCH: $*"; exit 1; }
exists() { "$D" inspect --type container "$1" > /dev/null 2>&1; }

# Gesundheitspruefung des laufenden Containers: Oberflaeche antwortet per HTTPS und das Vault-Modul laeuft
healthy() {
    N=0
    while [ "${N}" -lt 30 ]; do
        if "$D" exec "${NAME}" python3 -c "
import ssl, sys, urllib.request
try:
    c = ssl._create_unverified_context()
    ok = urllib.request.urlopen('https://127.0.0.1:18443/healthz', timeout=5, context=c).status == 200
except Exception:
    ok = False
sys.exit(0 if ok else 1)
" > /dev/null 2>&1; then
            "$D" exec "${NAME}" python3 /app/scripts/imap_vault.py status > /dev/null 2>&1 && return 0
        fi
        N=$((N + 1))
        sleep 2
    done
    return 1
}

rollback() {
    say "Rueckweg: Archiv-Container wird wieder aktiv ..."
    BAD="${NAME}-verworfen"
    exists "${BAD}" && "$D" rm -f "${BAD}" > /dev/null 2>&1
    if exists "${NAME}"; then
        "$D" stop -t 30 "${NAME}" > /dev/null 2>&1
        "$D" rename "${NAME}" "${BAD}" || die "Umbenennen von ${NAME} fehlgeschlagen - bitte melden."
        "$D" update --restart=no "${BAD}" > /dev/null 2>&1
    fi
    "$D" rename "${ARCHIV}" "${NAME}" || die "Archiv liess sich nicht zurueckbenennen - bitte melden."
    "$D" update --restart=unless-stopped "${NAME}" > /dev/null 2>&1
    "$D" start "${NAME}" > /dev/null || die "Archiv-Container startet nicht - bitte melden."
    say "OK: Alter Stand laeuft wieder als ${NAME}. Der verworfene Container heisst ${BAD} (Protokoll: ${D} logs ${BAD})."
}

[ -x "$D" ] || command -v "$D" > /dev/null 2>&1 || die "docker nicht gefunden: $D"

if [ "${1:-}" = "--zurueck" ]; then
    exists "${ARCHIV}" || die "Es gibt keinen Archiv-Container ${ARCHIV}."
    rollback
    exit 0
fi

NUR_FREIGABEN=0
if [ "${1:-}" = "--freigaben" ]; then
    NUR_FREIGABEN=1
    TAG=$("$D" inspect -f '{{.Config.Image}}' "${NAME}" 2>/dev/null | sed -n 's/^backupstonas://p')
    [ -n "${TAG}" ] || die "Es laeuft kein Container ${NAME}."
    "$D" image inspect "backupstonas:${TAG}" > /dev/null 2>&1 || die "Das Image backupstonas:${TAG} fehlt. Bitte normal einspielen."
else
    TAG="${1:-}"
fi
case "${TAG}" in
    ""|*[!0-9.]*|.*|*.|*..*) die "Version fehlt oder ist ungueltig (Beispiel: sh nas-rebuild.sh 1.19.0)." ;;
esac
[ -f "${CTX}/Dockerfile" ] || die "Dockerfile fehlt in ${CTX}."
[ -d "${DATA}" ] || die "Daten-Ordner ${DATA} fehlt. Bitte einmal anlegen (mkdir -p) oder mit NAS_DATA=... einen anderen angeben."
[ -d "${BACKUP}" ] || die "Backup-Ordner ${BACKUP} fehlt."

# laufende Sicherung nicht abbrechen
if exists "${NAME}" && [ "$("$D" inspect -f '{{.State.Running}}' "${NAME}" 2>/dev/null)" = "true" ]; then
    BUSY=$("$D" exec "${NAME}" python3 -c "
import fcntl, os
busy = []
for n in ('backup', 'git-backup', 'offsite', 'onedrive-restore'):
    try:
        if os.kill(int(open('/tmp/%s.lock/pid' % n).read().strip()), 0) is None:
            busy.append(n)
    except Exception:
        pass
try:
    f = open('/tmp/imap-backup.lock', 'a')
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    busy.append('imap')
try:
    f3 = open('/tmp/nas-restore.lock', 'a')
    fcntl.flock(f3, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    busy.append('wiederherstellung')
try:
    f2 = open('/tmp/archive.lock', 'a')
    fcntl.flock(f2, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    busy.append('archiv')
print(' '.join(busy))
" 2>/dev/null)
    [ -z "${BUSY}" ] || die "Gerade laeuft: ${BUSY}. Bitte nach dem Ende erneut starten (nichts wurde veraendert)."
fi

if [ "${NUR_FREIGABEN}" = 0 ]; then
say "1/5 Zeilenenden (CRLF) entfernen ..."
find "${CTX}" -type f \( -name '*.sh' -o -name '*.py' -o -name 'Dockerfile' -o -name '*.html' -o -name '*.ps1' -o -name '*.yml' -o -name '*.template' \) -exec sed -i 's/\r$//' {} \;

say "2/5 Image backupstonas:${TAG} bauen (alter Container laeuft weiter, dauert einige Minuten) ..."
"$D" build --no-cache -t "backupstonas:${TAG}" "${CTX}" || die "Build fehlgeschlagen. Der alte Container laeuft unveraendert weiter."

say "3/5 Selbsttest des neuen Images ..."
"$D" run --rm --entrypoint python3 "backupstonas:${TAG}" -c "
import sys
sys.path.insert(0, '/app/scripts')
sys.path.insert(0, '/app/web')
import imap_vault, imap_backup, archive, cloud_accounts, oauth, nas_scan, cloud_copy, nas_restore, storage
import subprocess
subprocess.run(['restic', 'version'], check=True, stdout=subprocess.DEVNULL)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
print('Selbsttest ok')
" || die "Selbsttest fehlgeschlagen. Der alte Container laeuft unveraendert weiter."
else
    say "Gleiche Version ${TAG}, nur Freigaben und Gruppen neu einlesen ..."
fi

# Freigaben sind auf der QNAP Verknuepfungen in /share auf CACHEDEV<n>_DATA/<Name>. Alles andere (USB-Platten, Systemordner, "home") bleibt draussen.
# Gelesen wird nur unter der Kennung des Dienstbenutzers (Standard: backup-leser), nie als Administrator oder root. Fehlt er oder hat er
# Administratorrechte (Gruppe 0), bleibt die Funktion aus; alles andere laeuft normal weiter.
set --
ANZ=0
L_UID=$(id -u "${LESER}" 2>/dev/null); L_GIDS=$(id -G "${LESER}" 2>/dev/null | tr ' ' ',')
case ",${L_GIDS}," in *,0,*) say "WARNUNG: ${LESER} gehoert zu den Administratoren. Ordner der NAS bleiben aus."; L_UID="" ;; esac
case "${L_UID}" in ""|0|*[!0-9]*) L_UID="" ;; esac
if [ -n "${L_UID}" ]; then
LESEN=1
set -- --cap-add SETUID --cap-add SETGID --tmpfs /leser:exec,mode=755 -e "NAS_USER=${LESER}" -e "NAS_UID=${L_UID}" -e "NAS_GIDS=${L_GIDS}"
for L in "${SHARES}"/*; do
    [ -L "${L}" ] && [ -d "${L}/" ] || continue
    N=$(basename "${L}")
    case "${N}" in home|CACHEDEV*|.*|@*|*:*) continue ;; esac
    ZIEL=$(cd "${L}/" 2>/dev/null && pwd -P) || continue
    case "${ZIEL}" in */CACHEDEV*_DATA/*) ;; *) continue ;; esac
    case "${ZIEL}" in *:*) continue ;; esac
    set -- "$@" -v "${ZIEL}:/nas/${N}:ro"
    ANZ=$((ANZ + 1))
done
# Namensliste von /share OHNE die Laufwerke darunter: So faellt eine spaeter angelegte Freigabe auf. Aeltere Docker-Versionen kennen die Option anders oder gar nicht
for OPT in bind-recursive=disabled bind-nonrecursive=true; do
    M="type=bind,source=${SHARES},target=/nas-liste,readonly,${OPT}"
    if "$D" run --rm --mount "${M}" --entrypoint sh "backupstonas:${TAG}" -c 'for X in /nas-liste/CACHEDEV*_DATA; do [ -d "$X" ] && [ -n "$(ls -A "$X" 2>/dev/null)" ] && exit 1; done; exit 0' > /dev/null 2>&1; then
        set -- "$@" --mount "${M}"
        break
    fi
done
say "Dienstbenutzer ${LESER} (Kennung ${L_UID}, Gruppen ${L_GIDS}), Freigaben nur lesend eingebunden: ${ANZ}"
else
    LESEN=0
    say "Hinweis: Dienstbenutzer ${LESER} fehlt, die Auswahl \"Ordner der NAS\" bleibt aus."
fi

if [ "${LESEN}" = 1 ]; then
    # derselbe Start wie spaeter, nur mit Pruefung statt Oberflaeche: kann der Dienstbenutzer im neuen Image wirklich lesen?
    if ! "$D" run --rm --name "${NAME}-pruefung" "$@" --entrypoint sh "backupstonas:${TAG}" -c "python3 /app/scripts/nas_scan.py prepare; python3 /app/scripts/nas_scan.py selftest"; then
        "$D" run --rm --name "${NAME}-pruefung" "$@" --entrypoint sh "backupstonas:${TAG}" -c "python3 /app/scripts/nas_scan.py prepare; python3 /app/scripts/nas_scan.py rights; grep CapEff /proc/1/status" 2>&1
        die "Der Dienstbenutzer ${LESER} kann im neuen Container nicht lesen. Der alte Container laeuft unveraendert weiter. Bitte die Zeilen darueber schicken."
    fi
fi

say "4/5 Alten Container als Archiv sichern und neuen starten ..."
HAT_ARCHIV=0
if exists "${NAME}"; then
    ALT=$("$D" inspect -f '{{.Config.Image}}' "${NAME}" 2>/dev/null | sed 's/.*://' | tr -cd '0-9.')
    ARCHIV="${NAME}-archiv-${ALT:-alt}"
    exists "${ARCHIV}" && ARCHIV="${ARCHIV}-$(date +%Y%m%d%H%M%S)"
    "$D" stop -t 60 "${NAME}" > /dev/null || die "Alter Container laesst sich nicht stoppen."
    "$D" rename "${NAME}" "${ARCHIV}" || { "$D" start "${NAME}" > /dev/null 2>&1; die "Umbenennen fehlgeschlagen, alter Container wieder gestartet."; }
    "$D" update --restart=no "${ARCHIV}" > /dev/null 2>&1
    printf '%s\n' "${ARCHIV}" > "${MERKER}"
    HAT_ARCHIV=1
fi
if ! "$D" run -d --name "${NAME}" --restart unless-stopped -p "${PORT}:18080" -p "${PORT_TLS}:18443" -e "BACKUP_CERT_NAMES=${CERT_NAMES}" \
        -v "${DATA}:/data" -v "${BACKUP}:/share/Backup" "$@" "backupstonas:${TAG}" > /dev/null; then
    say "Neuer Container startet nicht."
    [ "${HAT_ARCHIV}" = 1 ] && rollback
    exit 1
fi

say "5/5 Gesundheitspruefung (bis 60 s) ..."
if ! healthy; then
    say "Gesundheitspruefung fehlgeschlagen. Letzte Zeilen des neuen Containers:"
    "$D" logs --tail 20 "${NAME}" 2>&1
    [ "${HAT_ARCHIV}" = 1 ] && rollback
    exit 1
fi

say "FERTIG: backupstonas:${TAG} laeuft als ${NAME} (https://${CERT_NAMES%%,*}:${PORT_TLS})."
say "Archiv: ${ARCHIV} (gestoppt, startet nicht automatisch). Rueckweg jederzeit: sh ${CTX}/nas-rebuild.sh --zurueck"
say "Hinweis: Bitte jetzt einmal am Dashboard anmelden (Master-Passwort). Das entsperrt den Vault."
