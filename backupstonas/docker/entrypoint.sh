#!/bin/sh
# Ersteller Torsten Seelinger
# Datum 2026-12-27
# Version 3.1

DATA_DIR="/data"
BACKUP_CONF="${DATA_DIR}/config/backup.conf"

if [ ! -f "${BACKUP_CONF}" ]; then
    cp /app/scripts/backup.conf.template "${BACKUP_CONF}" 2>/dev/null || true
fi

# QNAP vererbt Zugriffsregeln in den Container, die den Dienstbenutzer (backup-leser) aussperren. Nur im Container aufheben, nie an Freigaben
python3 /app/scripts/nas_scan.py prepare

echo "BackupsToNAS Container gestartet."

# darin steht das Passwort des Mailservers: nur fuer das Programm lesbar
chmod 600 "${BACKUP_CONF}" 2>/dev/null

# Hintergrund-Loop: liest Uhrzeit + Wochentage bei jeder Iteration neu aus backup.conf
(
    LAST_RUN_MIN=""
    while true; do
        BACKUP_TIME="02:00"
        BACKUP_DAYS="1 2 3 4 5 6 7"
        [ -f "${BACKUP_CONF}" ] && . "${BACKUP_CONF}"

        BACKUP_HOUR=$(echo "${BACKUP_TIME}" | cut -d':' -f1 | sed 's/^0*//')
        BACKUP_MINUTE=$(echo "${BACKUP_TIME}" | cut -d':' -f2 | sed 's/^0*//')
        [ -z "${BACKUP_HOUR}" ] && BACKUP_HOUR=0
        [ -z "${BACKUP_MINUTE}" ] && BACKUP_MINUTE=0

        NOW_H=$(date +%-H)
        NOW_M=$(date +%-M)
        NOW_DOW=$(date +%u)
        NOW_KEY="$(date +%Y%m%d)-${NOW_H}:${NOW_M}"

        if [ "${NOW_H}" = "${BACKUP_HOUR}" ] && [ "${NOW_M}" = "${BACKUP_MINUTE}" ] && [ "${NOW_KEY}" != "${LAST_RUN_MIN}" ]; then
            MATCH=0
            for D in ${BACKUP_DAYS}; do
                [ "${D}" = "${NOW_DOW}" ] && MATCH=1 && break
            done
            if [ ${MATCH} -eq 1 ]; then
                LAST_RUN_MIN="${NOW_KEY}"
                /bin/sh /app/scripts/backup.sh >> /data/logs/cron.log 2>&1
            else
                LAST_RUN_MIN="${NOW_KEY}"
            fi
        fi

        sleep 30
    done
) &

# Zweiter, unabhaengiger Loop fuer die Git-Sicherung (laeuft im Hintergrund, blockiert den OneDrive-Loop nicht)
(
    GIT_LAST_KEY=""
    while true; do
        GIT_BACKUP_TIME="21:00"
        GIT_BACKUP_DAYS="1 2 3 4 5 6 7"
        GIT_REPOS=""
        GIT_SRC_PATHS=""
        [ -f "${BACKUP_CONF}" ] && . "${BACKUP_CONF}"

        if [ -n "${GIT_REPOS}${GIT_SRC_PATHS}" ]; then
            G_HOUR=$(echo "${GIT_BACKUP_TIME}" | cut -d':' -f1 | sed 's/^0*//')
            G_MIN=$(echo "${GIT_BACKUP_TIME}" | cut -d':' -f2 | sed 's/^0*//')
            [ -z "${G_HOUR}" ] && G_HOUR=0
            [ -z "${G_MIN}" ] && G_MIN=0
            G_KEY="$(date +%Y%m%d)-$(date +%-H):$(date +%-M)"
            if [ "$(date +%-H)" = "${G_HOUR}" ] && [ "$(date +%-M)" = "${G_MIN}" ] && [ "${G_KEY}" != "${GIT_LAST_KEY}" ]; then
                GIT_LAST_KEY="${G_KEY}"
                for D in ${GIT_BACKUP_DAYS}; do
                    if [ "${D}" = "$(date +%u)" ]; then
                        /bin/sh /app/scripts/git-backup.sh > /dev/null 2>> /data/logs/git-cron.log
                        break
                    fi
                done
            fi
        fi

        sleep 30
    done
) &

# Dritter Loop: Eigensicherung der Konfiguration, einmal taeglich, unabhaengig von allen anderen Laeufen
(
    sleep 120
    while true; do
        python3 /app/scripts/archive.py self --if-older 20 > /dev/null 2>&1
        sleep 1800
    done
) &

# Vierter Loop: Groessen der NAS-Ordner einmal taeglich auffrischen (erst, wenn die Auswahl schon einmal benutzt wurde), niedrigste Prioritaet
(
    sleep 600
    while true; do
        python3 /app/scripts/nas_scan.py scan --if-older 20 > /dev/null 2>&1
        sleep 1800
    done
) &

# Fuenfter Loop: Kopie der gewaehlten NAS-Ordner in die Cloud. Startet zur eingestellten Uhrzeit und setzt unterbrochene Laeufe fort
(
    sleep 90
    while true; do
        python3 /app/scripts/cloud_copy.py tick > /dev/null 2>> /data/logs/cloud_copy.err
        [ "$(wc -c < /data/logs/cloud_copy.err 2>/dev/null || echo 0)" -gt 1000000 ] && : > /data/logs/cloud_copy.err
        sleep 60
    done
) &

# Nach einem Neustart ist der Vault gesperrt: einmal per Mail erinnern, falls er nach 5 Minuten noch zu ist und IMAP-Postfaecher darauf warten
(
    sleep 300
    IMAP_COUNT=0
    [ -f "${BACKUP_CONF}" ] && . "${BACKUP_CONF}"
    if [ "${IMAP_COUNT:-0}" != "0" ] && python3 /app/scripts/imap_vault.py status | grep -q '"exists": true, "unlocked": false'; then
        python3 /app/scripts/send-mail.py --notice vault_locked "BackupsToNAS wurde neu gestartet. Bitte einmal am Dashboard anmelden, damit die E-Mail-Postfaecher weiter gesichert werden. OneDrive, Google und Git laufen unveraendert."
    fi
) > /dev/null 2>&1 &

cd /app/web && exec python3 server.py
