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

## So wird daraus eine EXE
Eine fertige EXE gibt es bewusst nicht. Den Code können Sie [hier lesen](software-dashboard.ps1) und dann selbst umwandeln.

- **Wer:** ein normaler Windows-Benutzer, Administratorrechte braucht erst das fertige Programm
- **Wo:** Windows 10 oder 11, Datei im Ordner „Downloads“
- **Womit:** „Windows PowerShell“ (blaues Fenster), nicht PowerShell 7

1. **Version prüfen.** Es muss 5.1 herauskommen:
   ```powershell
   $PSVersionTable.PSVersion
   ```
2. **Datei entsperren.** Windows blockiert Dateien aus dem Internet:
   ```powershell
   cd $HOME\Downloads
   Unblock-File .\software-dashboard.ps1
   ```
3. **PS2EXE installieren**, nur einmal nötig. Rückfragen mit `J` bestätigen:
   ```powershell
   Install-Module ps2exe -Scope CurrentUser
   ```
4. **EXE erzeugen:**
   ```powershell
   Invoke-PS2EXE -InputFile .\software-dashboard.ps1 -OutputFile .\software-dashboard.exe -noConsole -requireAdmin -STA -title 'Seelinger IT - Software- & Update-Dashboard' -company 'seelinger.it' -product 'Seelinger IT - Software- & Update-Dashboard'
   ```
5. **Starten:** Doppelklick auf `software-dashboard.exe` und die Abfrage der Administratorrechte bestätigen.

| Schalter | Wofür |
|---|---|
| `-noConsole` | kein schwarzes Fenster im Hintergrund |
| `-requireAdmin` | fragt beim Start nach Administratorrechten |
| `-STA` | nötig, sonst startet die Oberfläche nicht |

| Problem | Lösung |
|---|---|
| Windows zeigt „Der Computer wurde durch Windows geschützt“ | Die EXE ist nicht signiert: „Weitere Informationen“ → „Trotzdem ausführen“ |
| Virenscanner meldet sich | Bei PS2EXE-Dateien ein bekannter Fehlalarm. Im Zweifel die PS1 direkt starten |
| `Invoke-PS2EXE` wird nicht gefunden | Fenster schließen, Windows PowerShell neu öffnen, Schritt 3 wiederholen |
| `Install-Module` oder `Invoke-PS2EXE` ist gesperrt (Ausführungsrichtlinie) | Vorher `Set-ExecutionPolicy -Scope Process Bypass` eingeben, gilt nur für dieses Fenster |

## Eigene Fassung aus dem Quellcode
| Datei | Inhalt |
|---|---|
| `software-dashboard.ps1` | fertiges Skript mit eingebetteter Paketliste, dafür genügt diese eine Datei |
| `scripts/Show-ChocoDashboard.ps1` | Quellskript |
| `scripts/packages.json` | Paketliste mit Bundles |
| `build/Build-ChocoDashboardExe.ps1` | setzt beides zusammen und baut auf Wunsch die EXE |
| `build/dashboard.ico` | Symbol der EXE |

Paketliste oder Quellskript ändern, dann in **Windows PowerShell 5.1** im Ordner `build`:
```powershell
powershell.exe -ExecutionPolicy Bypass -File .\Build-ChocoDashboardExe.ps1
```
Das Ergebnis sind `release\software-dashboard.ps1` und `build\software-dashboard.exe`. Fehlt das Modul `ps2exe`, wird es für Ihren Benutzer installiert. Mit `-NurPS1` entsteht nur das Skript, das geht auch mit `pwsh` und unter Linux. `-FuerWebseite` ist nur für die Pflege von seelinger.it gedacht. `Show-ChocoDashboard.ps1` immer als UTF-8 mit BOM speichern, sonst sind die Umlaute falsch.

**SHA-256 von `software-dashboard.ps1` (Version 3.8):** `BAC479C0970A54005AFC4298B53729D4B5333F13D5879C04659C5F42443EBA90`, prüfen mit `Get-FileHash .\software-dashboard.ps1`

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
[MIT](LICENSE.txt), © 2026 Torsten Seelinger, [Seelinger IT](https://seelinger.it). Sie dürfen den Code nutzen, anpassen und weitergeben, auch gewerblich, solange der Lizenztext mit dem Namen dabei bleibt. Ohne Gewährleistung. „Chocolatey“ ist eine Marke der Chocolatey Software, Inc., zu der keine Verbindung besteht.
