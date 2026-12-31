# NetMonitor

NetMonitor zeigt alle Netzwerkverbindungen Ihres Windows-PCs live im Browser. IP-Adressen und Programme sperren Sie per Klick über die Windows-Firewall. Die Seite läuft nur auf Ihrem eigenen PC unter http://127.0.0.1:1234/ und ist von anderen Geräten nicht erreichbar.

**Beschreibung mit Bildern:** https://seelinger.it/software/netmonitor.html

## Funktionen

| Bereich | Was es tut |
|---|---|
| Verbindungen | Alle TCP-Verbindungen mit Richtung, Programm, Prozess-ID, Adressen, Port und Status |
| Name | Name zur IP-Adresse (Reverse-DNS), erscheint nach ein bis zwei Aktualisierungen |
| Land/Anbieter | Land, Anbieter und AS-Nummer über ipwho.is, nur für öffentliche Adressen, abschaltbar mit `-NoGeo` |
| Datenmenge | Empfangen, Gesendet und Rate je Verbindung und je Programm (IPv4), dazu der Durchsatz aller Netzwerkkarten |
| Messen | Zählt ab dem Klick die Datenmenge eines Programms, mit Dauer, Durchschnitt und Spitze. Das Ergebnis landet in `netmonitor_messungen.csv` |
| IP sperren | Legt die Firewall-Regeln `NetMon-Block-<IP>` an, eingehend und ausgehend |
| Programm sperren | Legt die Firewall-Regeln `NetMon-Prog-<Pfad>` an |
| Schutz | Gateway, DNS-Server, eigene Adressen und wichtige Systemprogramme lassen sich nicht sperren |
| Protokoll | Jede neue Verbindung steht in `netmonitor_JJJJMMTT.csv` |

## Dateien

| Datei | Zweck |
|---|---|
| `Start-NetMonitor.ps1` | der NetMonitor selbst (Version 2.2) |
| `Install-NetMonitorTask.ps1` | richtet den Start mit Windows ein oder entfernt ihn (Version 1.0) |
| `LICENSE.txt` | MIT-Lizenz |

## Voraussetzungen

- Windows 10 oder 11 mit Windows PowerShell 5.1 (`powershell.exe`, nicht `pwsh`)
- Administratorrechte für Firewall und Datenmenge

## Installieren

### Schritt 1: Herunterladen und entpacken
- **Wer:** normaler Windows-Benutzer
- **Wo:** Ihr Windows-PC, `NetMonitor.zip` liegt im Ordner „Downloads“
- **Womit:** Windows PowerShell

```powershell
cd $HOME\Downloads
Get-FileHash .\NetMonitor.zip -Algorithm SHA256
Unblock-File .\NetMonitor.zip
Expand-Archive .\NetMonitor.zip -DestinationPath . -Force
```

Die Prüfsumme muss mit der auf https://seelinger.it/software/netmonitor.html übereinstimmen.

### Schritt 2: Einrichten
- **Wer:** Administrator
- **Wo:** Ihr Windows-PC
- **Womit:** Windows PowerShell, mit Rechtsklick „Als Administrator ausführen“

```powershell
powershell.exe -ExecutionPolicy Bypass -File "$HOME\Downloads\NetMonitor\Install-NetMonitorTask.ps1"
```

Nutzen Sie dafür ein anderes Administratorkonto, passen Sie den Pfad an: `$HOME` zeigt dann auf dessen Ordner. Auch die Verknüpfung liegt dann auf dessen Desktop.

NetMonitor startet ab jetzt mit Windows im Hintergrund (Konto SYSTEM, ohne Fenster).

### Schritt 3: Öffnen
- **Wer:** normaler Windows-Benutzer
- **Wo:** derselbe PC
- **Womit:** Browser, http://127.0.0.1:1234/ oder die Verknüpfung „NetMonitor“ auf dem Desktop

| Was | Wo |
|---|---|
| Programm | `C:\Program Files\NetMonitor\` |
| Protokolle | `C:\ProgramData\NetMonitor\` |
| Aufgabe | Aufgabenplanung, „NetMonitor“ |

**Aktualisieren:** neues ZIP entpacken und Schritt 2 wiederholen.

**Entfernen** (Administrator, Windows PowerShell „Als Administrator ausführen“). Mit `-RemoveRules` verschwinden auch alle Sperren:

```powershell
powershell.exe -ExecutionPolicy Bypass -File "$HOME\Downloads\NetMonitor\Install-NetMonitorTask.ps1" -Uninstall -RemoveRules
```

## Nur ausprobieren, ohne Installation

- **Wer:** Administrator
- **Wo:** Ihr Windows-PC, nach Schritt 1
- **Womit:** Windows PowerShell „Als Administrator ausführen“

```powershell
powershell.exe -ExecutionPolicy Bypass -File "$HOME\Downloads\NetMonitor\Start-NetMonitor.ps1"
```

Beenden mit `Strg+C`. Läuft NetMonitor schon im Hintergrund, ist Port 1234 belegt, dann zum Beispiel `-Port 1235` anhängen.

## Parameter

| Parameter | Skript | Bedeutung |
|---|---|---|
| `-Port 1234` | beide | Port, Standard 1234 |
| `-NoGeo` | beide | keine Online-Abfrage von Land und Anbieter |
| `-NoBrowser` | Start | beim Start keinen Browser öffnen |
| `-LogDir <Ordner>` | Start | Protokollordner, Standard `NetMonitor` im Benutzerordner |
| `-Uninstall` | Install | Aufgabe, Programmordner und Verknüpfung entfernen |
| `-RemoveRules` | Install | nur mit `-Uninstall`: alle Firewall-Regeln `NetMon-*` löschen |

## Grenzen

- Die Datenmenge je Verbindung gibt es nur für IPv4 und erst ab dem Moment, in dem NetMonitor die Verbindung sieht.
- Abgefragt wird alle 2 Sekunden, und nur solange die Seite offen ist. Sehr kurze Verbindungen dazwischen fehlen, auch im Protokoll.
- Gemessen wird nach Programmname. Alle Prozesse mit demselben Namen zählen zusammen.
- Gesperrt wird eine ganze IP-Adresse. Bei Cloud-Diensten kann das mehrere Dienste treffen.
- Sperren bleiben bestehen, auch wenn NetMonitor beendet ist.
- ipwho.is erlaubt kostenlos nur eine begrenzte Zahl von Abfragen am Tag. Danach bleibt die Spalte leer.

## Sicherheit und Datenschutz

- Der Webserver ist nur auf dem eigenen PC erreichbar (`127.0.0.1`) und prüft den Host-Header.
- Sperren und Messen brauchen ein Zufalls-Token, das bei jedem Start neu entsteht. Fremde Webseiten können nichts auslösen.
- **Es gibt keine Anmeldung.** Wer an diesem PC angemeldet ist, kann die Seite öffnen, alle Verbindungen sehen und Sperren setzen, auch ohne Administratorrechte. Auf PCs mit mehreren Benutzern und auf Terminalservern deshalb nicht dauerhaft installieren.
- Für „Land/Anbieter“ gehen die öffentlichen Gegenstellen an ipwho.is. Mit `-NoGeo` verlässt nichts Ihren PC außer den Namensabfragen an Ihren DNS-Server.
- Das Protokoll zeigt, wohin ein PC sich verbindet. Klären Sie den Einsatz in Unternehmen vorher mit Datenschutz und Betriebsrat.

## Lizenz

[MIT](LICENSE.txt), © 2026 Torsten Seelinger, [Seelinger IT](https://seelinger.it). Ohne Gewährleistung.

Ersteller Torsten Seelinger und Claude · NetMonitor 2.2, Installationsskript 1.0
