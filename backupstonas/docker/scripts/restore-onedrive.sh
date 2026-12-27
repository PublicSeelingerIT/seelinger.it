#!/bin/sh
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.1
# Beschreibung: Stellt Ordner/Dateien aus einem Datumsstand der OneDrive-Sicherung wieder her. Aufruf: restore-onedrive.sh <Konto-Nr> <d:YYYY-MM-DD|m:YYYY-MM> <skip|overwrite|sub> <Auswahl-Datei>
#   skip:      nur fehlende Dateien zurueck nach OneDrive (--ignore-existing), nichts wird ueberschrieben.
#   overwrite: abweichende Dateien in OneDrive werden durch den Sicherungsstand ersetzt.
#   sub:       alles nach OneDrive:Wiederhergestellt/<Datum>/<Pfad>, Originale bleiben unberuehrt.
# Konfiguration wie backup.sh. Ergebnis: /data/logs/onedrive_restore.json und onedrive_restore_items.tsv, Protokoll onedrive-restore.log.

CONF="${OD_CONF:-/data/config/backup.conf}"
LOGDIR="${OD_LOGDIR:-/data/logs}"
RCLONE="${RCLONE_BIN:-/usr/local/bin/rclone}"
RCLONE_CONF="${RCLONE_CONF:-/data/config/rclone.conf}"
VERS="${OD_VERSIONS_DIR:-/share/Backup/BackupsToNAS-Versionen}"
LOCK="${OD_RESTORE_LOCK:-/tmp/onedrive-restore.lock}"
LOG="${LOGDIR}/onedrive-restore.log"
STATE="${LOGDIR}/onedrive_restore.json"
ITEMS="${LOGDIR}/onedrive_restore_items.tsv"

IDX="$1"; DATEKEY="$2"; MODE="$3"; SELF="$4"
umask 022
mkdir -p "${LOGDIR}"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "${LOG}"; }
if [ -f "${LOG}" ] && [ "$(wc -c < "${LOG}")" -gt 1048576 ]; then
    tail -n 2000 "${LOG}" > "${LOG}.tmp" && mv "${LOG}.tmp" "${LOG}"
fi

HAVE_LOCK=0
cleanup() {
    case "${SELF}" in "${LOGDIR}"/onedrive_restore_sel.*) rm -f "${SELF}" ;; esac
    [ "${HAVE_LOCK}" = 1 ] && rm -rf "${LOCK}"
}
trap cleanup EXIT

finish() {
    # $1 state (ok|error)  $2 feste Meldung (ohne Pfade)
    printf '{"state":"%s","acct":"%s","date":"%s","mode":"%s","finished":"%s","message":"%s"}\n' \
        "$1" "${IDX}" "${DATEKEY}" "${MODE}" "$(date '+%F %T')" "$2" > "${STATE}"
    log "Ergebnis: $1 - $2"
    [ "$1" = ok ] && exit 0 || exit 1
}

# Eingaben pruefen
case "${IDX}" in ""|*[!0-9]*) echo "Ungueltiges Konto"; exit 2 ;; esac
case "${MODE}" in skip|overwrite|sub) ;; *) echo "Ungueltige Betriebsart"; exit 2 ;; esac
case "${SELF}" in "${LOGDIR}"/onedrive_restore_sel.*) [ -f "${SELF}" ] || { echo "Auswahl fehlt"; exit 2; } ;; *) echo "Auswahl fehlt"; exit 2 ;; esac
case "${DATEKEY}" in
    d:[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) D="${DATEKEY#d:}"; SUB="${D}" ;;
    m:[0-9][0-9][0-9][0-9]-[0-9][0-9]) D="${DATEKEY#m:}"; SUB="monthly/${D}" ;;
    *) echo "Ungueltiges Datum"; exit 2 ;;
esac

ACCOUNT_COUNT="1"
[ -f "${CONF}" ] && . "${CONF}"
case "${IDX}" in *[!0-9]*) exit 2 ;; esac
[ "${IDX}" -ge 1 ] && [ "${IDX}" -le "${ACCOUNT_COUNT}" ] || { echo "Konto nicht vorhanden"; exit 2; }
eval "REMOTE=\${ACCOUNT_${IDX}_REMOTE:-}"
eval "CRYPT=\${ACCOUNT_${IDX}_CRYPT:-0}"
case "${REMOTE}" in ""|-*|*[!A-Za-z0-9._@+-]*) echo "Ungueltiges Remote"; exit 2 ;; esac
[ "${CRYPT}" = "1" ] && { echo "crypt-Konto ohne Datumsstaende"; exit 2; }
SLUG=$(printf '%s' "${REMOTE}" | tr -c 'A-Za-z0-9._-' '_')
SNAP="${VERS}/${SLUG}/${SUB}"
[ -d "${SNAP}" ] || { echo "Datumsstand fehlt"; exit 2; }

# Sperre (kein Parallellauf)
if ! mkdir "${LOCK}" 2>/dev/null; then
    OLD=$(cat "${LOCK}/pid" 2>/dev/null)
    if [ -n "${OLD}" ] && kill -0 "${OLD}" 2>/dev/null; then
        echo "Wiederherstellung laeuft bereits"; exit 3
    fi
    rm -rf "${LOCK}"; mkdir "${LOCK}" || exit 1
fi
echo $$ > "${LOCK}/pid"; HAVE_LOCK=1

: > "${ITEMS}"
printf '{"state":"running","acct":"%s","date":"%s","mode":"%s"}\n' "${IDX}" "${DATEKEY}" "${MODE}" > "${STATE}"
log "=== OneDrive-Wiederherstellung Start: Konto ${IDX} (${REMOTE}), Stand ${DATEKEY}, Betriebsart ${MODE} ==="

FLAGS="--ignore-existing"
[ "${MODE}" = overwrite ] && FLAGS=""
ERR=0
while IFS= read -r REL; do
    [ -n "${REL}" ] || continue
    # nur relative Pfade ohne .. und Steuerzeichen, nur innerhalb des Datumsstands
    BAD=0
    case "${REL}" in /*|-*|*/../*|../*|*/..|..|./*|*/./*|*/.|.|*//*|*/) BAD=1 ;; esac
    [ -n "$(printf '%s' "${REL}" | tr -d '[:print:]')" ] && BAD=1
    SRC="${SNAP}/${REL}"
    if [ "${BAD}" = 1 ] || [ ! -e "${SRC}" ] || [ -L "${SRC}" ]; then
        log "Uebersprungen (ungueltig oder nicht im Datumsstand): ${REL}"
        printf 'error\t%s\n' "${REL}" >> "${ITEMS}"; ERR=1; continue
    fi
    if [ "${MODE}" = sub ]; then DEST="Wiederhergestellt/${D}/${REL}"; else DEST="${REL}"; fi
    if [ -d "${SRC}" ]; then CMD=copy; else CMD=copyto; fi
    log "${CMD}: ${REL} -> ${REMOTE}:${DEST}"
    # shellcheck disable=SC2086
    if "${RCLONE}" "${CMD}" "${SRC}" "${REMOTE}:${DEST}" --config "${RCLONE_CONF}" \
        --log-file "${LOG}" --log-level INFO --transfers 4 --checkers 8 ${FLAGS} > /dev/null 2>&1; then
        printf 'ok\t%s\n' "${REL}" >> "${ITEMS}"
    else
        log "FEHLER: ${REL}"
        printf 'error\t%s\n' "${REL}" >> "${ITEMS}"; ERR=1
    fi
done < "${SELF}"

[ "${ERR}" = 0 ] && finish ok "Wiederherstellung abgeschlossen" || finish error "Mindestens ein Eintrag ist fehlgeschlagen (Details im Protokoll)"
