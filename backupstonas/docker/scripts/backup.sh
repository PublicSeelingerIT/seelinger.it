#!/bin/sh
# Ersteller Torsten Seelinger
# Datum 2026-12-27
# Version 2.6
# Beschreibung: Cloud-Sicherung per rclone copy (OneDrive, OneDrive for Business, Google Drive - jedes Konto ein rclone-Remote).
#   Aufruf: backup.sh [manual] [Kontonummer]
#   ohne Parameter: Zeitplan-Lauf (nur an den eingestellten Wochentagen, alle Konten)
#   manual:         Handstart aus dem Dashboard, ohne Wochentagspruefung
#   Kontonummer:    nur dieses Konto sichern (Status der anderen Konten bleibt erhalten)
#   Nach jedem fehlerfreien Lauf entsteht ein Datumsstand (Hardlink-Kopie) unter <Versionen>/<Remote>/<Datum>,
#   Aufbewahrung 14 Tage + 12 Monatsstaende; Grundlage fuer die Wiederherstellung im Dashboard.
#   Ordnerliste je Konto: mit | getrennt (neu) oder mit Leerzeichen (alt, nur ohne Leerzeichen in Namen).
#   Ordnerliste "*": alles, auch kuenftige Ordner und lose Dateien im Hauptordner (bei jedem Lauf neu gelesen).
#   Bei fester Auswahl meldet der Bericht Ordner, die nach der letzten Auswahl neu dazugekommen sind.
#   Konten mit ACCOUNT_N_ROLE="store" sind nur Backup-Speicher der NAS (Ziel): von dort wird nie etwas geholt.
#   "both" = Quelle und Speicher: der Ordner mit den NAS-Kopien (OFFSITE_PATH) bleibt dabei ausgenommen, sonst liefe die Sicherung im Kreis.
#   Ab 2.4: danach IMAP-Sicherung (imap_backup.py auto), wenn IMAP_COUNT > 0 und alle Konten laufen.

CONF="/data/config/backup.conf"
LOG="/data/logs/backup.log"
STATUS="/data/logs/status.json"
RCLONE="/usr/local/bin/rclone"
RCLONE_CONF="/data/config/rclone.conf"
SEEN_DIR="/data/config/ordner_bekannt"
LOCK="${BACKUP_LOCK:-/tmp/backup.lock}"
OD_VERSIONS_DIR="${OD_VERSIONS_DIR:-/share/Backup/BackupsToNAS-Versionen}"
OD_RETENTION_DAYS="${OD_RETENTION_DAYS:-14}"
OD_RETENTION_MONTHS="${OD_RETENTION_MONTHS:-12}"

# Parameter
MANUAL=0
ONLY=""
for ARG in "$@"; do
    case "${ARG}" in
        manual) MANUAL=1 ;;
        ""|*[!0-9]*) echo "Ungueltiger Parameter: ${ARG}" >&2; exit 2 ;;
        *) ONLY="${ARG}" ;;
    esac
done

# Defaults
ACCOUNT_COUNT="1"
ACCOUNT_1_NAME="OneDrive"
ACCOUNT_1_REMOTE="onedrive"
ACCOUNT_1_TARGET="/share/Backup/OneDrive"
ACCOUNT_1_FOLDERS="Dokumente"
ACCOUNT_1_EMAIL=""
ACCOUNT_1_CRYPT="0"
ADMIN_EMAIL=""
BACKUP_DAYS="1 2 3 4 5 6 7"
LOG_MAX_MB="50"
SMTP_HOST=""
SMTP_PORT="587"
SMTP_USER=""
SMTP_PASS=""
EMAIL_ON_ERROR="0"

[ -f "${CONF}" ] && . "${CONF}"

# Ordnerliste als Zeilen in eine Datei schreiben (Namen mit Leerzeichen sind nur mit | als Trenner moeglich)
write_folder_list() {
    # $1 Ordnerliste  $2 Zieldatei
    case "$1" in
        *'|'*) printf '%s\n' "$1" | tr '|' '\n' > "$2" ;;
        *)     printf '%s\n' "$1" | tr ' ' '\n' > "$2" ;;
    esac
}

# Ordner der obersten Ebene, je Zeile einer
list_top() {
    "${RCLONE}" lsf "${ACC_REMOTE}:" --dirs-only --config "${RCLONE_CONF}" --log-file "${LOG}" --log-level ERROR \
        --contimeout 30s --timeout 2m < /dev/null > "$1.raw" || { rm -f "$1.raw"; return 1; }
    sed 's|/$||' "$1.raw" > "$1"
    rm -f "$1.raw"
}

lower() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }

# Ordner der NAS-Kopien aus einer Ordnerliste nehmen (nur wenn er direkt auf der obersten Ebene liegt)
drop_store() {
    [ -n "${STORE_TOP}" ] && [ -z "${STORE_REST}" ] && grep -qixF -- "${STORE_TOP}" "$1" || return 0
    grep -vixF -- "${STORE_TOP}" "$1" > "$1.x"
    mv "$1.x" "$1"
    echo "Ausgenommen: ${STORE_TOP} (Kopien der NAS)" >> "${LOG}"
}

copy_remote() {
    # $1 Quelle  $2 Ziel  weitere Optionen
    CSRC="$1"; CDST="$2"; shift 2
    LOG_FROM=$(( $(wc -l < "${LOG}") + 1 ))
    "${RCLONE}" copy "${CSRC}" "${CDST}" "$@" \
        --config "${RCLONE_CONF}" \
        --log-file "${LOG}" \
        --log-level INFO \
        --transfers 4 --checkers 8 < /dev/null 2>&1
}

# Der "Persoenliche Tresor" von OneDrive steht in der Ordnerliste, laesst sich aber nie lesen. Nur wenn der letzte Aufruf
# ausschliesslich diesen einen Fehler hatte, gilt er nicht als fehlgeschlagen.
only_vault_error() {
    SEG=$(tail -n "+${LOG_FROM}" "${LOG}" | grep -E ' (ERROR|CRITICAL) *:|Failed to ')
    [ -n "${SEG}" ] && ! printf '%s\n' "${SEG}" | grep -qv 'ObjectHandle is Invalid'
}

# Feste Auswahl: Ordner melden, die weder gewaehlt noch bei der letzten Auswahl schon da waren
new_folders() {
    SEEN="${SEEN_DIR}/$(printf '%s' "${ACC_REMOTE}" | tr -c 'A-Za-z0-9._-' '_').txt"
    if [ ! -f "${SEEN}" ]; then
        mkdir -p "${SEEN_DIR}" && cp "${TOP}" "${SEEN}"
        return 0
    fi
    NEWF=$(grep -vxF -f "${SEEN}" "${TOP}" | grep -vxF -f "${FL}" | head -n 10 | paste -sd '|' - | sed 's/|/, /g')
    [ -n "${NEWF}" ] || return 0
    ACC_NOTE="Neue Ordner, die nicht gesichert werden: ${NEWF}."
    echo "HINWEIS: ${ACC_NOTE}" >> "${LOG}"
}

# Datumsstand per Hardlink-Kopie (rclone ersetzt Dateien ueber Temp-Datei + Umbenennen, der alte Stand bleibt im Datumsstand erhalten)
snapshot_account() {
    SLUG=$(printf '%s' "${ACC_REMOTE}" | tr -c 'A-Za-z0-9._-' '_')
    SBASE="${OD_VERSIONS_DIR}/${SLUG}"
    SDAY="${SBASE}/$(date +%F)"
    mkdir -p "${SBASE}" || { echo "FEHLER Datumsstand: ${SBASE} nicht anlegbar" >> "${LOG}"; return 1; }
    rm -rf "${SDAY}.tmp"
    mkdir "${SDAY}.tmp" || return 1
    while IFS= read -r SF; do
        [ -n "${SF}" ] || continue
        [ -d "${ACC_TARGET}/${SF}" ] || continue
        if ! cp -al "${ACC_TARGET}/${SF}" "${SDAY}.tmp/${SF}" 2>> "${LOG}"; then
            echo "FEHLER Datumsstand: Hardlink-Kopie von ${SF} nicht moeglich (anderes Dateisystem?) - kein Datumsstand, keine Bereinigung." >> "${LOG}"
            rm -rf "${SDAY}.tmp"
            return 1
        fi
    done < "${FL}"
    if [ "${ACC_ALL}" = 1 ] && ! find "${ACC_TARGET}" -maxdepth 1 -type f -exec cp -al {} "${SDAY}.tmp/" \; 2>> "${LOG}"; then
        echo "FEHLER Datumsstand: Dateien im Hauptordner nicht kopierbar - kein Datumsstand." >> "${LOG}"
        rm -rf "${SDAY}.tmp"
        return 1
    fi
    rm -rf "${SDAY}"
    mv "${SDAY}.tmp" "${SDAY}"
    echo "Datumsstand angelegt: ${SDAY}" >> "${LOG}"
    SMONTH=$(date +%Y-%m)
    if [ ! -d "${SBASE}/monthly/${SMONTH}" ]; then
        mkdir -p "${SBASE}/monthly" && cp -al "${SDAY}" "${SBASE}/monthly/${SMONTH}" 2>> "${LOG}" \
            && echo "Monatsstand angelegt: ${SMONTH}" >> "${LOG}"
    fi
    CUT_DAY=$(date -d "-${OD_RETENTION_DAYS} days" +%F)
    for D in "${SBASE}"/*; do
        [ -d "${D}" ] || continue
        B=$(basename "${D}")
        case "${B}" in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) continue ;; esac
        if [ "$(expr "${B}" \< "${CUT_DAY}")" = "1" ]; then
            rm -rf "${D}"; echo "Retention: ${SLUG}/${B} geloescht." >> "${LOG}"
        fi
    done
    CUT_MONTH=$(date -d "$(date +%Y-%m-01) -${OD_RETENTION_MONTHS} months" +%Y-%m)
    for D in "${SBASE}"/monthly/*; do
        [ -d "${D}" ] || continue
        B=$(basename "${D}")
        case "${B}" in [0-9][0-9][0-9][0-9]-[0-9][0-9]) ;; *) continue ;; esac
        if [ "$(expr "${B}" \< "${CUT_MONTH}")" = "1" ]; then
            rm -rf "${D}"; echo "Retention: ${SLUG}/monthly/${B} geloescht." >> "${LOG}"
        fi
    done
    return 0
}

# Kontonummer pruefen
if [ -n "${ONLY}" ]; then
    if [ "${ONLY}" -lt 1 ] || [ "${ONLY}" -gt "${ACCOUNT_COUNT}" ]; then
        echo "Konto ${ONLY} nicht vorhanden" >&2
        exit 2
    fi
fi

# Wochentag pruefen (1=Mo, 7=So), nur beim Zeitplan-Lauf
if [ "${MANUAL}" -eq 0 ]; then
    TODAY=$(date +%u)
    MATCH=0
    for D in ${BACKUP_DAYS}; do
        [ "${D}" = "${TODAY}" ] && MATCH=1 && break
    done
    if [ ${MATCH} -eq 0 ]; then
        exit 0
    fi
fi

# Sperre: nie zwei Sicherungen gleichzeitig (Zeitplan und Handstart)
if ! mkdir "${LOCK}" 2>/dev/null; then
    OLD=$(cat "${LOCK}/pid" 2>/dev/null)
    if [ -n "${OLD}" ] && kill -0 "${OLD}" 2>/dev/null; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') Sicherung laeuft bereits (PID ${OLD}) - dieser Aufruf wird beendet." >> "${LOG}"
        exit 0
    fi
    rm -rf "${LOCK}"
    mkdir "${LOCK}" || exit 1
fi
echo $$ > "${LOCK}/pid"
trap 'rm -rf "${LOCK}"' EXIT

# Log-Rotation
if [ -f "${LOG}" ]; then
    LOG_SIZE_MB=$(du -m "${LOG}" 2>/dev/null | cut -f1)
    if [ "${LOG_SIZE_MB:-0}" -ge "${LOG_MAX_MB}" ]; then
        LINES=$(wc -l < "${LOG}")
        KEEP=$((LINES / 2))
        tail -n "${KEEP}" "${LOG}" > "${LOG}.tmp" && mv "${LOG}.tmp" "${LOG}"
    fi
fi

GLOBAL_START=$(date +%s)
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')
echo "=== Backup Start: ${TIMESTAMP} ===" >> "${LOG}"

I=1
while [ "${I}" -le "${ACCOUNT_COUNT}" ]; do
    if [ -n "${ONLY}" ] && [ "${I}" != "${ONLY}" ]; then
        I=$((I + 1))
        continue
    fi
    eval "ACC_NAME=\${ACCOUNT_${I}_NAME:-Account${I}}"
    eval "ACC_MAIL=\${ACCOUNT_${I}_ONEDRIVE_EMAIL:-}"; ACC_SHOW="${ACC_MAIL:-${ACC_NAME}}"
    eval "ACC_REMOTE=\${ACCOUNT_${I}_REMOTE:-onedrive}"
    eval "ACC_TARGET=\${ACCOUNT_${I}_TARGET:-/share/Backup/OneDrive}"
    eval "ACC_FOLDERS=\${ACCOUNT_${I}_FOLDERS:-}"
    eval "ACC_EMAIL=\${ACCOUNT_${I}_EMAIL:-}"
    eval "ACC_CRYPT=\${ACCOUNT_${I}_CRYPT:-0}"

    eval "ACC_ROLE=\${ACCOUNT_${I}_ROLE:-}"
    if [ "${ACC_ROLE}" = "store" ]; then
        echo "--- Account ${I}: ${ACC_SHOW} (${ACC_REMOTE}): Backup-Speicher der NAS, keine Quelle - uebersprungen ---" >> "${LOG}"
        I=$((I + 1))
        continue
    fi

    # Ordner der NAS-Kopien in diesem Konto: oberste Ebene und Rest des Pfads
    STORE_TOP=""; STORE_REST=""
    if [ "${ACC_ROLE}" = "both" ] || [ "${OFFSITE_ACCOUNT:-}" = "${I}" ]; then
        SP="${OFFSITE_PATH:-}"; SP="${SP#/}"; SP="${SP%/}"; SP="${SP:-BackupsToNAS-Offsite}"
        STORE_TOP="${SP%%/*}"
        [ "${STORE_TOP}" = "${SP}" ] || STORE_REST="${SP#*/}"
    fi

    # Konto ohne gewaehlte Ordner: nichts sichern (nicht stillschweigend einen Standardordner nehmen)
    if [ -z "$(printf '%s' "${ACC_FOLDERS}" | tr -d ' |')" ]; then
        echo "--- Account ${I}: ${ACC_SHOW} (${ACC_REMOTE}): keine Ordner gewaehlt - uebersprungen ---" >> "${LOG}"
        I=$((I + 1))
        continue
    fi

    ACC_START=$(date +%s)
    ACC_SUCCESS=1
    ACC_FOLDER_COUNT=0
    echo "--- Account ${I}: ${ACC_SHOW} (${ACC_REMOTE}) ---" >> "${LOG}"

    # Ordner der obersten Ebene beim Anbieter: Grundlage fuer "Alles" und fuer die Meldung neuer Ordner
    FL=$(mktemp)
    TOP=$(mktemp)
    ACC_NOTE=""
    TOP_OK=1
    list_top "${TOP}" || TOP_OK=0
    drop_store "${TOP}"
    ACC_ALL=0
    case "${ACC_FOLDERS}" in
        '*'|'*|')
            ACC_ALL=1
            cp "${TOP}" "${FL}"
            if [ ${TOP_OK} -eq 0 ]; then
                ACC_SUCCESS=0
                ACC_NOTE="Das Konto war nicht lesbar. Bitte die Verbindung prüfen oder neu verbinden."
                echo "FEHLER: Ordnerliste von ${ACC_REMOTE} nicht lesbar" >> "${LOG}"
            else
                # lose Dateien im Hauptordner
                if [ "${ACC_CRYPT}" = "1" ]; then DEST="${ACC_REMOTE}_crypt:"; else DEST="${ACC_TARGET}"; mkdir -p "${DEST}"; fi
                echo "Sync: ${ACC_REMOTE}:(Hauptordner) -> ${DEST}" >> "${LOG}"
                copy_remote "${ACC_REMOTE}:" "${DEST}" --max-depth 1
                RC=$?
                if [ ${RC} -ne 0 ]; then
                    ACC_SUCCESS=0
                    echo "FEHLER bei Dateien im Hauptordner (Exit ${RC})" >> "${LOG}"
                fi
            fi ;;
        *)  write_folder_list "${ACC_FOLDERS}" "${FL}"
            drop_store "${FL}"
            [ ${TOP_OK} -eq 1 ] && new_folders ;;
    esac

    while IFS= read -r FOLDER; do
        [ -n "${FOLDER}" ] || continue
        if [ "${ACC_CRYPT}" = "1" ]; then
            DEST="${ACC_REMOTE}_crypt:${FOLDER}"
        else
            DEST="${ACC_TARGET}/${FOLDER}"
            mkdir -p "${DEST}"
        fi
        echo "Sync: ${ACC_REMOTE}:${FOLDER} -> ${DEST}" >> "${LOG}"
        if [ -n "${STORE_REST}" ] && [ "$(lower "${FOLDER}")" = "$(lower "${STORE_TOP}")" ]; then
            copy_remote "${ACC_REMOTE}:${FOLDER}" "${DEST}" --ignore-case --exclude "/${STORE_REST}/**"
        else
            copy_remote "${ACC_REMOTE}:${FOLDER}" "${DEST}"
        fi
        RC=$?
        if [ ${RC} -ne 0 ]; then
            if [ ${ACC_ALL} -eq 1 ] && only_vault_error; then
                echo "HINWEIS: ${FOLDER} ist bei Microsoft gesperrt (Persoenlicher Tresor) und wird nicht gesichert." >> "${LOG}"
                ACC_NOTE="${ACC_NOTE}${ACC_NOTE:+ }Nicht gesichert, weil bei Microsoft gesperrt: ${FOLDER}."
                [ "${ACC_CRYPT}" = "1" ] || rmdir "${DEST}" 2>/dev/null
                continue
            fi
            ACC_SUCCESS=0
            echo "FEHLER bei Ordner: ${FOLDER} (Exit ${RC})" >> "${LOG}"
        fi
        ACC_FOLDER_COUNT=$((ACC_FOLDER_COUNT + 1))
    done < "${FL}"
    rm -f "${TOP}"

    # Datumsstand nur nach fehlerfreiem Lauf und nur bei lokalem Ziel (nicht bei crypt)
    if [ ${ACC_SUCCESS} -eq 1 ] && [ "${ACC_CRYPT}" != "1" ]; then
        snapshot_account
    fi
    rm -f "${FL}"

    ACC_END=$(date +%s)
    ACC_DURATION=$((ACC_END - ACC_START))
    ACC_ENDTIME=$(date '+%Y-%m-%d %H:%M:%S')
    [ ${ACC_SUCCESS} -eq 1 ] && ACC_STATUS="ok" || ACC_STATUS="error"
    echo "--- Account ${I} Ende: ${ACC_ENDTIME} (${ACC_DURATION}s) Status: ${ACC_STATUS} ---" >> "${LOG}"

    # Konto-Ergebnis in status.json einfuegen (andere Konten bleiben erhalten); Namen kommen als Argumente, nicht als JSON-Text
    python3 /app/scripts/status-merge.py "${STATUS}" "${ACCOUNT_COUNT}" "${I}" "${ACC_NAME}" "${ACC_REMOTE}" \
        "${ACC_STATUS}" "${ACC_ENDTIME}" "${ACC_DURATION}" "${ACC_FOLDER_COUNT}" "${ACC_EMAIL}" "${ACC_NOTE}" >> "${LOG}" 2>&1

    # Account-Mail versenden
    python3 /app/scripts/send-mail.py --account "${I}" >> "${LOG}" 2>&1

    I=$((I + 1))
done

# IMAP-Postfaecher (nur beim Lauf ueber alle Konten; Passwoerter kommen aus dem Vault, gesperrter Vault = Status "gesperrt")
case "${IMAP_COUNT:-0}" in
    ""|*[!0-9]*) ;;
    0) ;;
    *) if [ -z "${ONLY}" ]; then
           python3 /app/scripts/imap_backup.py auto >> "${LOG}" 2>&1
       fi ;;
esac

GLOBAL_END=$(date +%s)
GLOBAL_DURATION=$((GLOBAL_END - GLOBAL_START))
GLOBAL_ENDTIME=$(date '+%Y-%m-%d %H:%M:%S')
echo "=== Backup Ende: ${GLOBAL_ENDTIME} (${GLOBAL_DURATION}s) ===" >> "${LOG}"

# Admin-Gesamtreport
python3 /app/scripts/send-mail.py --admin >> "${LOG}" 2>&1
