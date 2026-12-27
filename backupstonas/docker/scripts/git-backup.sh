#!/bin/sh
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.9
# Beschreibung: Sichert Git-Repos auf die QNAP. Zwei unabhaengige Wege:
#   1) Mirror: GitHub -> mirrors/<repo>.git (nur Branches+Tags), taeglich git bundle -> bundles/<Datum>/<repo>.bundle
#   2) Snapshot: Arbeitsverzeichnisse per rsync ueber SSH (inkl. Uncommittetem) -> snapshots/<Datum>/<name>/
# Konfiguration in /data/config/backup.conf (GIT_*), Zugangsdaten in /data/config/git.env (GIT_TOKEN, je Repo optional GIT_TOKEN_<NAME>) und id_backup (SSH-Key).

CONF="${GIT_CONF:-/data/config/backup.conf}"
ENVF="${GIT_ENV_FILE:-/data/config/git.env}"
LOGDIR="${GIT_LOGDIR:-/data/logs}"
KEY="${GIT_SSH_KEY:-/data/config/id_backup}"
KNOWN="${GIT_KNOWN_HOSTS:-/data/config/known_hosts}"
LOCK="${GIT_LOCK:-/tmp/git-backup.lock}"
LOG="${LOGDIR}/git-backup.log"
STATUS="${LOGDIR}/git_status.json"
STATE="${LOGDIR}/git_state"

# Defaults
GIT_TARGET="/share/Backup/repo-backups"
GIT_RETENTION_DAYS="14"
GIT_RETENTION_MONTHS="12"
GIT_REPOS=""
GIT_SRC_HOST=""
GIT_SRC_USER=""
GIT_SRC_PATHS=""

[ -f "${CONF}" ] && . "${CONF}"
[ -f "${ENVF}" ] && . "${ENVF}"

case "${GIT_RETENTION_DAYS}" in ""|*[!0-9]*) GIT_RETENTION_DAYS="14" ;; esac
case "${GIT_RETENTION_MONTHS}" in ""|*[!0-9]*) GIT_RETENTION_MONTHS="12" ;; esac

# Git soll Repos auf der NAS-Freigabe unabhaengig vom Dateibesitzer akzeptieren
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'

# Mirror und Bundles enthalten nur GitHub-Inhalte und sind lesbar; nur Snapshots (koennen Secrets enthalten) bleiben privat
umask 022
mkdir -p "${LOGDIR}" "${STATE}"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "${LOG}"; }

# Log-Rotation (grob): ueber 5 MB auf die letzte Haelfte kuerzen
if [ -f "${LOG}" ] && [ "$(wc -c < "${LOG}")" -gt 5242880 ]; then
    tail -n 5000 "${LOG}" > "${LOG}.tmp" && mv "${LOG}.tmp" "${LOG}"
fi

# Lock gegen Parallellauf
if ! mkdir "${LOCK}" 2>/dev/null; then
    OLD=$(cat "${LOCK}/pid" 2>/dev/null)
    if [ -n "${OLD}" ] && kill -0 "${OLD}" 2>/dev/null; then
        log "Git-Backup laeuft bereits (PID ${OLD}) - abgebrochen."
        exit 0
    fi
    rm -rf "${LOCK}"
    mkdir "${LOCK}" || exit 1
fi
echo $$ > "${LOCK}/pid"
ASKPASS=""
trap 'rm -rf "${LOCK}" ${ASKPASS:+"${ASKPASS}"}' EXIT

safe_name() {
    case "$1" in
        ""|.*|*[!A-Za-z0-9._-]*) return 1 ;;
    esac
    return 0
}

mark_ok() { date '+%F %T' > "${STATE}/$1.$2"; }
last_ok() { cat "${STATE}/$1.$2" 2>/dev/null || true; }

json_item() {
    # $1 name  $2 type  $3 status  $4 bytes
    printf '{"name":"%s","type":"%s","status":"%s","last_success":"%s","bytes":%d}' \
        "$1" "$2" "$3" "$(last_ok "$1" "$2")" "${4:-0}"
}

add_item() {
    if [ -z "${ITEMS}" ]; then ITEMS="$1"; else ITEMS="${ITEMS},$1"; fi
}

START=$(date +%s)
START_TS=$(date '+%F %T')
DAY=$(date +%F)
MONTH=$(date +%Y-%m)
ERR=0
ITEMS=""
log "=== Git-Backup Start ==="

if ! mkdir -p "${GIT_TARGET}" 2>/dev/null || [ ! -w "${GIT_TARGET}" ]; then
    log "FEHLER: Zielpfad nicht beschreibbar: ${GIT_TARGET}"
    printf '{"status":"error","last_run":"%s","duration_sec":0,"items":[]}\n' "${START_TS}" > "${STATUS}"
    exit 1
fi
chmod 755 "${GIT_TARGET}" 2>/dev/null || true

# GitHub-Token nur ueber GIT_ASKPASS (nie in URL, nie im Log)
export GIT_TERMINAL_PROMPT=0
# haengende Verbindungen abbrechen (unter 1 KB/s fuer 60 s), sonst blockiert ein Lauf die Sperre fuer alle folgenden
export GIT_HTTP_LOW_SPEED_LIMIT=1000 GIT_HTTP_LOW_SPEED_TIME=60
# Token je Repo: GIT_TOKEN_<NAME> (Name gross, alles ausser A-Z/0-9 wird _), sonst GIT_TOKEN
repo_token() {
    K="GIT_TOKEN_$(printf '%s' "$1" | tr 'a-z' 'A-Z' | tr -c 'A-Z0-9' '_')"
    eval "V=\${${K}:-}"
    [ -n "${V}" ] || V="${GIT_TOKEN:-}"
    printf '%s' "${V}"
}
ASKPASS=$(mktemp)
printf '#!/bin/sh\ncase "$1" in\n  Username*) echo x-access-token ;;\n  *) echo "$GIT_ASKPASS_TOKEN" ;;\nesac\n' > "${ASKPASS}"
chmod 700 "${ASKPASS}"

# ── 1) Mirror + Bundle ────────────────────────────────────────────────────────
for ENTRY in ${GIT_REPOS}; do
    NAME="${ENTRY%%|*}"
    URL="${ENTRY#*|}"
    if ! safe_name "${NAME}" || [ "${URL}" = "${ENTRY}" ] || [ -z "${URL}" ]; then
        log "FEHLER: Ungueltiger GIT_REPOS-Eintrag (erwartet name|url): ${NAME}"
        add_item "$(json_item "${NAME:-?}" mirror error 0)"
        ERR=1
        continue
    fi

    RT=$(repo_token "${NAME}")
    if [ -n "${RT}" ]; then export GIT_ASKPASS="${ASKPASS}" GIT_ASKPASS_TOKEN="${RT}"; else unset GIT_ASKPASS GIT_ASKPASS_TOKEN; fi
    RT=""
    MIRROR="${GIT_TARGET}/mirrors/${NAME}.git"
    BUNDLE_DIR="${GIT_TARGET}/bundles/${DAY}"
    BUNDLE="${BUNDLE_DIR}/${NAME}.bundle"
    BYTES=0
    STAT="ok"
    log "Mirror: ${NAME}"

    if [ ! -d "${MIRROR}" ]; then
        mkdir -p "${GIT_TARGET}/mirrors"
        git init --bare -q "${MIRROR}" >> "${LOG}" 2>&1
        git -C "${MIRROR}" remote add origin "${URL}" >> "${LOG}" 2>&1
        git -C "${MIRROR}" config --replace-all remote.origin.fetch '+refs/heads/*:refs/heads/*'
        git -C "${MIRROR}" config --add remote.origin.fetch '+refs/tags/*:refs/tags/*'
    else
        git -C "${MIRROR}" remote set-url origin "${URL}" >> "${LOG}" 2>&1
    fi

    if git -C "${MIRROR}" fetch --prune origin >> "${LOG}" 2>&1; then
        mark_ok "${NAME}" mirror
        if [ -z "$(git -C "${MIRROR}" for-each-ref --count=1 2>/dev/null)" ]; then
            log "Hinweis: ${NAME} ist leer - kein Bundle."
        else
            # HEAD des Mirrors auf den Standard-Branch des Remotes setzen, damit "git clone <bundle>" einen Stand auscheckt
            DEF=$(git -C "${MIRROR}" ls-remote --symref origin HEAD 2>/dev/null | awk '/^ref:/ {sub("refs/heads/", "", $2); print $2; exit}')
            if [ -z "${DEF}" ] || ! git -C "${MIRROR}" show-ref --verify --quiet "refs/heads/${DEF}"; then
                for DEF in main master; do
                    git -C "${MIRROR}" show-ref --verify --quiet "refs/heads/${DEF}" && break
                    DEF=""
                done
            fi
            [ -n "${DEF}" ] && git -C "${MIRROR}" symbolic-ref HEAD "refs/heads/${DEF}"
            mkdir -p "${BUNDLE_DIR}"
            if git -C "${MIRROR}" bundle create "${BUNDLE}.tmp" --all >> "${LOG}" 2>&1 \
               && git -C "${MIRROR}" bundle verify "${BUNDLE}.tmp" >> "${LOG}" 2>&1; then
                mv "${BUNDLE}.tmp" "${BUNDLE}"
                BYTES=$(wc -c < "${BUNDLE}")
                log "Bundle ok: ${NAME}.bundle (${BYTES} Bytes)"
            else
                rm -f "${BUNDLE}.tmp"
                log "FEHLER: Bundle fuer ${NAME} fehlgeschlagen."
                STAT="error"; ERR=1
            fi
        fi
    else
        log "FEHLER: Fetch fuer ${NAME} fehlgeschlagen (Token/URL pruefen)."
        STAT="error"; ERR=1
    fi
    add_item "$(json_item "${NAME}" mirror "${STAT}" "${BYTES}")"
done

# ── 2) Snapshot per SSH/rsync ─────────────────────────────────────────────────
SNAP_PRECHECK=""
if [ -n "${GIT_SRC_HOST}" ] && [ -n "${GIT_SRC_PATHS}" ]; then
    if [ -z "${GIT_SRC_USER}" ]; then
        SNAP_PRECHECK="Quell-Benutzer (GIT_SRC_USER) fehlt"
    elif [ ! -f "${KEY}" ]; then
        SNAP_PRECHECK="SSH-Schluessel fehlt: ${KEY}"
    fi
fi
if [ -n "${SNAP_PRECHECK}" ]; then
    log "FEHLER: Snapshot nicht moeglich - ${SNAP_PRECHECK}."
    for ENTRY in ${GIT_SRC_PATHS}; do
        NAME="${ENTRY%%|*}"
        safe_name "${NAME}" || NAME="?"
        add_item "$(json_item "${NAME}" snapshot error 0)"
    done
    ERR=1
elif [ -n "${GIT_SRC_HOST}" ] && [ -n "${GIT_SRC_PATHS}" ]; then
    umask 077
    SSH_CMD="ssh -i ${KEY} -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=${KNOWN} -o ConnectTimeout=15 -o ServerAliveInterval=30"
    PREV=$(ls -1 "${GIT_TARGET}/snapshots" 2>/dev/null | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | grep -v "^${DAY}$" | sort | tail -1)
    for ENTRY in ${GIT_SRC_PATHS}; do
        NAME="${ENTRY%%|*}"
        RPATH="${ENTRY#*|}"
        if ! safe_name "${NAME}" || [ "${RPATH}" = "${ENTRY}" ] || [ -z "${RPATH}" ]; then
            log "FEHLER: Ungueltiger GIT_SRC_PATHS-Eintrag (erwartet name|pfad): ${NAME}"
            add_item "$(json_item "${NAME:-?}" snapshot error 0)"
            ERR=1
            continue
        fi
        DEST="${GIT_TARGET}/snapshots/${DAY}/${NAME}"
        mkdir -p "${DEST}"
        LINK=""
        if [ -n "${PREV}" ] && [ -d "${GIT_TARGET}/snapshots/${PREV}/${NAME}" ]; then
            LINK="--link-dest=${GIT_TARGET}/snapshots/${PREV}/${NAME}"
        fi
        log "Snapshot: ${NAME} <- ${GIT_SRC_USER}@${GIT_SRC_HOST}:${RPATH}"
        rsync -a --no-owner --no-group --omit-dir-times --delete --timeout=300 ${LINK} \
            --exclude='.venv/' --exclude='node_modules/' --exclude='__pycache__/' --exclude='.cache/' \
            -e "${SSH_CMD}" "${GIT_SRC_USER}@${GIT_SRC_HOST}:${RPATH}/" "${DEST}/" >> "${LOG}" 2>&1
        RC=$?
        BYTES=0
        # rsync 24 = Dateien waehrend des Laufs verschwunden (unkritisch)
        if [ ${RC} -eq 0 ] || [ ${RC} -eq 24 ]; then
            mark_ok "${NAME}" snapshot
            STAT="ok"
            KB=$(du -sk "${DEST}" 2>/dev/null | cut -f1)
            BYTES=$(( ${KB:-0} * 1024 ))
        else
            log "FEHLER: Snapshot ${NAME} fehlgeschlagen (rsync Exit ${RC})."
            STAT="error"; ERR=1
        fi
        add_item "$(json_item "${NAME}" snapshot "${STAT}" "${BYTES}")"
    done
    umask 022
else
    log "Snapshot-Teil uebersprungen (GIT_SRC_HOST/GIT_SRC_PATHS nicht gesetzt)."
fi

# ── 3) Retention (nur nach fehlerfreiem Lauf) + Monatsstand ──────────────────
if [ -z "${ITEMS}" ]; then
    log "Nichts konfiguriert - kein Monatsstand, keine Retention."
elif [ ${ERR} -eq 0 ]; then
    if [ ! -d "${GIT_TARGET}/monthly/${MONTH}" ] || [ -z "$(ls -A "${GIT_TARGET}/monthly/${MONTH}" 2>/dev/null)" ]; then
        mkdir -p "${GIT_TARGET}/monthly/${MONTH}"
        for KIND in bundles snapshots; do
            if [ -d "${GIT_TARGET}/${KIND}/${DAY}" ]; then
                cp -al "${GIT_TARGET}/${KIND}/${DAY}" "${GIT_TARGET}/monthly/${MONTH}/${KIND}" 2>/dev/null \
                    || cp -a "${GIT_TARGET}/${KIND}/${DAY}" "${GIT_TARGET}/monthly/${MONTH}/${KIND}" \
                    || log "FEHLER: Monatsstand ${KIND} konnte nicht angelegt werden."
            fi
        done
        log "Monatsstand ${MONTH} angelegt."
    fi

    CUT_DAY=$(date -d "-${GIT_RETENTION_DAYS} days" +%F)
    for KIND in bundles snapshots; do
        for D in "${GIT_TARGET}/${KIND}"/*; do
            [ -d "${D}" ] || continue
            B=$(basename "${D}")
            case "${B}" in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) continue ;; esac
            if [ "$(expr "${B}" \< "${CUT_DAY}")" = "1" ]; then
                rm -rf "${D}"
                log "Retention: ${KIND}/${B} geloescht."
            fi
        done
    done

    CUT_MONTH=$(date -d "$(date +%Y-%m-01) -${GIT_RETENTION_MONTHS} months" +%Y-%m)
    for D in "${GIT_TARGET}"/monthly/*; do
        [ -d "${D}" ] || continue
        B=$(basename "${D}")
        case "${B}" in [0-9][0-9][0-9][0-9]-[0-9][0-9]) ;; *) continue ;; esac
        if [ "$(expr "${B}" \< "${CUT_MONTH}")" = "1" ]; then
            rm -rf "${D}"
            log "Retention: monthly/${B} geloescht."
        fi
    done
else
    log "Retention uebersprungen (Lauf mit Fehlern)."
fi

# ── Rechte: Mirror, Bundles und deren Monatsstaende lesbar, Snapshots privat ──
# (heilt auch Ordner, die frueher mit 700 angelegt wurden; nie rekursiv ueber snapshots,
#  denn Monatsstaende der Snapshots sind Hardlinks auf dieselben Dateien)
chmod 755 "${GIT_TARGET}" 2>/dev/null
for P in mirrors bundles; do
    [ -d "${GIT_TARGET}/${P}" ] && find "${GIT_TARGET}/${P}" ! -type l -exec chmod go+rX {} + 2>/dev/null
done
if [ -d "${GIT_TARGET}/monthly" ]; then
    chmod go+rx "${GIT_TARGET}/monthly" 2>/dev/null
    for M in "${GIT_TARGET}"/monthly/*; do
        [ -d "${M}" ] || continue
        chmod go+rx "${M}" 2>/dev/null
        [ -d "${M}/bundles" ] && find "${M}/bundles" ! -type l -exec chmod go+rX {} + 2>/dev/null
        [ -d "${M}/snapshots" ] && chmod 700 "${M}/snapshots" 2>/dev/null
    done
fi
[ -d "${GIT_TARGET}/snapshots" ] && chmod 700 "${GIT_TARGET}/snapshots" 2>/dev/null

# ── Status ────────────────────────────────────────────────────────────────────
END=$(date +%s)
DUR=$((END - START))
END_TS=$(date '+%F %T')
if [ -z "${ITEMS}" ]; then OVERALL="skipped"; elif [ ${ERR} -eq 0 ]; then OVERALL="ok"; else OVERALL="error"; fi
printf '{"status":"%s","last_run":"%s","duration_sec":%d,"items":[%s]}\n' \
    "${OVERALL}" "${END_TS}" "${DUR}" "${ITEMS}" > "${STATUS}.tmp" && mv "${STATUS}.tmp" "${STATUS}"
[ "${OVERALL}" = "ok" ] && date '+%F %T' > "${STATE}/_overall.ok"

log "=== Git-Backup Ende: ${OVERALL} (${DUR}s) ==="
exit ${ERR}
