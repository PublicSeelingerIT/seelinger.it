#Requires -Version 5.0

<#
    .SYNOPSIS
        Erzeugt aus Show-ChocoDashboard.ps1 und packages.json die veroeffentlichbare Einzeldatei
        software-dashboard.ps1 und - optional - eine einzelne software-dashboard.exe.

    .DESCRIPTION
        Der Paketkatalog wird frisch aus scripts/packages.json in eine Kopie des Skripts eingesetzt.
        Das Ergebnis ist release/software-dashboard.ps1: eine einzelne PS1-Datei ohne Begleitdateien,
        die sich direkt veroeffentlichen laesst. Gepflegt wird weiterhin nur die JSON-Datei.

        Ohne -NurPS1 wird aus dieser Datei zusaetzlich mit PS2EXE eine eigenstaendige Windows-
        Anwendung gebaut. Die EXE fordert beim Start Administratorrechte an (eingebettetes
        Manifest), laeuft im STA-Modus und zeigt kein Konsolenfenster.

        Eingabe: Alle Parameter sind Optional (siehe .PARAMETER).

        Ablauf in Kurzfassung:
        - Pruefung: Umgebung, benoetigte Dateien, Katalog (gueltiges JSON)
        - Durchfuehrung: Katalog einbetten, release/software-dashboard.ps1 schreiben, ggf. EXE bauen
        - Ergebnis: Pfad, Groesse und SHA-256 der erzeugten Dateien

        Der PS1-Teil laeuft auch unter pwsh und Linux. Der EXE-Teil nur unter Windows mit
        Windows PowerShell 5.1 - PS2EXE benoetigt den .NET-Framework-Compiler.

    .NOTES
        Autor: Torsten Seelinger - seelinger.it

    .PARAMETER NurPS1
        [sr-en] Optional. Only write release/software-dashboard.ps1, do not build an executable.
        [sr-de] Optional. Schreibt nur release/software-dashboard.ps1, baut keine EXE.

    .PARAMETER OutputPath
        [sr-en] Optional. Path of the executable to create. Default: software-dashboard.exe next to this script.
        [sr-de] Optional. Pfad der zu erzeugenden EXE. Standard: software-dashboard.exe neben diesem Skript.

    .PARAMETER FuerWebseite
        [sr-en] Optional. Also copy the PS1 to seelinger.it/public/software/ for the download page.
        [sr-de] Optional. Kopiert die PS1 zusaetzlich nach seelinger.it/public/software/ fuer die Download-Seite.

    .PARAMETER SkipModuleInstall
        [sr-en] Optional. Do not install the ps2exe module automatically; fail if it is missing.
        [sr-de] Optional. Installiert das Modul ps2exe nicht automatisch, sondern bricht ab wenn es fehlt.
#>
# Ersteller Torsten Seelinger und Co.
# Datum 13.12.2026
# Version 1.2

param(
    [switch]$NurPS1,
    [string]$OutputPath,
    [switch]$FuerWebseite,
    [switch]$SkipModuleInstall
)

$ErrorActionPreference = 'Stop'

# Pfade ohne feste Backslashes zusammensetzen, damit der PS1-Teil auch unter pwsh/Linux laeuft.
$hier       = $PSScriptRoot
$projekt    = Split-Path -Parent $hier
$skriptPfad = Join-Path (Join-Path $projekt 'scripts') 'Show-ChocoDashboard.ps1'
$jsonPfad   = Join-Path (Join-Path $projekt 'scripts') 'packages.json'
$iconPfad   = Join-Path $hier 'dashboard.ico'
$releaseDir = Join-Path $projekt 'release'
$ps1Ziel    = Join-Path $releaseDir 'software-dashboard.ps1'
if ([string]::IsNullOrWhiteSpace($OutputPath)) { $OutputPath = Join-Path $hier 'software-dashboard.exe' }

$pflicht = @($skriptPfad, $jsonPfad)
if (-not $NurPS1) { $pflicht += $iconPfad }
foreach ($pfad in $pflicht) {
    if (-not (Test-Path -LiteralPath $pfad)) { throw "[FEHLER] Datei fehlt: $pfad" }
}

Write-Host '[1/4] Umgebung pruefen ...' -ForegroundColor Cyan
if (-not $NurPS1 -and $PSVersionTable.PSEdition -eq 'Core') {
    throw '[FEHLER] Fuer die EXE bitte Windows PowerShell 5.1 verwenden (powershell.exe), nicht pwsh. Nur die PS1: -NurPS1.'
}

Write-Host '[2/4] Paketkatalog einbetten ...' -ForegroundColor Cyan
$json = (Get-Content -LiteralPath $jsonPfad -Raw -Encoding UTF8).TrimEnd()

# Sicherheitsnetz: kaputte JSON gar nicht erst einbauen
$null = $json | ConvertFrom-Json

# Ein "'@" am Zeilenanfang wuerde den Here-String im Skript vorzeitig beenden.
if ($json -match "(?m)^'@") { throw '[FEHLER] packages.json enthaelt eine Zeile die mit ''@ beginnt.' }

$quelle = Get-Content -LiteralPath $skriptPfad -Raw -Encoding UTF8
$muster = "(?s)(# KATALOG-ANFANG\r?\n\`$StandardKatalog = @'\r?\n).*?(\r?\n'@\r?\n# KATALOG-ENDE)"
if ($quelle -notmatch $muster) { throw '[FEHLER] Katalog-Marker im Skript nicht gefunden.' }
$quelle = [regex]::Replace($quelle, $muster, { param($t) $t.Groups[1].Value + $json + $t.Groups[2].Value })

# Versionsnummer aus dem Skriptkopf (# Version x.y) fuer die EXE-Dateieigenschaften
$version = '1.0.0.0'
if ($quelle -match '(?m)^# Version (\d+)\.(\d+)') { $version = '{0}.{1}.0.0' -f $Matches[1], $Matches[2] }

$anzahl = ($json | ConvertFrom-Json).packages.Count
Write-Host ("      {0} Pakete eingebettet, Version {1}" -f $anzahl, $version)

Write-Host '[3/4] release/software-dashboard.ps1 schreiben ...' -ForegroundColor Cyan
if (-not (Test-Path -LiteralPath $releaseDir)) { $null = New-Item -Path $releaseDir -ItemType Directory -Force }
# UTF-8 mit BOM, damit Windows PowerShell 5.1 die Umlaute in der Oberflaeche richtig liest.
[System.IO.File]::WriteAllText($ps1Ziel, $quelle, (New-Object System.Text.UTF8Encoding($true)))

if ($FuerWebseite) {
    $webDir = Join-Path (Join-Path (Join-Path (Split-Path -Parent $projekt) 'seelinger.it') 'public') 'software'
    if (-not (Test-Path -LiteralPath $webDir)) { throw "[FEHLER] Zielordner fuer die Webseite fehlt: $webDir" }
    Copy-Item -LiteralPath $ps1Ziel -Destination (Join-Path $webDir 'software-dashboard.ps1') -Force
    Write-Host ("      Kopie fuer die Webseite: {0}" -f (Join-Path $webDir 'software-dashboard.ps1'))
}

if (-not $NurPS1) {
    Write-Host '[4/4] EXE erzeugen (PS2EXE) ...' -ForegroundColor Cyan
    if (-not (Get-Module -ListAvailable -Name 'ps2exe')) {
        if ($SkipModuleInstall) { throw '[FEHLER] Modul ps2exe fehlt und -SkipModuleInstall ist gesetzt.' }
        Write-Host '      Modul ps2exe wird installiert (Scope CurrentUser) ...'
        Install-Module -Name 'ps2exe' -Scope CurrentUser -Force -AllowClobber
    }
    Import-Module -Name 'ps2exe' -Force

    Invoke-PS2EXE -InputFile $ps1Ziel -OutputFile $OutputPath `
        -iconFile   $iconPfad `
        -title      'Seelinger.IT - Software- & Update-Dashboard' `
        -description 'Chocolatey, Windows-Updates und Microsoft Store' `
        -company    'seelinger.it' `
        -product    'Seelinger.IT - Software- & Update-Dashboard' `
        -copyright  'Torsten Seelinger' `
        -version    $version `
        -noConsole -requireAdmin -STA
    if (-not (Test-Path -LiteralPath $OutputPath)) { throw '[FEHLER] Es wurde keine EXE erzeugt.' }
}
else {
    Write-Host '[4/4] EXE-Bau uebersprungen (-NurPS1).' -ForegroundColor Cyan
}

Write-Host ''
foreach ($datei in @($ps1Ziel, $(if (-not $NurPS1) { $OutputPath }))) {
    if ($datei -and (Test-Path -LiteralPath $datei)) {
        $info = Get-Item -LiteralPath $datei
        $hash = (Get-FileHash -LiteralPath $datei -Algorithm SHA256).Hash
        Write-Host ('[OK] {0} ({1:N0} KB)' -f $info.FullName, ($info.Length / 1KB)) -ForegroundColor Green
        Write-Host ('     SHA-256: {0}' -f $hash)
    }
}
if (-not $NurPS1) { Write-Host '     Doppelklick auf die EXE startet das Dashboard, die UAC-Abfrage kommt automatisch.' }
Write-Host '     Liegt eine packages.json neben der Datei, hat diese Vorrang vor dem eingebetteten Katalog.'

# Beschreibung: Erzeugt release/software-dashboard.ps1 (Skript mit eingebettetem Katalog) und optional per PS2EXE
# eine einzelne software-dashboard.exe. Mit -NurPS1 laeuft der Build auch ohne Windows.
# Ersteller Torsten Seelinger und Co. | Datum 13.12.2026 | Version 1.2
