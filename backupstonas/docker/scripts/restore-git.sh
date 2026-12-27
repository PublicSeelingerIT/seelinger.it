#!/bin/sh
# Ersteller Torsten Seelinger und Claude
# Datum 2026-10-03
# Version 1.1
# Beschreibung: Stellt ein Repo aus einem Git-Bundle der Sicherung wieder her. Aufruf: restore-git.sh <repo> <d:YYYY-MM-DD|m:YYYY-MM> <github|nas> <refs-datei>
#   github: gewaehlte Branches/Tags ohne Force nach GitHub pushen; wird der Ref abgelehnt (GitHub weiter/anders), Ablage als restore/-Kopie.
#   nas:    komplette Arbeitskopie nach <GIT_RESTORE_DIR>/<repo>-<datum> klonen (bestehende Ordner werden nie ueberschrieben).
# Token je Repo: GIT_TOKEN_<NAME> (sonst GIT_TOKEN). Konfiguration wie git-backup.sh (backup.conf, git.env). Ergebnis in /data/logs/git_restore.json, Protokoll in git-restore.log.

CONF="${GIT_CONF:-/data/config/backup.conf}"
ENVF="${GIT_ENV_FILE:-/data/config/git.env}"
LOGDIR="${GIT_LOGDIR:-/data/logs}"
LOCK="${GIT_LOCK:-/tmp/git-backup.lock}"
LOG="${LOGDIR}/git-restore.log"
RESULT="${LOGDIR}/git_restore.json"
GIT_TARGET="/share/Backup/repo-backups"
GIT_REPOS=""
GIT_RESTORE_DIR=""

[ -f "${CONF}" ] && . "${CONF}"
[ -f "${ENVF}" ] && . "${ENVF}"
[ -n "${GIT_RESTORE_DIR}" ] || GIT_RESTORE_DIR="$(dirname "${GIT_TARGET}")/restore"

REPO="$1"; DATEKEY="$2"; MODE="$3"; REFSF="$4"

export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'
export GIT_TERMINAL_PROMPT=0 GIT_HTTP_LOW_SPEED_LIMIT=1000 GIT_HTTP_LOW_SPEED_TIME=60
umask 022
mkdir -p "${LOGDIR}"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "${LOG}"; }

# Protokoll grob kuerzen
if [ -f "${LOG}" ] && [ "$(wc -c < "${LOG}")" -gt 1048576 ]; then
    tail -n 2000 "${LOG}" > "${LOG}.tmp" && mv "${LOG}.tmp" "${LOG}"
fi

TMP=""; ASKPASS=""; HAVE_LOCK=0
cleanup() {
    [ -n "${TMP}" ] && rm -rf "${TMP}"
    [ -n "${ASKPASS}" ] && rm -f "${ASKPASS}"
    [ -n "${REFSF}" ] && case "${REFSF}" in "${LOGDIR}"/git_restore_refs.*) rm -f "${REFSF}" ;; esac
    [ "${HAVE_LOCK}" = 1 ] && rm -rf "${LOCK}"
}
trap cleanup EXIT

ITEMS=""
add() { if [ -z "${ITEMS}" ]; then ITEMS="$1"; else ITEMS="${ITEMS},$1"; fi; }
finish() {
    # $1 state (ok|error)  $2 meldung
    printf '{"state":"%s","repo":"%s","date":"%s","mode":"%s","finished":"%s","message":"%s","items":[%s]}\n' \
        "$1" "${REPO}" "${DATEKEY}" "${MODE}" "$(date '+%F %T')" "$2" "${ITEMS}" > "${RESULT}"
    log "Ergebnis: $1 - $2"
    [ "$1" = ok ] && exit 0 || exit 1
}

# Eingaben pruefen (nie ungeprueft verwenden)
case "${REPO}" in ""|.*|*[!A-Za-z0-9._-]*) echo "Ungueltiges Repo"; exit 2 ;; esac
case "${MODE}" in github|nas) ;; *) echo "Ungueltiges Ziel"; exit 2 ;; esac
URL=""
for E in ${GIT_REPOS}; do [ "${E%%|*}" = "${REPO}" ] && URL="${E#*|}"; done
[ -n "${URL}" ] || { echo "Repo nicht in der Konfiguration"; exit 2; }
case "${DATEKEY}" in
    d:[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) D="${DATEKEY#d:}"; BUNDLE="${GIT_TARGET}/bundles/${D}/${REPO}.bundle" ;;
    m:[0-9][0-9][0-9][0-9]-[0-9][0-9]) D="${DATEKEY#m:}"; BUNDLE="${GIT_TARGET}/monthly/${D}/bundles/${REPO}.bundle" ;;
    *) echo "Ungueltiges Datum"; exit 2 ;;
esac
[ -f "${BUNDLE}" ] || { echo "Bundle fehlt"; exit 2; }
if [ "${MODE}" = github ]; then
    case "${REFSF}" in "${LOGDIR}"/git_restore_refs.*) [ -f "${REFSF}" ] || { echo "Auswahl fehlt"; exit 2; } ;; *) echo "Auswahl fehlt"; exit 2 ;; esac
fi

# Sperre gemeinsam mit git-backup.sh (kein Parallellauf)
if ! mkdir "${LOCK}" 2>/dev/null; then
    OLD=$(cat "${LOCK}/pid" 2>/dev/null)
    if [ -n "${OLD}" ] && kill -0 "${OLD}" 2>/dev/null; then
        echo "Sicherung oder Wiederherstellung laeuft bereits"; exit 3
    fi
    rm -rf "${LOCK}"; mkdir "${LOCK}" || exit 1
fi
echo $$ > "${LOCK}/pid"; HAVE_LOCK=1

printf '{"state":"running","repo":"%s","date":"%s","mode":"%s","items":[]}\n' "${REPO}" "${DATEKEY}" "${MODE}" > "${RESULT}"
log "=== Wiederherstellung Start: ${REPO} ${DATEKEY} -> ${MODE} ==="

if [ "${MODE}" = nas ]; then
    DEST="${GIT_RESTORE_DIR}/${REPO}-${D}"
    [ -e "${DEST}" ] && finish error "Zielordner existiert bereits (wird nie ueberschrieben): ${DEST}"
    mkdir -p "${GIT_RESTORE_DIR}" || finish error "Ordner nicht anlegbar: ${GIT_RESTORE_DIR}"
    if git clone -q "${BUNDLE}" "${DEST}" >> "${LOG}" 2>&1; then
        git -C "${DEST}" remote remove origin >> "${LOG}" 2>&1
        add "{\"ref\":\"alles\",\"status\":\"ok\"}"
        finish ok "Arbeitskopie: ${DEST}"
    fi
    rm -rf "${DEST}"
    finish error "Clone aus dem Bundle fehlgeschlagen"
fi

# github: Token nur ueber GIT_ASKPASS
# Token je Repo: GIT_TOKEN_<NAME> (Name gross, alles ausser A-Z/0-9 wird _), sonst GIT_TOKEN
repo_token() {
    K="GIT_TOKEN_$(printf '%s' "$1" | tr 'a-z' 'A-Z' | tr -c 'A-Z0-9' '_')"
    eval "V=\${${K}:-}"
    [ -n "${V}" ] || V="${GIT_TOKEN:-}"
    printf '%s' "${V}"
}
RT=$(repo_token "${REPO}")
[ -n "${RT}" ] || finish error "Kein GitHub-Token fuer dieses Repo hinterlegt"
ASKPASS=$(mktemp); chmod 700 "${ASKPASS}"
printf '#!/bin/sh\ncase "$1" in\n  Username*) echo x-access-token ;;\n  *) echo "$GIT_ASKPASS_TOKEN" ;;\nesac\n' > "${ASKPASS}"
export GIT_ASKPASS="${ASKPASS}" GIT_ASKPASS_TOKEN="${RT}"
RT=""

TMP=$(mktemp -d)
git init --bare -q "${TMP}/r" >> "${LOG}" 2>&1
if ! git -C "${TMP}/r" fetch -q "${BUNDLE}" '+refs/heads/*:refs/heads/*' '+refs/tags/*:refs/tags/*' >> "${LOG}" 2>&1; then
    finish error "Bundle konnte nicht gelesen werden"
fi
HEADS=$(git bundle list-heads "${BUNDLE}" 2>/dev/null)
ERR=0
while IFS= read -r REF; do
    [ -n "${REF}" ] || continue
    # nur Refs, die wirklich im Bundle stehen und ein sicheres Namensmuster haben
    HASH=$(printf '%s\n' "${HEADS}" | awk -v r="${REF}" '$2 == r {print $1; exit}')
    case "${REF}" in
        refs/heads/*|refs/tags/*) ;; *) HASH="" ;;
    esac
    case "${REF}" in *[!A-Za-z0-9._/-]*|*..*|*//*|*/.*|*/|*.lock) HASH="" ;; esac
    if [ -z "${HASH}" ]; then
        log "Uebersprungen (nicht im Bundle oder ungueltig): ${REF}"
        add "{\"ref\":\"ungueltig\",\"status\":\"error\"}"; ERR=1; continue
    fi
    NAME="${REF#refs/*/}"
    if git -C "${TMP}/r" push -q "${URL}" "${HASH}:${REF}" >> "${LOG}" 2>&1; then
        log "OK: ${REF}"
        add "{\"ref\":\"${REF}\",\"status\":\"ok\",\"target\":\"${REF}\"}"
        continue
    fi
    case "${REF}" in
        refs/heads/*) ALT="refs/heads/restore/${NAME}-${D}" ;;
        *) ALT="refs/tags/restore-${NAME}-${D}" ;;
    esac
    log "Abgelehnt: ${REF} - lege ${ALT} an"
    if git -C "${TMP}/r" push -q "${URL}" "${HASH}:${ALT}" >> "${LOG}" 2>&1; then
        add "{\"ref\":\"${REF}\",\"status\":\"copy\",\"target\":\"${ALT}\"}"
    else
        log "FEHLER: ${REF} (auch ${ALT} abgelehnt)"
        add "{\"ref\":\"${REF}\",\"status\":\"error\"}"; ERR=1
    fi
done < "${REFSF}"

[ "${ERR}" = 0 ] && finish ok "Wiederherstellung abgeschlossen" || finish error "Mindestens ein Ref ist fehlgeschlagen (Details im Protokoll)"
