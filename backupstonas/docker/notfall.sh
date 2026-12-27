#!/bin/sh
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-27
# Version 1.0
# Beschreibung: Stellt BackupsToNAS nach einem Totalausfall auf einem beliebigen Linux wieder her. Liegt in OneDrive im Ordner "Notfall".
#   Eingabe:
#     Zielordner       Optional (Standard /srv/backupstonas), z. B.: sudo sh notfall.sh /mnt/platte/backupstonas
#     Master-Passwort  Pflicht, wird abgefragt und nirgends gespeichert.
#   Ablauf in Kurzfassung:
#     Pruefung:      Docker vorhanden, Ordner BackupsToNAS-Archiv neben diesem Skript, Ziel noch leer (es wird nie etwas ueberschrieben).
#     Durchfuehrung: Programm bauen, Konten und Zugaenge entschluesseln, Container starten.
#     Ergebnis:      Oberflaeche unter https://<Adresse dieses Rechners>:18443, dort "Wiederherstellen" > "Ordner der NAS".
die() { echo "ABBRUCH: $*" >&2; exit 1; }
H=$(cd "$(dirname "$0")" && pwd) || exit 1
Z="${1:-/srv/backupstonas}"
D="${DOCKER:-docker}"
case "${Z}" in /*) ;; *) die "Bitte den Zielordner mit / am Anfang angeben." ;; esac
case "${H}${Z}" in *:*) die "Der Ordnername darf keinen Doppelpunkt enthalten." ;; esac
"$D" info > /dev/null 2>&1 || die "Docker fehlt oder braucht Administratorrechte. Mit sudo starten, installieren mit: curl -fsSL https://get.docker.com | sudo sh"
[ -f "${H}/BackupsToNAS-Archiv/vault.json" ] && [ -d "${H}/BackupsToNAS-Archiv/self" ] || die "Der Ordner BackupsToNAS-Archiv fehlt neben diesem Skript. Bitte den ganzen Ordner Notfall herunterladen."
[ -f "${H}/programm.tar.gz" ] || die "programm.tar.gz fehlt neben diesem Skript."
[ -e "${Z}/daten/config" ] && die "In ${Z} liegt schon eine Einrichtung. Bitte einen anderen Zielordner angeben."
"$D" inspect --type container backupstonas > /dev/null 2>&1 && die "Hier laeuft schon ein Container mit dem Namen backupstonas."

echo "1/3 Programm bauen (einige Minuten) ..."
B=$(mktemp -d) || exit 1
trap 'rm -rf "${B}"' EXIT
tar xzf "${H}/programm.tar.gz" -C "${B}" || die "programm.tar.gz ist beschaedigt."
"$D" build -t backupstonas:notfall "${B}" || die "Das Programm liess sich nicht bauen (Internetzugang noetig)."

echo "2/3 Konten und Zugaenge entschluesseln"
mkdir -p "${Z}/daten" "${Z}/backup" && chmod 700 "${Z}/daten" || die "Ordner ${Z} laesst sich nicht anlegen."
[ -d "${Z}/backup/BackupsToNAS-Archiv" ] || cp -r "${H}/BackupsToNAS-Archiv" "${Z}/backup/" || die "Zu wenig Platz in ${Z}."
chmod 700 "${Z}/backup/BackupsToNAS-Archiv"
if [ -t 0 ]; then
    printf 'Master-Passwort (bleibt unsichtbar, danach Enter): '
    trap 'stty echo; rm -rf "${B}"' EXIT
    stty -echo
fi
IFS= read -r PW
[ -t 0 ] && { stty echo; echo; }
printf '%s\n' "${PW}" | "$D" run --rm -i -v "${Z}/daten:/ziel" -v "${Z}/backup/BackupsToNAS-Archiv:/archiv" --entrypoint python3 backupstonas:notfall \
    /app/scripts/archive.py restore-self /archiv /ziel/config
R=$?
PW=""
# nach einem falschen Passwort bleibt kein halber Stand zurueck (nur ein leerer Ordner)
[ "${R}" = 0 ] || { rmdir "${Z}/daten/config" 2> /dev/null; die "Das hat nicht geklappt. Meist ist das Master-Passwort falsch. Bitte noch einmal starten."; }

echo "3/3 Starten"
"$D" run -d --name backupstonas --restart unless-stopped -p 18080:18080 -p 18443:18443 -v "${Z}/daten:/data" -v "${Z}/backup:/share/Backup" backupstonas:notfall > /dev/null \
    || die "Der Container startet nicht. Meist ist Port 18080 oder 18443 schon belegt. Dort freimachen, dann: docker start backupstonas"
echo "FERTIG. Im Browser https://<Adresse dieses Rechners>:18443 oeffnen und mit dem Master-Passwort anmelden."
echo "Danach: Wiederherstellen > Ordner der NAS. Zurueckgeholtes liegt in ${Z}/backup/Wiederherstellung."
