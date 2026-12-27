# Software- & Update-Dashboard (ChocoDashboard)

Windows-Oberfläche zum Installieren, Aktualisieren und Deinstallieren von Software: Chocolatey, winget, Microsoft Store und Windows-Updates in einem Fenster. Eine einzelne PowerShell-Datei, kein Installer.

**Beschreibung mit Bildern:** https://seelinger.it/software/chocodashboard.html

[![winget und Store im Dunkelmodus](https://seelinger.it/software/chocodashboard-winget.png)](https://seelinger.it/software/chocodashboard.html)

## Voraussetzungen
- Windows 10 oder 11 mit Windows PowerShell 5.1 (`powershell.exe`, nicht `pwsh`)
- Administratorrechte. Fehlen sie, bietet das Programm den Neustart mit erhöhten Rechten an.
- Chocolatey für den Bereich Chocolatey, winget (Windows 10 ab 1809 oder 11) für „winget & Store“

## Starten
`software-dashboard.ps1` herunterladen, dann in **Windows PowerShell** im Ordner der Datei:
```powershell
Unblock-File .\software-dashboard.ps1
powershell.exe -STA -ExecutionPolicy Bypass -File .\software-dashboard.ps1
```
Zum Ausprobieren ohne Wirkung `-DryRun` anhängen, dann werden Installationen nur protokolliert.

## EXE selbst bauen
Eine fertige EXE gibt es bewusst nicht. So siehst du vorher, was darin steckt. In Windows PowerShell 5.1:
```powershell
Install-Module ps2exe -Scope CurrentUser
Invoke-PS2EXE -InputFile .\software-dashboard.ps1 -OutputFile .\software-dashboard.exe -noConsole -requireAdmin -STA -title 'Seelinger.IT - Software- & Update-Dashboard' -company 'seelinger.it' -product 'Seelinger.IT - Software- & Update-Dashboard'
```
Die EXE ist nicht signiert, SmartScreen und Virenscanner können sich deshalb melden. `-STA` ist nötig, sonst startet die Oberfläche nicht.

## Startparameter
| Parameter | Bedeutung |
|---|---|
| `-CatalogPath` | Pfad zu einer eigenen `packages.json`. Ohne Angabe gilt eine Datei neben dem Skript, sonst der eingebettete Katalog. |
| `-LogDirectory` | Ordner für die Logdateien, Standard `%ProgramData%\ChocoDashboard\Logs` |
| `-DryRun` | protokolliert nur, führt nichts aus |
| `-Hell` | startet immer im hellen Design |
| `-SkipAdminCheck` | nur für Tests der Oberfläche |

## Gut zu wissen
- Es wird nie automatisch neu gestartet, ein ausstehender Neustart wird nur gemeldet.
- Deinstallieren über Chocolatey entfernt auch Abhängigkeiten. Braucht andere Software sie noch, fehlen sie dort.
- „Alles aktualisieren“ betrifft alle über Chocolatey installierten Pakete, nicht nur die aus dem Katalog.
- Aus `powershell.exe` starten, nicht aus der ISE.

## Lizenz
Freeware, © 2026 Torsten Seelinger, [Seelinger.IT](https://seelinger.it). Bedingungen in [LICENSE.txt](LICENSE.txt). „Chocolatey“ ist eine Marke der Chocolatey Software, Inc., zu der keine Verbindung besteht.
