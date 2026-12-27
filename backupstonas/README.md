# BackupsToNAS

Holt Cloud-Konten, E-Mails und GitHub-Repositories auf dein NAS und legt die wichtigen Ordner des NAS verschlüsselt außer Haus ab. Ein Docker-Container, eine Oberfläche im Browser, ein Master-Passwort.

**Ausführliche Anleitung mit Bildern:** https://seelinger.it/software/backupstonas.html

[![Übersicht](bilder/uebersicht.webp)](https://seelinger.it/software/backupstonas.html#rundgang)

## Was es sichert
- **Auf das NAS:** OneDrive, Google Drive, IMAP-Postfächer, GitHub-Repositories
- **Außer Haus:** ausgewählte Ordner des NAS, verschlüsselt mit restic, nach OneDrive, Google Drive, Jottacloud, SFTP oder S3
- **Im Blick:** ob Sicherungen von Proxmox, Veeam und dem Handy noch ankommen

## Schnellstart (Linux mit Docker)
```sh
git clone https://github.com/PublicSeelingerIT/seelinger.it.git
cd seelinger.it/backupstonas/docker
sudo docker build -t backupstonas:3.0.1 .
```
Starten, QNAP, Einrichtung und Notfall stehen in der [Anleitung](https://seelinger.it/software/backupstonas.html).

## Gut zu wissen
- Getestet auf x86_64. ARM64 ist vorgesehen, aber noch nicht getestet.
- Geteilte Ordner anderer Personen in OneDrive sind nicht getestet.
- Das Master-Passwort lässt sich nicht zurücksetzen. Ohne es sind Zugänge und Archive verloren.
- Prüfe deine Sicherungen selbst, indem du regelmäßig etwas zurückholst.

## Lizenz
[MIT](LICENSE), © 2026 Torsten Seelinger, [Seelinger.IT](https://seelinger.it). Ohne Gewährleistung. Beim Bauen werden Python, rclone (MIT), restic (BSD 2-Clause), git (GPL 2) und weitere freie Programme aus ihren offiziellen Quellen geladen. Genannte Marken gehören ihren Inhabern, zu ihnen besteht keine Verbindung.
