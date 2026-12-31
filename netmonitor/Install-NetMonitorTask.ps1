<#
.SYNOPSIS
Richtet den NetMonitor als geplante Aufgabe ein, die beim Windows-Start im Hintergrund laeuft (wie ein Dienst), oder entfernt sie wieder.

.DESCRIPTION
Eingabe:
- Port (Optional): Port des NetMonitors, Standard 1234. Parameter "-Port".
- NoGeo (Optional): Schalter, schaltet die Online-Abfrage von Land und Anbieter ab. Parameter "-NoGeo".
- Uninstall (Optional): Schalter, entfernt Aufgabe, Programmordner und Desktop-Verknuepfung. Parameter "-Uninstall".
- RemoveRules (Optional): Schalter, nur mit -Uninstall: loescht zusaetzlich alle Firewall-Regeln "NetMon-*". Parameter "-RemoveRules".

Ablauf in Kurzfassung:
1. Pruefung: Adminrechte und Quelldatei "Start-NetMonitor.ps1" im selben Ordner vorhanden.
2. Installation: Skript nach "C:\Program Files\NetMonitor" kopieren (nur Admins duerfen dort schreiben), Protokollordner "C:\ProgramData\NetMonitor" anlegen.
3. Aufgabe: geplante Aufgabe "NetMonitor" anlegen (Ausloeser Systemstart, Konto SYSTEM, hoechste Rechte, ohne Zeitlimit, Neustart bei Fehler) und sofort starten.
4. Ergebnis: Verknuepfung "NetMonitor" auf dem Desktop, Funktionstest auf http://127.0.0.1:<Port>/.
5. Deinstallation (-Uninstall): Aufgabe beenden und loeschen, Programmordner und Verknuepfung entfernen. Protokolle bleiben erhalten.

Hinweise:
- Das Skript laeuft aus "C:\Program Files", nicht aus dem Repo-Klon: so kann kein normaler Benutzer den Code aendern, der als SYSTEM laeuft.
- Nach einer Aenderung am Skript die Installation erneut ausfuehren (aktualisiert die Kopie und startet die Aufgabe neu).

# Ersteller Torsten Seelinger und Claude
# Datum 07.12.2026
# Version 1.0
#>
param(
    [int]$Port = 1234,
    [switch]$NoGeo,
    [switch]$Uninstall,
    [switch]$RemoveRules
)

$ErrorActionPreference = 'Stop'
$taskName = 'NetMonitor'
$progDir = Join-Path $env:ProgramFiles 'NetMonitor'
$logDir = Join-Path $env:ProgramData 'NetMonitor'
$target = Join-Path $progDir 'Start-NetMonitor.ps1'
$link = Join-Path ([Environment]::GetFolderPath('Desktop')) 'NetMonitor.url'

# Adminrechte pruefen
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host 'Abbruch: Bitte PowerShell ISE als Administrator starten.' -ForegroundColor Red
    return
}

# Laufende Aufgabe beenden und entfernen
$old = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($old) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "Alte Aufgabe '$taskName' entfernt." -ForegroundColor Yellow
}

if ($Uninstall) {
    if (Test-Path -LiteralPath $progDir) { Remove-Item -LiteralPath $progDir -Recurse -Force }
    if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link -Force }
    if ($RemoveRules) {
        Get-NetFirewallRule -DisplayName 'NetMon-*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        Write-Host 'Firewall-Regeln NetMon-* geloescht.' -ForegroundColor Yellow
    }
    Write-Host "NetMonitor deinstalliert. Protokolle bleiben in $logDir." -ForegroundColor Green
    return
}

# Quelldatei pruefen
$source = Join-Path $PSScriptRoot 'Start-NetMonitor.ps1'
if ([string]::IsNullOrEmpty($PSScriptRoot) -or -not (Test-Path -LiteralPath $source)) {
    Write-Host 'Abbruch: Start-NetMonitor.ps1 nicht gefunden. Skript bitte als Datei aus dem Ordner netmonitor starten.' -ForegroundColor Red
    return
}

# Port pruefen (darf nicht belegt sein)
$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "Abbruch: Port $Port ist belegt (Prozess-ID $($busy[0].OwningProcess)). Laeuft der NetMonitor noch in der ISE?" -ForegroundColor Red
    return
}

# Programm- und Protokollordner anlegen, Skript kopieren
foreach ($d in @($progDir, $logDir)) { if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d | Out-Null } }
Copy-Item -LiteralPath $source -Destination $target -Force
Write-Host "Skript kopiert nach $target" -ForegroundColor Green

# Geplante Aufgabe anlegen
$arg = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -Port {1} -NoBrowser -LogDir "{2}"' -f $target, $Port, $logDir
if ($NoGeo) { $arg += ' -NoGeo' }
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName $taskName -Description 'NetMonitor (Seelinger.IT): Verbindungen live im Browser unter http://127.0.0.1' -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $taskName
Write-Host "Aufgabe '$taskName' angelegt und gestartet." -ForegroundColor Green

# Desktop-Verknuepfung
Set-Content -LiteralPath $link -Value @('[InternetShortcut]', "URL=http://127.0.0.1:$Port/") -Encoding ASCII
Write-Host "Verknuepfung: $link" -ForegroundColor Green

# Funktionstest (bis 30 Sekunden warten)
$ok = $false
for ($i = 0; $i -lt 15 -and -not $ok; $i++) {
    Start-Sleep -Seconds 2
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 5
        if ($r.StatusCode -eq 200) { $ok = $true }
    }
    catch { }
}
if ($ok) { Write-Host "Test OK: http://127.0.0.1:$Port/ antwortet." -ForegroundColor Green }
else { Write-Host "Test FEHLGESCHLAGEN: keine Antwort auf Port $Port. Aufgabenstatus: $((Get-ScheduledTask -TaskName $taskName).State)" -ForegroundColor Red }
