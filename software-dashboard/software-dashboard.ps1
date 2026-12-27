#Requires -Version 5.0

<#
    .SYNOPSIS
        Seelinger.IT - Software- & Update-Dashboard: grafische Auswahl und Installation von Software ueber Chocolatey,
        Windows-Updates und den Microsoft Store.

    .DESCRIPTION
        Oeffnet ein WPF-Fenster, in dem Software-Pakete aus einem Katalog (packages.json)
        ausgewaehlt und in einem Durchgang ueber Chocolatey installiert werden.

        Funktionen:
        - Bundles (z.B. "Standard", "Admin-Tools") setzen mehrere Haken auf einen Klick.
        - Volltextsuche ueber Name, Paket-ID und Beschreibung; zusaetzlich Filter nach Kategorie
          und Umschalter "nur Ausgewaehlte anzeigen".
        - Anhaken per Mausklick auf die Checkbox ODER per Leertaste auf dem markierten Eintrag.
        - Installation laeuft in einem Hintergrund-Runspace, das Fenster bleibt bedienbar und
          zeigt die Chocolatey-Ausgabe live im Log-Tab.
        - Update-Bereich: "choco outdated" auflisten und "choco upgrade all" starten.
        - Windows-Updates: fehlende Windows-Updates suchen und installieren (Windows Update Agent,
          kein Zusatzmodul noetig; nutzt die am Rechner eingestellte Quelle, z.B. WSUS). Es wird nie
          automatisch neu gestartet.
        - winget & Store: Apps aus dem winget-Community-Katalog (Quelle winget) und dem Microsoft Store
          (Quelle msstore) suchen, installieren, aktualisieren und deinstallieren ueber winget. Voraussetzung: winget (Windows 10 ab 1809 bzw. Windows 11); fehlt es, ist der
          Reiter gesperrt.
        - Software-Suche: die Online-Suche im Reiter Chocolatey fragt Chocolatey, winget und den Microsoft Store
          gleichzeitig ab; die Treffer stehen in einer Liste mit Spalte Quelle und werden je nach Quelle
          ueber Chocolatey bzw. winget installiert.
        - Ergebnis-Tab mit Status, Exitcode und Dauer je Paket; alles zusaetzlich in einer Logdatei.

        Das Skript laeuft LOKAL auf einem Windows-Rechner (nicht in ScriptRunner) und benoetigt
        Administratorrechte sowie ein STA-Apartment (siehe Start-ChocoDashboard.cmd).

        Eingabe: Alle Parameter sind Optional (siehe .PARAMETER); eine Eingabemaske gibt es nicht,
        die Bedienung erfolgt im Fenster.

        Ablauf in Kurzfassung:
        - Pruefung: STA, Administratorrechte, Paketkatalog, Chocolatey
        - Durchfuehrung: Auswahl im Fenster, Ausfuehrung im Hintergrund (Chocolatey bzw. Windows Update Agent)
        - Ergebnis: Ergebnis-Reiter (Status, Exitcode, Dauer) und Logdatei

    .NOTES
        Autor: Torsten Seelinger - seelinger.it
        Getestet werden muss auf einem Windows-Rechner mit Windows PowerShell 5.1.
        Datei ist UTF-8 MIT BOM gespeichert - beim Bearbeiten so belassen, sonst werden
        Umlaute in der Oberflaeche zerstoert.

    .PARAMETER CatalogPath
        [sr-en] Path to the package catalog (packages.json). Default: packages.json next to this script.
        [sr-de] Pfad zum Paketkatalog (packages.json). Standard: packages.json neben diesem Skript.

    .PARAMETER LogDirectory
        [sr-en] Directory for the run log files. Default: %ProgramData%\ChocoDashboard\Logs
        [sr-de] Verzeichnis fuer die Logdateien. Standard: %ProgramData%\ChocoDashboard\Logs

    .PARAMETER DryRun
        [sr-en] Only log the choco command lines, do not execute them. For testing the selection logic.
        [sr-de] Protokolliert die choco-Kommandozeilen, fuehrt sie aber NICHT aus. Zum Testen der Auswahl.

    .PARAMETER Hell
        [sr-en] Force the light design and ignore the saved dark mode setting (fallback if the dark mode misbehaves).
        [sr-de] Startet im hellen Design und ignoriert die gespeicherte Dunkelmodus-Einstellung (Notausgang, falls der Dunkelmodus Probleme macht).

    .PARAMETER SkipAdminCheck
        [sr-en] Skip the administrator check (installations will most likely fail). For UI testing only.
        [sr-de] Ueberspringt die Adminrechte-Pruefung (Installationen scheitern dann meist). Nur fuer UI-Tests.
#>
# Ersteller Torsten Seelinger und Co.
# Datum 13.12.2026
# Version 3.8

param(
    [string]$CatalogPath,
    [string]$LogDirectory  = (Join-Path -Path $env:ProgramData -ChildPath 'ChocoDashboard\Logs'),
    [switch]$DryRun,
    [switch]$Hell,
    [switch]$SkipAdminCheck
)

$ErrorActionPreference = 'Stop'

# Zwischen den Markern steht der Inhalt von packages.json. Das Build-Skript setzt ihn
# beim Erzeugen der exe bzw. der Release-PS1 frisch aus der JSON-Datei ein - gepflegt wird also weiterhin
# ausschliesslich scripts/packages.json.
# KATALOG-ANFANG
$StandardKatalog = @'
{
  "schemaVersion": 1,
  "bundles": [
    {
      "id": "standard",
      "name": "Standard",
      "description": "Basis-Software fuer jeden Arbeitsplatz: PDF, Packer, Office, Backup",
      "packages": ["foxitreader", "7zip", "libreoffice-fresh", "veeam-agent"]
    },
    {
      "id": "admin",
      "name": "Admin-Tools",
      "description": "Werkzeuge fuer Administration und Netzwerk",
      "packages": ["putty", "winscp", "filezilla", "wireshark"]
    }
  ],
  "packages": [
    { "id": "googlechrome",                   "name": "Google Chrome",             "category": "Browser",     "description": "Webbrowser von Google", "args": "--ignore-checksums" },
    { "id": "firefox",                        "name": "Mozilla Firefox",           "category": "Browser",     "description": "Webbrowser von Mozilla" },

    { "id": "foxitreader",                    "name": "Foxit PDF Reader",          "category": "Office",      "description": "PDF-Reader" },
    { "id": "libreoffice-fresh",              "name": "LibreOffice",               "category": "Office",      "description": "Office-Suite (Writer, Calc, Impress)" },
    { "id": "thunderbird",                    "name": "Mozilla Thunderbird",       "category": "Office",      "description": "Mail-Client" },
    { "id": "zoom",                           "name": "Zoom",                      "category": "Office",      "description": "Videokonferenz" },
    { "id": "drawio",                         "name": "draw.io",                   "category": "Office",      "description": "Diagramme und Netzplaene" },

    { "id": "7zip",                           "name": "7-Zip",                     "category": "Werkzeuge",   "description": "Packer fuer ZIP, 7z, RAR" },
    { "id": "notepadplusplus",                "name": "Notepad++",                 "category": "Werkzeuge",   "description": "Texteditor mit Syntax-Highlighting" },
    { "id": "sublimetext4",                   "name": "Sublime Text 4",            "category": "Werkzeuge",   "description": "Texteditor" },
    { "id": "deskpins",                       "name": "DeskPins",                  "category": "Werkzeuge",   "description": "Fenster im Vordergrund halten" },
    { "id": "rufus",                          "name": "Rufus",                     "category": "Werkzeuge",   "description": "Bootfaehige USB-Sticks erstellen" },
    { "id": "balabolka",                      "name": "Balabolka",                 "category": "Werkzeuge",   "description": "Text-to-Speech" },

    { "id": "putty",                          "name": "PuTTY",                     "category": "Netzwerk",    "description": "SSH- und Telnet-Client" },
    { "id": "winscp",                         "name": "WinSCP",                    "category": "Netzwerk",    "description": "SFTP- und SCP-Client" },
    { "id": "filezilla",                      "name": "FileZilla Client",          "category": "Netzwerk",    "description": "FTP-Client" },
    { "id": "filezilla.server",               "name": "FileZilla Server",          "category": "Netzwerk",    "description": "FTP-Server" },
    { "id": "wireshark",                      "name": "Wireshark",                 "category": "Netzwerk",    "description": "Netzwerk-Analyse (Paket-Mitschnitt)" },
    { "id": "nmap",                           "name": "Nmap",                      "category": "Netzwerk",    "description": "Portscanner und Netzwerk-Discovery" },
    { "id": "tftpd32",                        "name": "Tftpd32",                   "category": "Netzwerk",    "description": "TFTP-, DHCP- und Syslog-Server" },

    { "id": "teamviewer",                     "name": "TeamViewer",                "category": "Remote",      "description": "Fernwartung" },
    { "id": "rdmfree",                        "name": "Remote Desktop Manager Free","category": "Remote",     "description": "Verwaltung von RDP- und SSH-Verbindungen" },
    { "id": "citrix-workspace",               "name": "Citrix Workspace App",      "category": "Remote",      "description": "Citrix-Client (Nachfolger des Receiver)" },
    { "id": "vmrc",                           "name": "VMware Remote Console",     "category": "Remote",      "description": "Konsolenzugriff auf VMware-VMs" },

    { "id": "veeam-agent",                    "name": "Veeam Agent for Windows",   "category": "Backup",      "description": "Backup-Agent" },

    { "id": "powershell-core",                "name": "PowerShell 7",              "category": "Entwicklung", "description": "PowerShell Core (pwsh)" },
    { "id": "visualstudio2022community",      "name": "Visual Studio 2022 Community","category": "Entwicklung","description": "IDE - Achtung, mehrere GB Download" },
    { "id": "sql-server-management-studio",   "name": "SQL Server Management Studio","category": "Entwicklung","description": "SSMS" },
    { "id": "ms-reportviewer2015",            "name": "MS Report Viewer 2015",     "category": "Entwicklung", "description": "Report-Viewer-Laufzeit" },
    { "id": "logparserstudio",                "name": "Log Parser Studio",         "category": "Entwicklung", "description": "GUI fuer Microsoft Log Parser" },

    { "id": "az.powershell",                  "name": "Azure PowerShell (Az)",     "category": "Cloud",       "description": "Az-Module fuer Azure" },
    { "id": "microsoftazurestorageexplorer",  "name": "Azure Storage Explorer",    "category": "Cloud",       "description": "GUI fuer Azure Storage" }
  ]
}
'@
# KATALOG-ENDE

# $PSScriptRoot ist leer, wenn das Skript in eine Konsole kopiert wird - und ebenso in
# einer per PS2EXE erzeugten exe. Dann hilft der Pfad der laufenden Assembly.
function Get-EigenerOrdner {
    if ($PSScriptRoot) { return $PSScriptRoot }
    try {
        $assembly = [System.Reflection.Assembly]::GetEntryAssembly()
        if ($null -ne $assembly -and -not [string]::IsNullOrWhiteSpace($assembly.Location)) {
            return (Split-Path -Parent $assembly.Location)
        }
    }
    catch { }
    return (Get-Location).Path
}

# Reihenfolge: ausdruecklich angegeben > neben der exe/dem Skript > ProgramData.
# Fehlt die Datei in ProgramData, wird sie aus dem eingebetteten Katalog erzeugt.
function Get-Katalogpfad {
    param([string]$Vorgabe)

    if (-not [string]::IsNullOrWhiteSpace($Vorgabe)) { return $Vorgabe }

    $daneben = Join-Path -Path (Get-EigenerOrdner) -ChildPath 'packages.json'
    if (Test-Path -LiteralPath $daneben) { return $daneben }

    $ablage   = Join-Path -Path $env:ProgramData -ChildPath 'ChocoDashboard'
    $inAblage = Join-Path -Path $ablage -ChildPath 'packages.json'
    if (-not (Test-Path -LiteralPath $inAblage)) {
        if (-not (Test-Path -LiteralPath $ablage)) { $null = New-Item -Path $ablage -ItemType Directory -Force }
        Set-Content -LiteralPath $inAblage -Value $StandardKatalog -Encoding UTF8
    }
    return $inAblage
}

$CatalogPath = Get-Katalogpfad -Vorgabe $CatalogPath

# ---------------------------------------------------------------------------
# 1. Startpruefungen
# ---------------------------------------------------------------------------

# WPF benoetigt ein STA-Apartment. powershell.exe (5.1) und die ISE sind STA,
# pwsh.exe ist es nicht zwingend -> deshalb der .cmd-Starter.
if ([System.Threading.Thread]::CurrentThread.GetApartmentState() -ne 'STA') {
    # In der exe (-noConsole) gibt es kein Konsolenfenster - dann per Dialog melden.
    try {
        Add-Type -AssemblyName PresentationFramework -ErrorAction Stop
        $staText = 'Dieses Programm benoetigt ein STA-Apartment (WPF).' + [Environment]::NewLine +
                   [Environment]::NewLine + 'Bitte ueber Start-ChocoDashboard.cmd starten,' +
                   [Environment]::NewLine + 'oder mit: powershell.exe -STA -ExecutionPolicy Bypass -File <Skript>'
        $null = [System.Windows.MessageBox]::Show($staText, 'Chocolatey Dashboard', 'OK', 'Error')
        return
    }
    catch { }
    Write-Host ''
    Write-Host '[FEHLER] Dieses Skript benoetigt ein STA-Apartment (WPF).' -ForegroundColor Red
    Write-Host 'Bitte so starten:' -ForegroundColor Yellow
    Write-Host ("  powershell.exe -STA -ExecutionPolicy Bypass -File ""{0}""" -f $PSCommandPath) -ForegroundColor Yellow
    Write-Host 'Oder einfach Start-ChocoDashboard.cmd doppelklicken.' -ForegroundColor Yellow
    Write-Host ''
    return
}

Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
Add-Type -AssemblyName System.Xaml

function Show-Hinweis {
    param(
        [Parameter(Mandatory = $true)][string]$Text,
        [string]$Titel = 'Chocolatey Dashboard',
        [string]$Symbol = 'Information'
    )
    $null = [System.Windows.MessageBox]::Show($Text, $Titel, 'OK', $Symbol)
}

# Administratorrechte
$istAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $istAdmin -and -not $SkipAdminCheck) {
    $frage = [System.Windows.MessageBox]::Show(
        "Das Dashboard laeuft ohne Administratorrechte - Chocolatey kann so nichts installieren.`n`n" +
        'Jetzt als Administrator neu starten?',
        'Chocolatey Dashboard', 'YesNo', 'Warning')

    if ($frage -eq 'Yes') {
        $neuStart = @('-STA', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $PSCommandPath),
                      '-CatalogPath', ('"{0}"' -f $CatalogPath), '-LogDirectory', ('"{0}"' -f $LogDirectory))
        if ($DryRun) { $neuStart += '-DryRun' }
        try {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $neuStart
        }
        catch {
            Show-Hinweis -Text ("Neustart als Administrator abgebrochen oder fehlgeschlagen:`n{0}" -f $_.Exception.Message) -Symbol 'Error'
        }
        return
    }
}

# Katalog laden
if (-not (Test-Path -LiteralPath $CatalogPath)) {
    Show-Hinweis -Text ("Paketkatalog nicht gefunden:`n{0}" -f $CatalogPath) -Symbol 'Error'
    return
}
try {
    $katalog = Get-Content -LiteralPath $CatalogPath -Raw -Encoding UTF8 | ConvertFrom-Json
}
catch {
    Show-Hinweis -Text ("Paketkatalog ist kein gueltiges JSON:`n{0}`n`n{1}" -f $CatalogPath, $_.Exception.Message) -Symbol 'Error'
    return
}
if (-not $katalog.packages -or $katalog.packages.Count -eq 0) {
    Show-Hinweis -Text ("Der Paketkatalog enthaelt keine Pakete:`n{0}" -f $CatalogPath) -Symbol 'Error'
    return
}

# Chocolatey vorhanden?
$chocoCmd = Get-Command -Name 'choco.exe' -ErrorAction SilentlyContinue
$chocoDa  = $null -ne $chocoCmd
# winget wird fuer den Microsoft-Store-Reiter gebraucht
$script:WingetDa = $null -ne (Get-Command -Name 'winget.exe' -ErrorAction SilentlyContinue)
$chocoVersion = ''
if ($chocoDa) {
    try { $chocoVersion = (& choco.exe --version 2>&1 | Select-Object -First 1).ToString().Trim() }
    catch { $chocoVersion = 'unbekannt' }
}
# Hauptversion merken: ab Chocolatey 2.x listet "choco list" lokal,
# aeltere Staende brauchen dafuer zusaetzlich --local-only.
$script:ChocoHauptversion = 2
if ($chocoVersion -match '^(\d+)\.') { $script:ChocoHauptversion = [int]$Matches[1] }

# Logdatei vorbereiten
if (-not (Test-Path -LiteralPath $LogDirectory)) {
    $null = New-Item -Path $LogDirectory -ItemType Directory -Force
}
$script:LogDatei = Join-Path -Path $LogDirectory -ChildPath ("ChocoDashboard_{0}.log" -f (Get-Date -Format 'yyyyMMdd_HHmmss'))

function Write-Log {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Zeile)
    Add-Content -LiteralPath $script:LogDatei -Value $Zeile -Encoding UTF8
}

Write-Log ('=' * 78)
Write-Log ("Seelinger.IT - Software- & Update-Dashboard  -  Start {0}" -f (Get-Date -Format 'dd.MM.yyyy HH:mm:ss'))
Write-Log ("Rechner    : {0}" -f $env:COMPUTERNAME)
Write-Log ("Benutzer   : {0}\{1}" -f $env:USERDOMAIN, $env:USERNAME)
Write-Log ("Admin      : {0}" -f $istAdmin)
Write-Log ("Chocolatey : {0}" -f $(if ($chocoDa) { $chocoVersion } else { 'NICHT installiert' }))
Write-Log ("winget     : {0}" -f $(if ($script:WingetDa) { 'vorhanden' } else { 'NICHT gefunden' }))
Write-Log ("Katalog    : {0}" -f $CatalogPath)
Write-Log ("DryRun     : {0}" -f [bool]$DryRun)
Write-Log ('=' * 78)

# ---------------------------------------------------------------------------
# 2. Datenmodell
#    PSCustomObject meldet kein PropertyChanged - Bundle-Buttons wuerden die
#    Haken dann nicht sichtbar setzen. Deshalb echte Klassen per Add-Type.
# ---------------------------------------------------------------------------

if (-not ('ChocoDashboard.PackageItem' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;

namespace ChocoDashboard
{
    public class PackageItem : INotifyPropertyChanged
    {
        private bool _isSelected;
        private bool _istInstalliert;

        public string Id { get; set; }
        public string Name { get; set; }
        public string Category { get; set; }
        public string Description { get; set; }
        public string Args { get; set; }
        public string Version { get; set; }
        public bool   IstOnline { get; set; }
        // Sortierung der Online-Treffer: 0 genauer Treffer, 1 beginnt mit dem Begriff, 2 enthaelt ihn, 3 sonst
        public int    Relevanz { get; set; }
        public string InstallierteVersion { get; set; }
        private string _quelle;
        // Herkunft des Eintrags: Chocolatey (Standard) oder Microsoft Store
        public string Quelle
        {
            get { return string.IsNullOrEmpty(_quelle) ? "Chocolatey" : _quelle; }
            set { _quelle = value; }
        }
        public bool   IstZusatz { get; set; }

        public bool IstInstalliert
        {
            get { return _istInstalliert; }
            set
            {
                if (_istInstalliert != value)
                {
                    _istInstalliert = value;
                    OnChanged("IstInstalliert");
                    OnChanged("StatusText");
                }
            }
        }

        public string StatusText
        {
            get { return _istInstalliert ? ("installiert " + InstallierteVersion) : ""; }
        }

        public bool IsSelected
        {
            get { return _isSelected; }
            set
            {
                if (_isSelected != value)
                {
                    _isSelected = value;
                    OnChanged("IsSelected");
                }
            }
        }

        public event PropertyChangedEventHandler PropertyChanged;

        private void OnChanged(string name)
        {
            PropertyChangedEventHandler handler = PropertyChanged;
            if (handler != null) { handler(this, new PropertyChangedEventArgs(name)); }
        }
    }

    public class ResultItem
    {
        public string Paket { get; set; }
        public string Status { get; set; }
        public string Exitcode { get; set; }
        public string Dauer { get; set; }
        public string Hinweis { get; set; }
    }

    public class UpdateItem : INotifyPropertyChanged
    {
        private bool _isSelected;

        public string Id { get; set; }
        public string Name { get; set; }
        public string Installiert { get; set; }
        public string Verfuegbar { get; set; }
        public string Zustand { get; set; }
        public string Hinweis { get; set; }
        public bool   IstWaehlbar { get; set; }
        public bool   IstZusatz { get; set; }
        public int    Reihenfolge { get; set; }

        public bool IsSelected
        {
            get { return _isSelected; }
            set
            {
                if (_isSelected != value)
                {
                    _isSelected = value;
                    OnChanged("IsSelected");
                }
            }
        }

        public event PropertyChangedEventHandler PropertyChanged;

        private void OnChanged(string name)
        {
            PropertyChangedEventHandler handler = PropertyChanged;
            if (handler != null) { handler(this, new PropertyChangedEventArgs(name)); }
        }
    }

    public class InstalledItem
    {
        public string Id { get; set; }
        public string Version { get; set; }
        public bool   IstZusatz { get; set; }
    }

    public class WinUpdateItem : INotifyPropertyChanged
    {
        private bool _isSelected;

        public string UpdateId { get; set; }
        public string Kb { get; set; }
        public string Titel { get; set; }
        public string Kategorie { get; set; }
        public string Groesse { get; set; }
        public string Neustart { get; set; }
        public string Gruppe { get; set; }
        public bool   IstFunktionsupdate { get; set; }

        public bool IsSelected
        {
            get { return _isSelected; }
            set
            {
                if (_isSelected != value)
                {
                    _isSelected = value;
                    OnChanged("IsSelected");
                }
            }
        }

        public event PropertyChangedEventHandler PropertyChanged;

        private void OnChanged(string name)
        {
            PropertyChangedEventHandler handler = PropertyChanged;
            if (handler != null) { handler(this, new PropertyChangedEventArgs(name)); }
        }
    }

    public class StoreItem : INotifyPropertyChanged
    {
        private bool _isSelected;

        public string Id { get; set; }
        public string Name { get; set; }
        public string Version { get; set; }
        public string Verfuegbar { get; set; }
        public string Zustand { get; set; }
        public int    Reihenfolge { get; set; }
        private string _quelle;
        // Herkunft: Microsoft Store (Standard) oder winget
        public string Quelle
        {
            get { return string.IsNullOrEmpty(_quelle) ? "Microsoft Store" : _quelle; }
            set { _quelle = value; }
        }

        public bool IsSelected
        {
            get { return _isSelected; }
            set
            {
                if (_isSelected != value)
                {
                    _isSelected = value;
                    OnChanged("IsSelected");
                }
            }
        }

        public event PropertyChangedEventHandler PropertyChanged;

        private void OnChanged(string name)
        {
            PropertyChangedEventHandler handler = PropertyChanged;
            if (handler != null) { handler(this, new PropertyChangedEventArgs(name)); }
        }
    }
}
'@
}

$script:Items = New-Object 'System.Collections.ObjectModel.ObservableCollection[object]'
foreach ($p in @($katalog.packages)) {
    $item = New-Object ChocoDashboard.PackageItem
    $item.Id          = [string]$p.id
    $item.Name        = [string]$p.name
    $item.Category    = [string]$p.category
    $item.Description = [string]$p.description
    $item.Args        = $(if ($p.PSObject.Properties.Name -contains 'args') { [string]$p.args } else { '' })
    $script:Items.Add($item)
}

$script:Ergebnisse      = New-Object 'System.Collections.ObjectModel.ObservableCollection[object]'
$script:Updates         = New-Object 'System.Collections.ObjectModel.ObservableCollection[object]'
$script:UpdatesGeprueft = $false
$script:WuUpdates        = New-Object 'System.Collections.ObjectModel.ObservableCollection[object]'
$script:WuGeprueft      = $false
$script:WuSchritte      = 0
$script:StoreUpdates     = New-Object 'System.Collections.ObjectModel.ObservableCollection[object]'
$script:StoreGeprueft   = $false
$script:StoreSchritte   = 0
$script:OnlineSeite     = 0
$script:OnlineBegriff   = ''
$script:KatalogGeaendert = $false
$script:Modus            = ''      # '' | 'Install' | 'Deinstall'
$script:ModusLaeuft      = $false  # Wiedereintritts-Schutz beim programmgesteuerten Abwaehlen
$script:ZusatzZeigen     = $false  # technische Zusatzpakete (.install/.portable/.extension)

# Ein Zusatzpaket ist ein technischer Ableger eines Hauptpakets - aber nur dann, wenn das
# Hauptpaket auch installiert ist. Sonst wuerde Software verschwinden, die es nur unter
# diesem Namen gibt. Laufzeiten (dotnet-*, webview2-runtime) fallen NICHT darunter.
#
# Als Text abgelegt, weil Hintergrundjobs in einem eigenen Runspace laufen: Funktionen des
# Hauptskripts sind dort nicht bekannt, ein String laesst sich dagegen uebergeben.
$script:HilfsFunktionen = @'
function Test-Zusatzpaket {
    param(
        [Parameter(Mandatory = $true)][string]$Id,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$AlleIds
    )
    foreach ($endung in @('.install', '.portable', '.commandline', '.app', '.extension')) {
        if ($Id.ToLower().EndsWith($endung)) {
            $haupt = $Id.Substring(0, $Id.Length - $endung.Length)
            if ($AlleIds -contains $haupt) { return $true }
        }
    }
    return $false
}

# --- Windows Update: reine Hilfsfunktionen (ohne COM, daher ohne Windows testbar) ---
function Format-WuGroesse {
    param([double]$Bytes)
    if ($Bytes -le 0) { return '?' }
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N0} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}

# Funktionsupdates (neue Windows-Version) werden nie vorgewaehlt. Erkennung ueber die
# Kategorie "Upgrades" (Kategorienamen sind lokalisiert, die GUID nicht) und ersatzweise
# ueber den Titel.
function Test-WuFunktionsupdate {
    param([string]$Titel, [string[]]$KategorieIds)
    $upgrades = '3689bdc8-b205-4af4-8d4a-a63924c5e9d5'
    foreach ($id in @($KategorieIds)) {
        if ($id -and $id.ToLower() -eq $upgrades) { return $true }
    }
    return ($Titel -match '(?i)feature update to|funktionsupdate|windows 1[01], version')
}

# ResultCode des Windows Update Agent: 2 = Erfolg, 3 = Erfolg mit Fehlern, 4 = Fehler, 5 = Abbruch
function ConvertTo-WuErgebnis {
    param([int]$ResultCode, [int]$HResult, [bool]$Neustart)
    $hex = ('0x{0:X8}' -f $HResult)
    $status  = 'FEHLER'
    $hinweis = ("Unerwartetes Ergebnis {0} ({1})" -f $ResultCode, $hex)
    if ($ResultCode -eq 2) {
        $status  = 'OK'
        $hinweis = ''
    }
    elseif ($ResultCode -eq 3) {
        $status  = 'OK - mit Hinweis'
        $hinweis = ("Mit Fehlern abgeschlossen ({0})" -f $hex)
    }
    elseif ($ResultCode -eq 4) {
        $status  = 'FEHLER'
        $hinweis = ("Installation fehlgeschlagen ({0})" -f $hex)
    }
    elseif ($ResultCode -eq 5) {
        $status  = 'Abgebrochen'
        $hinweis = ("Vom Windows Update Agent abgebrochen ({0})" -f $hex)
    }
    if ($Neustart -and $ResultCode -in 2, 3) {
        $status  = 'OK - Neustart noetig'
        $hinweis = $(if ($hinweis) { $hinweis + ' - Neustart erforderlich' } else { 'Neustart erforderlich' })
    }
    return [PSCustomObject]@{ Status = $status; Hinweis = $hinweis }
}

# --- Microsoft Store (winget, Quelle msstore): reine Hilfsfunktionen, ohne winget testbar ---

# Store-/winget-Paket-IDs sind kurze Zeichenfolgen wie 9NBLGGH4NNS1 oder Vendor.App.
# Strikte Pruefung, bevor eine ID als Argument an winget geht.
function Test-StoreId {
    param([string]$Id)
    # Muss mit Buchstabe/Ziffer beginnen, sonst koennte winget die ID als Option lesen (z.B. "--source").
    return [bool]($Id -match '^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$')
}

function Test-StoreSuchbegriff {
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return $false }
    if ($Text.Length -gt 60) { return $false }
    return [bool]($Text -notmatch '[\x00-\x1F]')
}

# winget schreibt Fortschrittszeichen mit Wagenruecklauf in dieselbe Zeile - sichtbar bleibt
# der letzte Teil. Steuerzeichen werden entfernt.
function ConvertTo-StoreZeile {
    param([string]$Text)
    $teile = @($Text -split "`r" | Where-Object { $_ -ne '' })
    if ($teile.Count -eq 0) { return '' }
    $zeile = $teile[$teile.Count - 1]
    return (($zeile -replace '[\x00-\x08\x0B\x0C\x0E-\x1F]', '').TrimEnd())
}

# Spinner ("- \ | /"), Fortschrittsbalken und leere Zeilen gehoeren nicht ins Log.
function Test-StoreRauschen {
    param([string]$Zeile)
    $t = $Zeile.Trim()
    if ($t -eq '') { return $true }
    if ($t -match '^[\\|/-]$') { return $true }
    if ($t.Contains([string][char]0x2588) -or $t.Contains([string][char]0x2592)) { return $true }
    return $false
}

# Zerlegt die Tabellenausgabe von "winget search|list|upgrade" in Objekte. winget bietet dafuer keine
# JSON-Ausgabe. Die Spaltenanfaenge stammen aus der Kopfzeile (die Zeile ueber der Strichlinie) und
# sind damit unabhaengig von der Sprache. Alles, was keine gueltige ID in der zweiten Spalte hat
# (Fusszeilen wie "2 Aktualisierungen verfuegbar", Hinweise), wird verworfen.
function ConvertFrom-WingetTabelle {
    param([string[]]$Zeilen)

    $ergebnis = New-Object 'System.Collections.Generic.List[object]'
    $trenn = -1
    for ($i = 1; $i -lt $Zeilen.Count; $i++) {
        if ($Zeilen[$i] -match '^-{5,}\s*$') { $trenn = $i; break }
    }
    if ($trenn -lt 1) { return $ergebnis.ToArray() }

    $spalten = @()
    foreach ($m in [regex]::Matches($Zeilen[$trenn - 1], '\S+')) {
        $spalten += [PSCustomObject]@{ Name = $m.Value; Start = $m.Index }
    }
    if ($spalten.Count -lt 3) { return $ergebnis.ToArray() }

    for ($i = $trenn + 1; $i -lt $Zeilen.Count; $i++) {
        $z = $Zeilen[$i]
        if ([string]::IsNullOrWhiteSpace($z)) { continue }

        $feld = @{}
        for ($c = 0; $c -lt $spalten.Count; $c++) {
            $von = $spalten[$c].Start
            if ($von -ge $z.Length) { $feld[$c] = ''; continue }
            $bis = $z.Length
            if ($c + 1 -lt $spalten.Count) { $bis = [Math]::Min($spalten[$c + 1].Start, $z.Length) }
            $feld[$c] = $z.Substring($von, $bis - $von).Trim()
        }
        if (-not (Test-StoreId $feld[1])) { continue }

        $verfuegbar = ''
        for ($c = 3; $c -lt $spalten.Count; $c++) {
            if ($spalten[$c].Name -match '(?i)^(Available|Verf)') { $verfuegbar = $feld[$c] }
        }
        $ergebnis.Add([PSCustomObject]@{
            Name = $feld[0]; Id = $feld[1]; Version = $feld[2]; Verfuegbar = $verfuegbar })
    }
    return $ergebnis.ToArray()
}

# Exitcode von winget. 0 = Erfolg. 0x8A15002B = keine passende Aktualisierung (kein Fehler).
function ConvertTo-StoreErgebnis {
    param([int]$ExitCode, [string]$LetzteZeile)
    $hex = ('0x{0:X8}' -f $ExitCode)
    $status  = 'FEHLER'
    $hinweis = ("winget-Exitcode {0}" -f $hex)
    if ($LetzteZeile) { $hinweis = $hinweis + ' - ' + $LetzteZeile }
    if ($ExitCode -eq 0) {
        $status  = 'OK'
        $hinweis = ''
    }
    elseif (('{0:X8}' -f $ExitCode) -eq '8A15002B') {
        $status  = 'Uebersprungen'
        $hinweis = ("Keine passende Aktualisierung verfuegbar ({0})" -f $hex)
    }
    return [PSCustomObject]@{ Status = $status; Hinweis = $hinweis }
}

# Fuehrt winget aus und liefert Exitcode und letzte Ausgabezeile. Argumente als Feld, nie als Zeichenkette.
function Invoke-StoreWinget {
    param([string[]]$Argumente, [bool]$TrockenLauf, $AusgabeQueue)
    $letzte = New-Object 'System.Collections.Generic.List[string]'
    $code = 0
    if ($TrockenLauf) {
        $AusgabeQueue.Enqueue('[DRY-RUN] Kommando wurde NICHT ausgefuehrt.')
    }
    else {
        try {
            & winget.exe @Argumente 2>&1 | ForEach-Object {
                $t = ConvertTo-StoreZeile ($_.ToString())
                if (-not (Test-StoreRauschen $t)) { $AusgabeQueue.Enqueue($t); $letzte.Add($t) }
            }
            $code = $LASTEXITCODE
        }
        catch {
            $AusgabeQueue.Enqueue(("[FEHLER] {0}" -f $_.Exception.Message))
            $code = -1
        }
    }
    $letzteZeile = ''
    if ($letzte.Count -gt 0) { $letzteZeile = $letzte[$letzte.Count - 1] }
    return [PSCustomObject]@{ Code = $code; Letzte = $letzteZeile }
}
'@
Invoke-Expression -Command $script:HilfsFunktionen

# ---------------------------------------------------------------------------
# 3. Oberflaeche (XAML)
# ---------------------------------------------------------------------------

[xml]$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Seelinger.IT - Software- &amp; Update-Dashboard (Freeware)"
        Height="780" Width="1120" MinHeight="520" MinWidth="820"
        WindowStartupLocation="CenterScreen" Background="{DynamicResource BrFenster}">
  <Window.Resources>
    <SolidColorBrush x:Key="BrFenster"   Color="#F4F6F9"/>
    <SolidColorBrush x:Key="BrKarte"     Color="#FFFFFF"/>
    <SolidColorBrush x:Key="BrRand"      Color="#D8DEE7"/>
    <SolidColorBrush x:Key="BrText"      Color="#1A1A1A"/>
    <SolidColorBrush x:Key="BrGedaempft" Color="#555555"/>
    <SolidColorBrush x:Key="BrHinweis"   Color="#777777"/>
    <SolidColorBrush x:Key="BrGruppe"    Color="#1F5FA8"/>
    <SolidColorBrush x:Key="BrWarnBg"    Color="#FFF4CE"/>
    <SolidColorBrush x:Key="BrWarnRand"  Color="#F59E0B"/>
    <SolidColorBrush x:Key="BrWarnText"  Color="#7A4B00"/>
    <Style TargetType="Button">
      <Setter Property="Padding" Value="12,5"/>
      <Setter Property="Margin" Value="0,0,6,0"/>
      <Setter Property="MinWidth" Value="90"/>
    </Style>
  </Window.Resources>

  <Grid Margin="12">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <!-- Kopf: Logo seelinger.it als Vektor (1:1 aus logo-lockup-white.svg) -->
    <Border Grid.Row="0" Background="#1F5FA8" CornerRadius="4" Padding="14,10">
      <Grid>
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="Auto"/>
          <ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/>
        </Grid.ColumnDefinitions>

        <CheckBox Grid.Column="2" x:Name="chkDunkel" Content="Dunkelmodus" Foreground="White"
                  VerticalAlignment="Top" HorizontalAlignment="Right"
                  ToolTip="Schaltet die Oberfläche zwischen hell und dunkel um (wird gemerkt)"/>

        <StackPanel Grid.Column="0" Orientation="Horizontal" VerticalAlignment="Center" Margin="0,0,16,0">
          <Canvas Width="52" Height="46" VerticalAlignment="Center">
            <Canvas.RenderTransform>
              <ScaleTransform ScaleX="0.42" ScaleY="0.42"/>
            </Canvas.RenderTransform>
            <Ellipse Canvas.Left="13" Canvas.Top="42" Width="90" Height="36"
                     Stroke="#FFFFFF" StrokeThickness="3.8" Opacity="0.5"
                     RenderTransformOrigin="0.5,0.5">
              <Ellipse.RenderTransform>
                <RotateTransform Angle="-26"/>
              </Ellipse.RenderTransform>
            </Ellipse>
            <Path Stroke="#FFFFFF" StrokeThickness="12.5"
                  StrokeStartLineCap="Round" StrokeEndLineCap="Round"
                  Data="M80 42 C80 30 70 24 58 24 C46 24 36 30 36 41 C36 51 45 56 58 59 C71 62 80 66 80 78 C80 90 70 96 58 96 C46 96 36 90 36 77"/>
            <Ellipse Canvas.Left="88" Canvas.Top="35" Width="14.4" Height="14.4" Fill="#14B8D4"/>
          </Canvas>
          <TextBlock VerticalAlignment="Center" Margin="4,0,0,0">
            <Run Text="Seelinger" Foreground="#FFFFFF" FontSize="24" FontWeight="Bold"/><Run Text=".IT" Foreground="#14B8D4" FontSize="24" FontWeight="Bold"/>
          </TextBlock>
        </StackPanel>

        <StackPanel Grid.Column="1" VerticalAlignment="Center">
          <TextBlock Text="Seelinger.IT - Software- &amp; Update-Dashboard" Foreground="White" FontSize="19" FontWeight="Bold"/>
          <TextBlock Text="Chocolatey · winget · Microsoft Store · Windows-Updates — installieren, aktualisieren, deinstallieren" Foreground="#D6E4F5" FontSize="12" Margin="0,2,0,0"/>
          <TextBlock Text="von Torsten Seelinger · seelinger.it · Freeware (kostenlos)" Foreground="#9FC4EA" FontSize="11" Margin="0,1,0,0"/>
          <TextBlock x:Name="txtStatus" Foreground="#D6E4F5" FontSize="12" Margin="0,3,0,0"/>
        </StackPanel>
      </Grid>
    </Border>

    <!-- Filterleiste -->
    <Border Grid.Row="1" Background="{DynamicResource BrKarte}" BorderBrush="{DynamicResource BrRand}" BorderThickness="1" CornerRadius="4"
            Padding="10" Margin="0,10,0,10">
      <StackPanel>
        <StackPanel Orientation="Horizontal">
          <TextBlock Text="Suche:" VerticalAlignment="Center" Margin="0,0,6,0"/>
          <TextBox x:Name="txtSuche" Width="260" Height="24" VerticalContentAlignment="Center"
                   ToolTip="Sucht in Name, Paket-ID und Beschreibung"/>
          <Button x:Name="btnSucheLeeren" Content="X" MinWidth="28" Margin="4,0,14,0" ToolTip="Suche leeren"/>
          <TextBlock Text="Kategorie:" VerticalAlignment="Center" Margin="0,0,6,0"/>
          <ComboBox x:Name="cmbKategorie" Width="150" Height="24"/>
          <CheckBox x:Name="chkNurAusgewaehlt" Content="nur Ausgewählte" VerticalAlignment="Center" Margin="16,0,0,0"/>
          <CheckBox x:Name="chkZusatz" Content="Zusatzpakete anzeigen" VerticalAlignment="Center" Margin="16,0,0,0"
                    ToolTip="Technische Ableger wie notepadplusplus.install oder putty.portable"/>
        </StackPanel>
        <StackPanel Orientation="Horizontal" Margin="0,10,0,0">
          <TextBlock Text="Pakete:" VerticalAlignment="Center" Margin="0,0,6,0" FontWeight="Bold"/>
          <WrapPanel x:Name="pnlBundles" Orientation="Horizontal"/>
          <Button x:Name="btnAlleAb" Content="Alle abwählen"/>
        </StackPanel>
        <StackPanel Orientation="Horizontal" Margin="0,10,0,0">
          <TextBlock Text="Online-Katalog:" VerticalAlignment="Center" Margin="0,0,6,0" FontWeight="Bold"/>
          <TextBox x:Name="txtOnline" Width="200" Height="24" VerticalContentAlignment="Center"
                   ToolTip="Suchbegriff - durchsucht Chocolatey (community.chocolatey.org), winget und den Microsoft Store"/>
          <Button x:Name="btnOnlineSuche" Content="Suchen" MinWidth="80" Margin="4,0,0,0"/>
          <Button x:Name="btnOnlineStoebern" Content="Stöbern (beliebteste)" MinWidth="150"
                  ToolTip="Zeigt die beliebtesten Chocolatey-Pakete (der Microsoft Store hat keine Beliebtheitsliste)"/>
          <Button x:Name="btnOnlineMehr" Content="Mehr laden" MinWidth="100" IsEnabled="False"/>
          <Button x:Name="btnOnlineLeeren" Content="Online-Treffer entfernen" MinWidth="160"/>
          <TextBlock x:Name="txtOnlineInfo" VerticalAlignment="Center" Margin="10,0,0,0" Foreground="{DynamicResource BrGedaempft}"/>
        </StackPanel>
      </StackPanel>
    </Border>

    <!-- Register -->
    <TabControl Grid.Row="2" x:Name="tabHaupt">

      <TabItem Header="Chocolatey" x:Name="tabInstallieren">
        <ListView x:Name="lstPakete" Margin="0,6,0,0" SelectionMode="Extended">
          <ListView.View>
            <GridView>
              <GridViewColumn Width="34">
                <GridViewColumn.CellTemplate>
                  <DataTemplate>
                    <CheckBox IsChecked="{Binding IsSelected, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                              HorizontalAlignment="Center"/>
                  </DataTemplate>
                </GridViewColumn.CellTemplate>
              </GridViewColumn>
              <GridViewColumn Header="Name" Width="240" DisplayMemberBinding="{Binding Name}"/>
              <GridViewColumn Header="Paket-ID" Width="230" DisplayMemberBinding="{Binding Id}"/>
              <GridViewColumn Header="Beschreibung" Width="270" DisplayMemberBinding="{Binding Description}"/>
              <GridViewColumn Header="Status" Width="150" DisplayMemberBinding="{Binding StatusText}"/>
              <GridViewColumn Header="Quelle" Width="120" DisplayMemberBinding="{Binding Quelle}"/>
              <GridViewColumn Header="Info" Width="50">
                <GridViewColumn.CellTemplate>
                  <DataTemplate>
                    <Button Content="↗" Tag="{Binding Id}" MinWidth="26" Padding="2,0" Margin="0"
                            ToolTip="Paketseite auf community.chocolatey.org öffnen (englisch)"/>
                  </DataTemplate>
                </GridViewColumn.CellTemplate>
              </GridViewColumn>
            </GridView>
          </ListView.View>
          <ListView.ItemContainerStyle>
            <Style TargetType="ListViewItem">
              <Style.Triggers>
                <!-- Nur die Schrift ausgrauen. IsEnabled bleibt True, sonst liesse sich ein
                     installiertes Paket nicht mehr zum Deinstallieren anhaken. -->
                <DataTrigger Binding="{Binding IstInstalliert}" Value="True">
                  <Setter Property="Foreground" Value="#909090"/>
                </DataTrigger>
              </Style.Triggers>
            </Style>
          </ListView.ItemContainerStyle>
          <ListView.GroupStyle>
            <GroupStyle>
              <GroupStyle.HeaderTemplate>
                <DataTemplate>
                  <TextBlock Text="{Binding Name}" FontWeight="Bold" Foreground="{DynamicResource BrGruppe}"
                             FontSize="13" Margin="2,10,0,4"/>
                </DataTemplate>
              </GroupStyle.HeaderTemplate>
            </GroupStyle>
          </ListView.GroupStyle>
        </ListView>
      </TabItem>

      <TabItem Header="Chocolatey-Updates" x:Name="tabUpdates">
        <Grid Margin="0,6,0,0">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <StackPanel Grid.Row="0" Orientation="Horizontal" Margin="0,0,0,8">
            <Button x:Name="btnOutdated" Content="Prüfen" MinWidth="100"/>
            <Button x:Name="btnUpgradeAuswahl" Content="Ausgewählte aktualisieren" MinWidth="180" FontWeight="Bold"/>
            <Button x:Name="btnUpgradeAll" Content="Alle aktualisieren" MinWidth="150"
                    ToolTip="choco upgrade all - betrifft auch Pakete ausserhalb dieses Katalogs"/>
            <TextBlock x:Name="txtUpdateInfo" VerticalAlignment="Center" Margin="10,0,0,0" Foreground="{DynamicResource BrGedaempft}"/>
          </StackPanel>
          <ListView Grid.Row="1" x:Name="lstUpdates">
            <ListView.View>
              <GridView>
                <GridViewColumn Width="34">
                  <GridViewColumn.CellTemplate>
                    <DataTemplate>
                      <CheckBox IsChecked="{Binding IsSelected, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                                IsEnabled="{Binding IstWaehlbar}" HorizontalAlignment="Center"/>
                    </DataTemplate>
                  </GridViewColumn.CellTemplate>
                </GridViewColumn>
                <GridViewColumn Header="Name"        Width="220" DisplayMemberBinding="{Binding Name}"/>
                <GridViewColumn Header="Paket-ID"    Width="200" DisplayMemberBinding="{Binding Id}"/>
                <GridViewColumn Header="Installiert" Width="120" DisplayMemberBinding="{Binding Installiert}"/>
                <GridViewColumn Header="Verfügbar"   Width="120" DisplayMemberBinding="{Binding Verfuegbar}"/>
                <GridViewColumn Header="Hinweis"     Width="200" DisplayMemberBinding="{Binding Hinweis}"/>
                <GridViewColumn Header="Info" Width="50">
                  <GridViewColumn.CellTemplate>
                    <DataTemplate>
                      <Button Content="↗" Tag="{Binding Id}" MinWidth="26" Padding="2,0" Margin="0"
                              ToolTip="Paketseite auf community.chocolatey.org öffnen (englisch)"/>
                    </DataTemplate>
                  </GridViewColumn.CellTemplate>
                </GridViewColumn>
              </GridView>
            </ListView.View>
            <ListView.ItemContainerStyle>
              <Style TargetType="ListViewItem">
                <Style.Triggers>
                  <DataTrigger Binding="{Binding IstWaehlbar}" Value="False">
                    <Setter Property="Foreground" Value="#909090"/>
                  </DataTrigger>
                </Style.Triggers>
              </Style>
            </ListView.ItemContainerStyle>
            <ListView.GroupStyle>
              <GroupStyle>
                <GroupStyle.HeaderTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding Name}" FontWeight="Bold" Foreground="{DynamicResource BrGruppe}"
                               FontSize="13" Margin="2,10,0,4"/>
                  </DataTemplate>
                </GroupStyle.HeaderTemplate>
              </GroupStyle>
            </ListView.GroupStyle>
          </ListView>
        </Grid>
      </TabItem>

      <TabItem Header="Windows-Updates" x:Name="tabWindows">
        <Grid Margin="0,6,0,0">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <StackPanel Grid.Row="0" Orientation="Horizontal" Margin="0,0,0,8">
            <Button x:Name="btnWuPruefen" Content="Prüfen" MinWidth="100"
                    ToolTip="Sucht fehlende Windows-Updates (kann bis zu einer Minute dauern)"/>
            <Button x:Name="btnWuAuswahl" Content="Ausgewählte installieren" MinWidth="190" FontWeight="Bold"/>
            <Button x:Name="btnWuAlle" Content="Alle installieren" MinWidth="140"
                    ToolTip="Installiert alle gelisteten Updates ausser Funktionsupdates"/>
            <Button x:Name="btnWuAbbrechen" Content="Abbrechen" MinWidth="100" IsEnabled="False"
                    ToolTip="Stoppt nach dem aktuell laufenden Update"/>
            <TextBlock x:Name="txtWuInfo" VerticalAlignment="Center" Margin="10,0,0,0" Foreground="{DynamicResource BrGedaempft}"/>
          </StackPanel>
          <Border Grid.Row="1" x:Name="brdWuReboot" Visibility="Collapsed" Background="{DynamicResource BrWarnBg}"
                  BorderBrush="{DynamicResource BrWarnRand}" BorderThickness="1" CornerRadius="3" Padding="10,6" Margin="0,0,0,8">
            <TextBlock Text="Auf diesem Rechner ist ein Neustart ausstehend. Es wird nie automatisch neu gestartet - bitte nach den Updates selbst neu starten."
                       TextWrapping="Wrap" Foreground="{DynamicResource BrWarnText}"/>
          </Border>
          <ListView Grid.Row="2" x:Name="lstWu">
            <ListView.View>
              <GridView>
                <GridViewColumn Width="34">
                  <GridViewColumn.CellTemplate>
                    <DataTemplate>
                      <CheckBox IsChecked="{Binding IsSelected, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                                HorizontalAlignment="Center"/>
                    </DataTemplate>
                  </GridViewColumn.CellTemplate>
                </GridViewColumn>
                <GridViewColumn Header="KB"        Width="100" DisplayMemberBinding="{Binding Kb}"/>
                <GridViewColumn Header="Titel"     Width="520" DisplayMemberBinding="{Binding Titel}"/>
                <GridViewColumn Header="Größe"     Width="80"  DisplayMemberBinding="{Binding Groesse}"/>
                <GridViewColumn Header="Neustart"  Width="80"  DisplayMemberBinding="{Binding Neustart}"/>
                <GridViewColumn Header="Kategorie" Width="170" DisplayMemberBinding="{Binding Kategorie}"/>
              </GridView>
            </ListView.View>
            <ListView.GroupStyle>
              <GroupStyle>
                <GroupStyle.HeaderTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding Name}" FontWeight="Bold" Foreground="{DynamicResource BrGruppe}"
                               FontSize="13" Margin="2,10,0,4"/>
                  </DataTemplate>
                </GroupStyle.HeaderTemplate>
              </GroupStyle>
            </ListView.GroupStyle>
          </ListView>
        </Grid>
      </TabItem>

      <TabItem Header="winget &amp; Store" x:Name="tabStore">
        <Grid Margin="0,6,0,0">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <StackPanel Grid.Row="0" Orientation="Horizontal" Margin="0,0,0,8">
            <TextBox x:Name="txtStoreSuche" Width="220" Height="24" VerticalContentAlignment="Center"
                     ToolTip="Suchbegriff für winget und den Microsoft Store (max. 60 Zeichen), Enter startet die Suche"/>
            <Button x:Name="btnStoreSuchen" Content="Suchen" MinWidth="80" Margin="4,0,6,0"/>
            <Button x:Name="btnStorePruefen" Content="Installierte prüfen" MinWidth="140"
                    ToolTip="Zeigt installierte winget-/Store-Apps und verfügbare Updates"/>
            <Button x:Name="btnStoreInstall" Content="Installieren / Aktualisieren" MinWidth="190" FontWeight="Bold"/>
            <Button x:Name="btnStoreDeinstall" Content="Deinstallieren" MinWidth="120"/>
            <Button x:Name="btnStoreAbbrechen" Content="Abbrechen" MinWidth="100" IsEnabled="False"
                    ToolTip="Stoppt nach dem aktuell laufenden Eintrag"/>
            <TextBlock x:Name="txtStoreInfo" VerticalAlignment="Center" Margin="10,0,0,0" Foreground="{DynamicResource BrGedaempft}"/>
          </StackPanel>
          <Border Grid.Row="1" x:Name="brdStoreHinweis" Visibility="Collapsed" Background="{DynamicResource BrWarnBg}"
                  BorderBrush="{DynamicResource BrWarnRand}" BorderThickness="1" CornerRadius="3" Padding="10,6" Margin="0,0,0,8">
            <TextBlock Text="winget wurde auf diesem Rechner nicht gefunden (Windows 10 ab 1809 bzw. Windows 11 mit App-Installer). Der Bereich winget &amp; Store ist deshalb gesperrt."
                       TextWrapping="Wrap" Foreground="{DynamicResource BrWarnText}"/>
          </Border>
          <TextBlock Grid.Row="2" Margin="0,0,0,8" Foreground="{DynamicResource BrHinweis}" FontSize="11" TextWrapping="Wrap"
                     Text="Hinweis: Das Programm läuft als Administrator. Einzelne Store-Apps lassen sich aus einer erhöhten Sitzung nicht installieren, und Apps mit Kauf oder Konto-Pflicht schlagen fehl - der Fehlercode steht dann im Reiter Ergebnis."/>
          <ListView Grid.Row="3" x:Name="lstStore">
            <ListView.View>
              <GridView>
                <GridViewColumn Width="34">
                  <GridViewColumn.CellTemplate>
                    <DataTemplate>
                      <CheckBox IsChecked="{Binding IsSelected, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                                HorizontalAlignment="Center"/>
                    </DataTemplate>
                  </GridViewColumn.CellTemplate>
                </GridViewColumn>
                <GridViewColumn Header="Name"       Width="320" DisplayMemberBinding="{Binding Name}"/>
                <GridViewColumn Header="Paket-ID"   Width="190" DisplayMemberBinding="{Binding Id}"/>
                <GridViewColumn Header="Quelle"     Width="110" DisplayMemberBinding="{Binding Quelle}"/>
                <GridViewColumn Header="Version"    Width="150" DisplayMemberBinding="{Binding Version}"/>
                <GridViewColumn Header="Verfügbar"  Width="150" DisplayMemberBinding="{Binding Verfuegbar}"/>
              </GridView>
            </ListView.View>
            <ListView.ItemContainerStyle>
              <Style TargetType="ListViewItem">
                <Style.Triggers>
                  <DataTrigger Binding="{Binding Zustand}" Value="Installiert">
                    <Setter Property="Foreground" Value="#909090"/>
                  </DataTrigger>
                </Style.Triggers>
              </Style>
            </ListView.ItemContainerStyle>
            <ListView.GroupStyle>
              <GroupStyle>
                <GroupStyle.HeaderTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding Name}" FontWeight="Bold" Foreground="{DynamicResource BrGruppe}"
                               FontSize="13" Margin="2,10,0,4"/>
                  </DataTemplate>
                </GroupStyle.HeaderTemplate>
              </GroupStyle>
            </ListView.GroupStyle>
          </ListView>
        </Grid>
      </TabItem>

      <TabItem Header="Ergebnis" x:Name="tabErgebnis">
        <DataGrid x:Name="dgErgebnis" Margin="0,6,0,0" AutoGenerateColumns="False" IsReadOnly="True"
                  HeadersVisibility="Column" GridLinesVisibility="Horizontal" CanUserAddRows="False">
          <DataGrid.Columns>
            <DataGridTextColumn Header="Paket"    Binding="{Binding Paket}"    Width="260"/>
            <DataGridTextColumn Header="Status"   Binding="{Binding Status}"   Width="120"/>
            <DataGridTextColumn Header="Exitcode" Binding="{Binding Exitcode}" Width="90"/>
            <DataGridTextColumn Header="Dauer"    Binding="{Binding Dauer}"    Width="90"/>
            <DataGridTextColumn Header="Hinweis"  Binding="{Binding Hinweis}"  Width="440"/>
          </DataGrid.Columns>
        </DataGrid>
      </TabItem>

      <TabItem Header="Log" x:Name="tabLog">
        <TextBox x:Name="txtLog" Margin="0,6,0,0" IsReadOnly="True" TextWrapping="NoWrap"
                 VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Auto"
                 FontFamily="Consolas" FontSize="11" Background="#1E1E1E" Foreground="#DCDCDC"/>
      </TabItem>

    </TabControl>

    <!-- Fussleiste -->
    <Border Grid.Row="3" x:Name="brdFuss" Background="{DynamicResource BrKarte}" BorderBrush="{DynamicResource BrRand}" BorderThickness="1"
            CornerRadius="4" Padding="10" Margin="0,10,0,0">
      <Grid>
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="Auto"/>
          <ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/>
        </Grid.ColumnDefinitions>
        <TextBlock Grid.Column="0" x:Name="txtAuswahl" VerticalAlignment="Center" FontWeight="Bold" Margin="0,0,14,0"/>
        <ProgressBar Grid.Column="1" x:Name="prgFortschritt" Height="18" Minimum="0" Maximum="1" Value="0"/>
        <StackPanel Grid.Column="2" Orientation="Horizontal" Margin="14,0,0,0">
          <Button x:Name="btnLogOeffnen" Content="Log öffnen"/>
          <Button x:Name="btnAbbrechen" Content="Abbrechen" IsEnabled="False"
                  ToolTip="Stoppt nach dem aktuell laufenden Paket"/>
          <Button x:Name="btnInstallieren" Content="Installieren" MinWidth="130" FontWeight="Bold"
                  Background="#1F5FA8" Foreground="White"/>
        </StackPanel>
      </Grid>
    </Border>

  </Grid>
</Window>
'@

$leser = New-Object System.Xml.XmlNodeReader $xaml
$window = [Windows.Markup.XamlReader]::Load($leser)

$txtStatus        = $window.FindName('txtStatus')
$chkDunkel        = $window.FindName('chkDunkel')
$txtSuche         = $window.FindName('txtSuche')
$btnSucheLeeren   = $window.FindName('btnSucheLeeren')
$cmbKategorie     = $window.FindName('cmbKategorie')
$chkNurAusgewaehlt= $window.FindName('chkNurAusgewaehlt')
$chkZusatz        = $window.FindName('chkZusatz')
$pnlBundles       = $window.FindName('pnlBundles')
$btnAlleAb        = $window.FindName('btnAlleAb')
$tabHaupt         = $window.FindName('tabHaupt')
$tabInstallieren  = $window.FindName('tabInstallieren')
$tabUpdates       = $window.FindName('tabUpdates')
$tabWindows       = $window.FindName('tabWindows')
$tabErgebnis      = $window.FindName('tabErgebnis')
$tabLog           = $window.FindName('tabLog')
$btnWuPruefen     = $window.FindName('btnWuPruefen')
$btnWuAuswahl     = $window.FindName('btnWuAuswahl')
$btnWuAlle        = $window.FindName('btnWuAlle')
$btnWuAbbrechen   = $window.FindName('btnWuAbbrechen')
$txtWuInfo        = $window.FindName('txtWuInfo')
$brdWuReboot      = $window.FindName('brdWuReboot')
$lstWu            = $window.FindName('lstWu')
$tabStore          = $window.FindName('tabStore')
$txtStoreSuche     = $window.FindName('txtStoreSuche')
$btnStoreSuchen    = $window.FindName('btnStoreSuchen')
$btnStorePruefen   = $window.FindName('btnStorePruefen')
$btnStoreInstall   = $window.FindName('btnStoreInstall')
$btnStoreDeinstall = $window.FindName('btnStoreDeinstall')
$btnStoreAbbrechen = $window.FindName('btnStoreAbbrechen')
$txtStoreInfo      = $window.FindName('txtStoreInfo')
$brdStoreHinweis   = $window.FindName('brdStoreHinweis')
$lstStore          = $window.FindName('lstStore')
$lstPakete        = $window.FindName('lstPakete')
$txtOnline        = $window.FindName('txtOnline')
$btnOnlineSuche   = $window.FindName('btnOnlineSuche')
$btnOnlineStoebern= $window.FindName('btnOnlineStoebern')
$btnOnlineMehr    = $window.FindName('btnOnlineMehr')
$btnOnlineLeeren  = $window.FindName('btnOnlineLeeren')
$txtOnlineInfo    = $window.FindName('txtOnlineInfo')
$lstUpdates       = $window.FindName('lstUpdates')
$btnUpgradeAuswahl= $window.FindName('btnUpgradeAuswahl')
$btnOutdated      = $window.FindName('btnOutdated')
$btnUpgradeAll    = $window.FindName('btnUpgradeAll')
$txtUpdateInfo    = $window.FindName('txtUpdateInfo')
$dgErgebnis       = $window.FindName('dgErgebnis')
$txtLog           = $window.FindName('txtLog')
$txtAuswahl       = $window.FindName('txtAuswahl')
$prgFortschritt   = $window.FindName('prgFortschritt')
$btnLogOeffnen    = $window.FindName('btnLogOeffnen')
$btnAbbrechen     = $window.FindName('btnAbbrechen')
$btnInstallieren  = $window.FindName('btnInstallieren')
$brdFuss          = $window.FindName('brdFuss')

$lstPakete.ItemsSource  = $script:Items
$dgErgebnis.ItemsSource = $script:Ergebnisse
$lstUpdates.ItemsSource = $script:Updates
$lstWu.ItemsSource      = $script:WuUpdates
$lstStore.ItemsSource   = $script:StoreUpdates

$txtStatus.Text = ("{0}   |   {1}   |   {2} Pakete aus {3}{4}" -f
    $(if ($chocoDa) { "Chocolatey $chocoVersion erkannt" } else { 'Chocolatey NICHT installiert' }),
    $(if ($istAdmin) { 'als Administrator' } else { 'OHNE Administratorrechte' }),
    $script:Items.Count,
    $CatalogPath,
    $(if ($DryRun) { '   |   DRY-RUN (es wird nichts installiert)' } else { '' }))

# ---------------------------------------------------------------------------
# 4. Filter und Gruppierung (ICollectionView - die Sicht wird gefiltert,
#    gesetzte Haken bleiben dabei erhalten)
# ---------------------------------------------------------------------------

$script:Suchtext        = ''
$script:Kategorie       = '(alle)'
$script:NurAusgewaehlte = $false

$script:View = [System.Windows.Data.CollectionViewSource]::GetDefaultView($script:Items)
$null = $script:View.GroupDescriptions.Add(
    (New-Object System.Windows.Data.PropertyGroupDescription 'Category'))
# Online-Treffer (Chocolatey und Store) stehen immer ganz oben
$null = $script:View.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'IstOnline', 'Descending'))
$null = $script:View.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Category', 'Ascending'))
$null = $script:View.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Relevanz', 'Ascending'))
$null = $script:View.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Name', 'Ascending'))
$null = $script:View.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Quelle', 'Ascending'))

$script:View.Filter = [Predicate[object]] {
    param($o)
    if ($o.IstZusatz -and -not $script:ZusatzZeigen) { return $false }
    if ($script:NurAusgewaehlte -and -not $o.IsSelected) { return $false }
    if ($script:Kategorie -ne '(alle)' -and $o.Category -ne $script:Kategorie) { return $false }
    if ([string]::IsNullOrWhiteSpace($script:Suchtext)) { return $true }
    $s = $script:Suchtext
    return ($o.Name -like "*$s*" -or $o.Id -like "*$s*" -or $o.Description -like "*$s*")
}

$null = $cmbKategorie.Items.Add('(alle)')
foreach ($k in ($script:Items | Select-Object -ExpandProperty Category -Unique | Sort-Object)) {
    $null = $cmbKategorie.Items.Add($k)
}
$cmbKategorie.SelectedIndex = 0

$script:UpdateView = [System.Windows.Data.CollectionViewSource]::GetDefaultView($script:Updates)
$null = $script:UpdateView.GroupDescriptions.Add(
    (New-Object System.Windows.Data.PropertyGroupDescription 'Zustand'))
$null = $script:UpdateView.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Reihenfolge', 'Ascending'))
$null = $script:UpdateView.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Name', 'Ascending'))
$script:UpdateView.Filter = [Predicate[object]] {
    param($o)
    if ($o.IstZusatz -and -not $script:ZusatzZeigen) { return $false }
    return $true
}

$script:WuView = [System.Windows.Data.CollectionViewSource]::GetDefaultView($script:WuUpdates)
$null = $script:WuView.GroupDescriptions.Add(
    (New-Object System.Windows.Data.PropertyGroupDescription 'Gruppe'))
$null = $script:WuView.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Gruppe', 'Ascending'))
$null = $script:WuView.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Titel', 'Ascending'))

$script:StoreView = [System.Windows.Data.CollectionViewSource]::GetDefaultView($script:StoreUpdates)
$null = $script:StoreView.GroupDescriptions.Add(
    (New-Object System.Windows.Data.PropertyGroupDescription 'Zustand'))
$null = $script:StoreView.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Reihenfolge', 'Ascending'))
$null = $script:StoreView.SortDescriptions.Add(
    (New-Object System.ComponentModel.SortDescription 'Name', 'Ascending'))

# Oeffnet die Paketseite im Standardbrowser. Die Seite ist ausschliesslich
# englischsprachig - eine deutsche Fassung gibt es bei Chocolatey nicht.
function Open-Paketseite {
    param([Parameter(Mandatory = $true)][string]$Id)
    try {
        Start-Process -FilePath ("https://community.chocolatey.org/packages/{0}" -f $Id)
    }
    catch {
        Show-Hinweis -Text ("Browser konnte nicht geoeffnet werden:`n{0}" -f $_.Exception.Message) -Symbol 'Error'
    }
}

function Update-Auswahlanzeige {
    $gewaehlt = @($script:Items | Where-Object { $_.IsSelected })
    $txtAuswahl.Text = ("{0} von {1} ausgewählt" -f $gewaehlt.Count, $script:Items.Count)

    # Modus aus der Auswahl ableiten: installiert = deinstallieren, sonst installieren.
    if ($gewaehlt.Count -eq 0) { $script:Modus = '' }
    elseif (@($gewaehlt | Where-Object { $_.IstInstalliert }).Count -eq $gewaehlt.Count) {
        $script:Modus = 'Deinstall'
    }
    else { $script:Modus = 'Install' }

    if ($script:Modus -eq 'Deinstall') {
        $btnInstallieren.Content    = 'Deinstallieren'
        $btnInstallieren.Background = [System.Windows.Media.Brushes]::Firebrick
    }
    else {
        $btnInstallieren.Content    = 'Installieren'
        $btnInstallieren.Background = New-Object System.Windows.Media.SolidColorBrush(
            [System.Windows.Media.Color]::FromRgb(31, 95, 168))
    }
}

# Checked/Unchecked der Zeilen-Checkboxen blubbern bis zur ListView hoch -
# darueber wird der Zaehler in der Fussleiste aktuell gehalten.
# Installieren und Deinstallieren schliessen sich aus. Hakt jemand die Gegenseite an,
# kommt eine Rueckfrage; bei Nein wird der neue Haken zurueckgenommen.
$zaehlerHandler = [System.Windows.RoutedEventHandler] {
    param($absender, $e)
    if ($script:ModusLaeuft) { return }

    $kasten = $e.OriginalSource
    if ($kasten -is [System.Windows.Controls.CheckBox] -and $kasten.IsChecked -eq $true) {
        $item = $kasten.DataContext
        if ($item -is [ChocoDashboard.PackageItem]) {
            $gegenseite = @($script:Items | Where-Object {
                $_.IsSelected -and $_ -ne $item -and $_.IstInstalliert -ne $item.IstInstalliert })

            if ($gegenseite.Count -gt 0) {
                $alterModus = $(if ($item.IstInstalliert) { 'Installieren' } else { 'Deinstallieren' })
                $neuerModus = $(if ($item.IstInstalliert) { 'Deinstallieren' } else { 'Installieren' })
                $meldung = ("Es sind bereits {0} Paket(e) zum {1} ausgewählt.`n`n" +
                            "Diese Auswahl verwerfen und auf {2} wechseln?") -f
                                $gegenseite.Count, $alterModus, $neuerModus
                $frage = [System.Windows.MessageBox]::Show(
                    $meldung, 'Modus wechseln', 'YesNo', 'Question')

                $script:ModusLaeuft = $true
                try {
                    if ($frage -eq 'Yes') {
                        foreach ($g in $gegenseite) { $g.IsSelected = $false }
                    }
                    else {
                        $item.IsSelected = $false
                    }
                }
                finally { $script:ModusLaeuft = $false }
            }
        }
    }
    Update-Auswahlanzeige
}
$lstPakete.AddHandler([System.Windows.Controls.Primitives.ToggleButton]::CheckedEvent,   $zaehlerHandler)
$lstPakete.AddHandler([System.Windows.Controls.Primitives.ToggleButton]::UncheckedEvent, $zaehlerHandler)

# ---------------------------------------------------------------------------
# 5. Hintergrund-Ausfuehrung (Runspace + Queues + DispatcherTimer)
#    Register-ObjectEvent auf Prozess-Events funktioniert waehrend ShowDialog()
#    NICHT (PowerShell-Events laufen nur bei idle Pipeline), deshalb Polling.
# ---------------------------------------------------------------------------

$script:AusgabeQueue   = New-Object 'System.Collections.Concurrent.ConcurrentQueue[string]'
$script:ErgebnisQueue  = New-Object 'System.Collections.Concurrent.ConcurrentQueue[object]'
$script:UpdateQueue    = New-Object 'System.Collections.Concurrent.ConcurrentQueue[object]'
$script:OnlineQueue    = New-Object 'System.Collections.Concurrent.ConcurrentQueue[object]'
$script:StatusQueue    = New-Object 'System.Collections.Concurrent.ConcurrentQueue[object]'
$script:WuQueue        = New-Object 'System.Collections.Concurrent.ConcurrentQueue[object]'
$script:StoreQueue     = New-Object 'System.Collections.Concurrent.ConcurrentQueue[object]'
$script:Steuerung      = [hashtable]::Synchronized(@{ Abbruch = $false })
$script:Runspace       = $null
$script:Powershell     = $null
$script:Handle         = $null
$script:LaufendeAktion = ''

$script:Timer = New-Object System.Windows.Threading.DispatcherTimer
$script:Timer.Interval = [TimeSpan]::FromMilliseconds(200)

# Laufanzeige: Statuszeilen mit "laeuft" erscheinen fett und blinken, solange ein Job laeuft.
$script:BlinkZaehler = 0
function Update-LaufAnzeige {
    $laeuft = -not [string]::IsNullOrEmpty($script:LaufendeAktion)
    $script:BlinkZaehler = $script:BlinkZaehler + 1
    $hell = (($script:BlinkZaehler % 6) -lt 3)
    foreach ($tb in @($txtOnlineInfo, $txtUpdateInfo, $txtWuInfo, $txtStoreInfo)) {
        if ($laeuft -and ($tb.Text -match 'l(ä|ae)uft')) {
            $tb.FontWeight = [System.Windows.FontWeights]::Bold
            $tb.Opacity    = $(if ($hell) { 1.0 } else { 0.35 })
        }
        else {
            $tb.FontWeight = [System.Windows.FontWeights]::Normal
            $tb.Opacity    = 1.0
        }
    }
}

# Online-Treffer einsortieren: alle Quellen in einer Gruppe, genaue Treffer zuerst.
function Add-OnlineTreffer {
    param($Treffer)
    $begriff = ([string]$script:OnlineBegriff).Trim().ToLowerInvariant()
    $name = ([string]$Treffer.Name).ToLowerInvariant()
    $id   = ([string]$Treffer.Id).ToLowerInvariant()
    $rang = 3
    if ($begriff.Length -gt 0) {
        if ($name -eq $begriff -or $id -eq $begriff) { $rang = 0 }
        elseif ($name.StartsWith($begriff) -or $id.StartsWith($begriff)) { $rang = 1 }
        elseif ($name.Contains($begriff) -or $id.Contains($begriff)) { $rang = 2 }
    }
    $Treffer.Relevanz = $rang
    $script:Items.Add($Treffer)
}

function Set-UiBeschaeftigt {
    param([bool]$Beschaeftigt)
    Update-LaufAnzeige
    $btnInstallieren.IsEnabled = (-not $Beschaeftigt) -and $chocoDa
    $btnOutdated.IsEnabled     = (-not $Beschaeftigt) -and $chocoDa
    $btnUpgradeAll.IsEnabled   = (-not $Beschaeftigt) -and $chocoDa
    $btnUpgradeAuswahl.IsEnabled = (-not $Beschaeftigt) -and $chocoDa
    $btnOnlineSuche.IsEnabled    = (-not $Beschaeftigt) -and $chocoDa
    $btnOnlineStoebern.IsEnabled = (-not $Beschaeftigt) -and $chocoDa
    $btnOnlineMehr.IsEnabled     = (-not $Beschaeftigt) -and $chocoDa -and $script:OnlineSeite -gt 0
    $btnAbbrechen.IsEnabled    = $Beschaeftigt
    $lstPakete.IsEnabled       = (-not $Beschaeftigt)
    $btnWuPruefen.IsEnabled    = (-not $Beschaeftigt)
    $btnWuAuswahl.IsEnabled    = (-not $Beschaeftigt)
    $btnWuAlle.IsEnabled       = (-not $Beschaeftigt)
    $lstWu.IsEnabled           = (-not $Beschaeftigt)
    $btnWuAbbrechen.IsEnabled  = $Beschaeftigt -and ($script:LaufendeAktion -eq 'WuInstall')
    $btnStorePruefen.IsEnabled   = (-not $Beschaeftigt) -and $script:WingetDa
    $btnStoreSuchen.IsEnabled    = (-not $Beschaeftigt) -and $script:WingetDa
    $btnStoreInstall.IsEnabled   = (-not $Beschaeftigt) -and $script:WingetDa
    $btnStoreDeinstall.IsEnabled = (-not $Beschaeftigt) -and $script:WingetDa
    $txtStoreSuche.IsEnabled     = (-not $Beschaeftigt) -and $script:WingetDa
    $lstStore.IsEnabled          = (-not $Beschaeftigt)
    $btnStoreAbbrechen.IsEnabled = $Beschaeftigt -and ($script:LaufendeAktion -eq 'StoreAktion')
}

# Traegt einen Eintrag aus "choco list" in die Liste ein. Steht das Paket nicht im
# Katalog, wird es als eigene Zeile ergaenzt - sonst waere installierte Software wie
# virtualbox oder vscode im Dashboard unsichtbar.
function Add-Installationsstand {
    param([Parameter(Mandatory = $true)]$Eintrag)

    $ziel = $script:Items | Where-Object { $_.Id -eq $Eintrag.Id } | Select-Object -First 1
    if ($null -eq $ziel) {
        $ziel = New-Object ChocoDashboard.PackageItem
        $ziel.Id          = $Eintrag.Id
        $ziel.Name        = $Eintrag.Id
        $ziel.Category    = 'Installiert, nicht im Katalog'
        $ziel.Description = 'Auf diesem Rechner gefunden, steht nicht in packages.json'
        $ziel.Args        = ''
        $ziel.IstZusatz   = $Eintrag.IstZusatz
        $script:Items.Add($ziel)
    }
    $ziel.InstallierteVersion = $Eintrag.Version
    $ziel.IstInstalliert      = $true
}

function Add-LogZeile {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Zeile)
    $txtLog.AppendText($Zeile + "`r`n")
    $txtLog.ScrollToEnd()
    Write-Log $Zeile
}

function Start-Hintergrundjob {
    param(
        [Parameter(Mandatory = $true)][scriptblock]$Skript,
        [Parameter(Mandatory = $true)][hashtable]$Variablen,
        [Parameter(Mandatory = $true)][string]$Aktion,
        [int]$Schritte = 1
    )

    $script:Steuerung.Abbruch = $false
    $script:LaufendeAktion = $Aktion

    $script:Runspace = [runspacefactory]::CreateRunspace()
    $script:Runspace.ApartmentState = 'MTA'
    $script:Runspace.ThreadOptions  = 'ReuseThread'
    $script:Runspace.Open()

    # Nur einfache Daten und Queues in den Runspace - niemals UI-Objekte.
    $script:Runspace.SessionStateProxy.SetVariable('AusgabeQueue',  $script:AusgabeQueue)
    $script:Runspace.SessionStateProxy.SetVariable('ErgebnisQueue', $script:ErgebnisQueue)
    $script:Runspace.SessionStateProxy.SetVariable('UpdateQueue',   $script:UpdateQueue)
    $script:Runspace.SessionStateProxy.SetVariable('OnlineQueue',   $script:OnlineQueue)
    $script:Runspace.SessionStateProxy.SetVariable('StatusQueue',   $script:StatusQueue)
    $script:Runspace.SessionStateProxy.SetVariable('WuQueue',       $script:WuQueue)
    $script:Runspace.SessionStateProxy.SetVariable('StoreQueue',    $script:StoreQueue)
    $script:Runspace.SessionStateProxy.SetVariable('HilfsFunktionen', $script:HilfsFunktionen)
    $script:Runspace.SessionStateProxy.SetVariable('Steuerung',     $script:Steuerung)
    foreach ($schluessel in $Variablen.Keys) {
        $script:Runspace.SessionStateProxy.SetVariable($schluessel, $Variablen[$schluessel])
    }

    $script:Powershell = [powershell]::Create()
    $script:Powershell.Runspace = $script:Runspace
    $null = $script:Powershell.AddScript($Skript.ToString())
    $script:Handle = $script:Powershell.BeginInvoke()

    $prgFortschritt.Maximum = [Math]::Max(1, $Schritte)
    $prgFortschritt.Value   = 0
    Set-UiBeschaeftigt -Beschaeftigt $true
    $script:Timer.Start()
}

$script:Timer.Add_Tick({
    Update-LaufAnzeige
    # Ausgabe in das Log-Fenster spuelen (nur der UI-Thread schreibt die Logdatei)
    $zeile = ''
    while ($script:AusgabeQueue.TryDequeue([ref]$zeile)) {
        Add-LogZeile $zeile
    }

    $ergebnis = $null
    while ($script:ErgebnisQueue.TryDequeue([ref]$ergebnis)) {
        $script:Ergebnisse.Add($ergebnis)
        $prgFortschritt.Value = [Math]::Min($prgFortschritt.Maximum, $script:Ergebnisse.Count)
    }

    $update = $null
    while ($script:UpdateQueue.TryDequeue([ref]$update)) { $script:Updates.Add($update) }

    $treffer = $null
    while ($script:OnlineQueue.TryDequeue([ref]$treffer)) { Add-OnlineTreffer $treffer }

    $stand = $null
    while ($script:StatusQueue.TryDequeue([ref]$stand)) { Add-Installationsstand $stand }

    $wu = $null
    while ($script:WuQueue.TryDequeue([ref]$wu)) { $script:WuUpdates.Add($wu) }
    if ($script:LaufendeAktion -eq 'WuInstall') {
        $txtWuInfo.Text = ("Installation läuft: {0} von {1} abgeschlossen" -f $script:Ergebnisse.Count, $script:WuSchritte)
    }

    $st = $null
    while ($script:StoreQueue.TryDequeue([ref]$st)) { Add-StoreEintrag $st }
    if ($script:LaufendeAktion -eq 'StoreAktion') {
        $txtStoreInfo.Text = ("Läuft: {0} von {1} abgeschlossen" -f $script:Ergebnisse.Count, $script:StoreSchritte)
    }

    Update-Auswahlanzeige

    if ($null -ne $script:Handle -and $script:Handle.IsCompleted) {
        $script:Timer.Stop()
        try {
            $null = $script:Powershell.EndInvoke($script:Handle)
            foreach ($fehler in $script:Powershell.Streams.Error) {
                Add-LogZeile ("[FEHLER] {0}" -f $fehler.ToString())
            }
        }
        catch {
            Add-LogZeile ("[FEHLER] Hintergrundjob abgebrochen: {0}" -f $_.Exception.Message)
        }
        finally {
            $script:Powershell.Dispose()
            $script:Runspace.Close()
            $script:Runspace.Dispose()
            $script:Powershell = $null
            $script:Runspace   = $null
            $script:Handle     = $null
        }

        # Restliche Queue-Inhalte nachziehen
        while ($script:AusgabeQueue.TryDequeue([ref]$zeile)) { Add-LogZeile $zeile }
        while ($script:ErgebnisQueue.TryDequeue([ref]$ergebnis)) { $script:Ergebnisse.Add($ergebnis) }
        while ($script:UpdateQueue.TryDequeue([ref]$update)) { $script:Updates.Add($update) }
        while ($script:OnlineQueue.TryDequeue([ref]$treffer)) { Add-OnlineTreffer $treffer }
        while ($script:StatusQueue.TryDequeue([ref]$stand)) { Add-Installationsstand $stand }
        while ($script:WuQueue.TryDequeue([ref]$wu)) { $script:WuUpdates.Add($wu) }
        while ($script:StoreQueue.TryDequeue([ref]$st)) { Add-StoreEintrag $st }

        # Aktion merken und sofort freigeben: die Abschlussbloecke unten starten teils selbst
        # einen neuen Job, dessen Aktionsname danach nicht mehr ueberschrieben werden darf.
        $beendeteAktion = $script:LaufendeAktion
        $script:LaufendeAktion = ''
        Set-UiBeschaeftigt -Beschaeftigt $false
        $prgFortschritt.Value = $prgFortschritt.Maximum

        if ($beendeteAktion -eq 'Update') {
            $offen   = @($script:Updates | Where-Object { $_.Zustand -eq 'Update verfuegbar' }).Count
            $aktuell = @($script:Updates | Where-Object { $_.Zustand -eq 'Aktuell' }).Count
            $fehlt   = @($script:Updates | Where-Object { $_.Zustand -eq 'Nicht installiert' }).Count
            $verdeckt = @($script:Updates | Where-Object { $_.IstZusatz }).Count
            $txtUpdateInfo.Text = ("{0} mit Update, {1} aktuell, {2} nicht installiert{3}" -f $offen, $aktuell, $fehlt,
                $(if ($verdeckt -gt 0 -and -not $script:ZusatzZeigen) { " ({0} Zusatzpakete ausgeblendet)" -f $verdeckt } else { '' }))
            Add-LogZeile ("[OK] Updatepruefung: {0}" -f $txtUpdateInfo.Text)
            $script:UpdateView.Refresh()
        }

        if ($beendeteAktion -eq 'Online') {
            $nStore  = @($script:Items | Where-Object { $_.IstOnline -and $_.Quelle -eq 'Microsoft Store' }).Count
            $nWinget = @($script:Items | Where-Object { $_.IstOnline -and $_.Quelle -eq 'winget' }).Count
            $nChoco  = @($script:Items | Where-Object { $_.IstOnline -and $_.Quelle -ne 'Microsoft Store' -and $_.Quelle -ne 'winget' }).Count
            $txtOnlineInfo.Text = ("{0} Treffer: {1} Choco, {2} winget, {3} Store (Seite {4})" -f ($nChoco + $nWinget + $nStore), $nChoco, $nWinget, $nStore, $script:OnlineSeite)
            $btnOnlineMehr.IsEnabled = $chocoDa
            $script:View.Refresh()
            # Online-Treffer stehen oben - die Liste zum ersten Treffer scrollen
            try { $erster = @($lstPakete.Items | Select-Object -First 1); if ($erster.Count -gt 0) { $lstPakete.ScrollIntoView($erster[0]) } } catch { }
        }

        if ($beendeteAktion -eq 'StorePruefung') {
            $anzahlUpdates    = @($script:StoreUpdates | Where-Object { $_.Zustand -eq 'Update verfuegbar' }).Count
            $anzahlInstalliert = @($script:StoreUpdates | Where-Object { $_.Zustand -eq 'Installiert' }).Count
            $txtStoreInfo.Text = ("{0} Updates, {1} weitere installierte Store-Apps" -f $anzahlUpdates, $anzahlInstalliert)
            Add-LogZeile ("[OK] Microsoft Store: {0}" -f $txtStoreInfo.Text)
            $script:StoreView.Refresh()
        }

        if ($beendeteAktion -eq 'StoreSuche') {
            $anzahlTreffer = @($script:StoreUpdates | Where-Object { $_.Zustand -eq 'Suchergebnis' }).Count
            $txtStoreInfo.Text = ("{0} Treffer im Microsoft Store" -f $anzahlTreffer)
            Add-LogZeile ("[OK] Microsoft Store: {0}" -f $txtStoreInfo.Text)
            $script:StoreView.Refresh()
            # Suchergebnisse stehen oben - die Liste zum ersten Treffer scrollen
            try { $erster = @($lstStore.Items | Select-Object -First 1); if ($erster.Count -gt 0) { $lstStore.ScrollIntoView($erster[0]) } } catch { }
        }

        if ($beendeteAktion -eq 'StoreAktion') {
            $ok      = @($script:Ergebnisse | Where-Object { $_.Status -like 'OK*' }).Count
            $fehler  = @($script:Ergebnisse | Where-Object { $_.Status -eq 'FEHLER' }).Count
            $meldung = ("Fertig: {0} erfolgreich, {1} mit Fehler." -f $ok, $fehler)
            Add-LogZeile ('-' * 78)
            Add-LogZeile $meldung
            Add-LogZeile ('-' * 78)
            $tabHaupt.SelectedItem = $tabErgebnis
            Start-StorePruefung
            Show-Hinweis -Text ("{0}`n`nDetails im Register 'Ergebnis'.`nLog: {1}" -f $meldung, $script:LogDatei)
        }

        if ($beendeteAktion -eq 'WuSuche') {
            $gesamt      = @($script:WuUpdates).Count
            $vorgewaehlt = @($script:WuUpdates | Where-Object { $_.IsSelected }).Count
            $txtWuInfo.Text = $(if ($gesamt -eq 0) { 'Keine fehlenden Updates gefunden - Windows ist aktuell.' }
                                else { ("{0} fehlende Updates, {1} vorgewählt" -f $gesamt, $vorgewaehlt) })
            Add-LogZeile ("[OK] Windows-Updates: {0}" -f $txtWuInfo.Text)
            $script:WuView.Refresh()
            Update-WuNeustartHinweis
        }

        if ($beendeteAktion -eq 'WuInstall') {
            $ok      = @($script:Ergebnisse | Where-Object { $_.Status -like 'OK*' }).Count
            $fehler  = @($script:Ergebnisse | Where-Object { $_.Status -eq 'FEHLER' }).Count
            $reboot  = @($script:Ergebnisse | Where-Object { $_.Status -like '*Neustart*' }).Count
            $meldung = ("Fertig: {0} erfolgreich, {1} mit Fehler." -f $ok, $fehler)
            if ($reboot -gt 0) { $meldung += "`nEin Neustart ist erforderlich - er wird NICHT automatisch ausgeführt." }
            Add-LogZeile ('-' * 78)
            Add-LogZeile $meldung.Replace("`n", ' ')
            Add-LogZeile ('-' * 78)
            $tabHaupt.SelectedItem = $tabErgebnis
            Update-WuNeustartHinweis
            Start-WuSuche
            Show-Hinweis -Text ("{0}`n`nDetails im Register 'Ergebnis'.`nLog: {1}" -f $meldung, $script:LogDatei)
        }

        if ($beendeteAktion -eq 'Install') {
            $ok      = @($script:Ergebnisse | Where-Object { $_.Status -like 'OK*' }).Count
            $fehler  = @($script:Ergebnisse | Where-Object { $_.Status -eq 'FEHLER' }).Count
            $reboot  = @($script:Ergebnisse | Where-Object { $_.Status -like '*Neustart*' }).Count
            $meldung = ("Fertig: {0} erfolgreich, {1} mit Fehler." -f $ok, $fehler)
            if ($reboot -gt 0) { $meldung += ("`n{0} Paket(e) verlangen einen Neustart." -f $reboot) }
            Add-LogZeile ('-' * 78)
            Add-LogZeile $meldung.Replace("`n", ' ')
            Add-LogZeile ('-' * 78)
            Add-KatalogEintraege

            # Auswahl zuruecksetzen: die Aktion ist durch, und nach einer Deinstallation
            # passt der Haken ohnehin nicht mehr zum Zustand des Pakets.
            $script:ModusLaeuft = $true
            try {
                foreach ($it in $script:Items)   { $it.IsSelected = $false }
                foreach ($up in $script:Updates) { $up.IsSelected = $false }
            }
            finally { $script:ModusLaeuft = $false }
            Update-Auswahlanzeige

            $tabHaupt.SelectedItem = $tabErgebnis
            # Stand hat sich geaendert - Markierungen und Update-Liste nachziehen
            $script:UpdatesGeprueft = $false
            Start-Statusabfrage
            Show-Hinweis -Text ("{0}`n`nDetails im Register 'Ergebnis'.`nLog: {1}" -f $meldung, $script:LogDatei)
        }
    }
})

# ---------------------------------------------------------------------------
# 6. Arbeitsschritte im Hintergrund
# ---------------------------------------------------------------------------

$installSkript = {
    # Bereitgestellt: $AusgabeQueue, $ErgebnisQueue, $Steuerung, $Auftrag, $TrockenLauf, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen
    try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
    foreach ($paket in $Auftrag) {
        if ($Steuerung.Abbruch) {
            $abbruch = New-Object ChocoDashboard.ResultItem
            $abbruch.Paket = $paket.Id; $abbruch.Status = 'Abgebrochen'
            $abbruch.Exitcode = '-'; $abbruch.Dauer = '-'
            $abbruch.Hinweis = 'Vom Benutzer abgebrochen'
            $ErgebnisQueue.Enqueue($abbruch)
            continue
        }

        # Eintraege aus dem Microsoft Store werden ueber winget installiert, alles andere ueber Chocolatey.
        if ($paket.PSObject.Properties.Name -contains 'Quelle' -and ($paket.Quelle -eq 'Microsoft Store' -or $paket.Quelle -eq 'winget')) {
            $sz = New-Object ChocoDashboard.ResultItem
            $sz.Paket = ('{0} ({1})' -f $paket.Id, $(if ($paket.Quelle -eq 'winget') { 'winget' } else { 'Store' }))
            if (-not (Test-StoreId ([string]$paket.Id))) {
                $sz.Status = 'FEHLER'; $sz.Exitcode = '-'; $sz.Dauer = '-'
                $sz.Hinweis = 'Ungueltige Paket-ID - nicht ausgefuehrt'
                $ErgebnisQueue.Enqueue($sz)
                continue
            }
            $quelleArg = $(if ($paket.Quelle -eq 'winget') { 'winget' } else { 'msstore' })
            $storeArgs = @('install', '--id', [string]$paket.Id, '--exact', '--source', $quelleArg, '--silent',
                           '--accept-package-agreements', '--accept-source-agreements')
            $AusgabeQueue.Enqueue('')
            $AusgabeQueue.Enqueue(('=' * 78))
            $AusgabeQueue.Enqueue(("[{0}] winget {1}" -f (Get-Date -Format 'HH:mm:ss'), ($storeArgs -join ' ')))
            $AusgabeQueue.Enqueue(('=' * 78))
            $storeStart = Get-Date
            $lauf = Invoke-StoreWinget -Argumente $storeArgs -TrockenLauf ([bool]$TrockenLauf) -AusgabeQueue $AusgabeQueue
            $storeDauer = (Get-Date) - $storeStart
            $erg = ConvertTo-StoreErgebnis -ExitCode $lauf.Code -LetzteZeile $lauf.Letzte
            $sz.Status   = $erg.Status
            $sz.Exitcode = $(if ($lauf.Code -eq 0) { '0' } else { ('0x{0:X8}' -f $lauf.Code) })
            $sz.Dauer    = ('{0:mm\:ss}' -f $storeDauer)
            $sz.Hinweis  = $erg.Hinweis
            $ErgebnisQueue.Enqueue($sz)
            $AusgabeQueue.Enqueue(("[{0}] {1} -> {2} (Exitcode {3}, {4:mm\:ss})" -f
                $(if ($erg.Status -eq 'FEHLER') { 'FEHLER' } else { 'OK' }), $sz.Paket, $erg.Status, $sz.Exitcode, $storeDauer))
            continue
        }

        $befehl = $(if ($paket.PSObject.Properties.Name -contains 'Befehl' -and $paket.Befehl) { $paket.Befehl } else { 'install' })
        $argumente = @($befehl, $paket.Id, '-y', '--acceptlicense', '--no-progress')
        if (-not [string]::IsNullOrWhiteSpace($paket.Args)) {
            $argumente += ($paket.Args -split '\s+' | Where-Object { $_ })
        }
        $kommando = 'choco ' + ($argumente -join ' ')

        $AusgabeQueue.Enqueue('')
        $AusgabeQueue.Enqueue(('=' * 78))
        $AusgabeQueue.Enqueue(("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $kommando))
        $AusgabeQueue.Enqueue(('=' * 78))

        $start = Get-Date
        $code  = 0
        $letzteZeilen = New-Object 'System.Collections.Generic.Queue[string]'

        if ($TrockenLauf) {
            $AusgabeQueue.Enqueue('[DRY-RUN] Kommando wurde NICHT ausgefuehrt.')
            $code = 0
        }
        else {
            try {
                & choco.exe @argumente 2>&1 | ForEach-Object {
                    $text = $_.ToString()
                    $AusgabeQueue.Enqueue($text)
                    $letzteZeilen.Enqueue($text)
                    while ($letzteZeilen.Count -gt 5) { $null = $letzteZeilen.Dequeue() }
                }
                $code = $LASTEXITCODE
            }
            catch {
                $AusgabeQueue.Enqueue(("[FEHLER] {0}" -f $_.Exception.Message))
                $code = -1
            }
        }

        $dauer = (Get-Date) - $start

        switch ($code) {
            0       { $status = 'OK';                    $hinweis = '' }
            1641    { $status = 'OK - Neustart noetig';  $hinweis = 'Installer hat einen Neustart angefordert (1641)' }
            3010    { $status = 'OK - Neustart noetig';  $hinweis = 'Neustart erforderlich (3010)' }
            350     { $status = 'Uebersprungen';         $hinweis = 'Paket bereits in dieser Version vorhanden (350)' }
            1604    { $status = 'Uebersprungen';         $hinweis = 'Installation ausgesetzt (1604)' }
            1605    { $status = 'Uebersprungen';         $hinweis = 'Produkt ist nicht installiert (1605)' }
            default { $status = 'FEHLER';                $hinweis = ($letzteZeilen -join ' | ') }
        }

        $zeile = New-Object ChocoDashboard.ResultItem
        $zeile.Paket    = $paket.Id
        $zeile.Status   = $status
        $zeile.Exitcode = [string]$code
        $zeile.Dauer    = ('{0:mm\:ss}' -f $dauer)
        $zeile.Hinweis  = $hinweis
        $ErgebnisQueue.Enqueue($zeile)

        $AusgabeQueue.Enqueue(("[{0}] {1} -> {2} (Exitcode {3}, {4:mm\:ss})" -f
            $(if ($status -eq 'FEHLER') { 'FEHLER' } else { 'OK' }), $paket.Id, $status, $code, $dauer))
    }
}

$updateSkript = {
    # Bereitgestellt: $AusgabeQueue, $UpdateQueue, $Katalogliste, $ListeArgumente, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen
    $AusgabeQueue.Enqueue('')
    $AusgabeQueue.Enqueue(("[{0}] choco {1}" -f (Get-Date -Format 'HH:mm:ss'), ($ListeArgumente -join ' ')))

    # 1. Was ist installiert?
    $installiert = @{}
    $zeilenList  = 0
    try {
        & choco.exe @ListeArgumente 2>&1 | ForEach-Object {
            $text = $_.ToString()
            $AusgabeQueue.Enqueue($text)
            $zeilenList++
            $teile = $text -split '\|'
            if ($teile.Count -ge 2 -and -not [string]::IsNullOrWhiteSpace($teile[0])) {
                $installiert[$teile[0].Trim().ToLower()] = $teile[1].Trim()
            }
        }
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] choco list: {0}" -f $_.Exception.Message))
    }
    $AusgabeQueue.Enqueue(("[DIAG] choco list: {0} Zeilen gelesen, {1} als Paket erkannt" -f
        $zeilenList, $installiert.Count))
    foreach ($probe in @($installiert.Keys | Sort-Object | Select-Object -First 3)) {
        $AusgabeQueue.Enqueue(("[DIAG]   installiert['{0}'] = '{1}'" -f $probe, $installiert[$probe]))
    }

    # 2. Was ist veraltet?
    $veraltet = @{}
    $AusgabeQueue.Enqueue(("[{0}] choco outdated --limit-output" -f (Get-Date -Format 'HH:mm:ss')))
    try {
        & choco.exe outdated --limit-output 2>&1 | ForEach-Object {
            $text = $_.ToString()
            $AusgabeQueue.Enqueue($text)
            $teile = $text -split '\|'
            if ($teile.Count -ge 3 -and -not [string]::IsNullOrWhiteSpace($teile[0])) {
                $veraltet[$teile[0].Trim().ToLower()] = @{
                    Verfuegbar = $teile[2].Trim()
                    Pinned     = ($teile.Count -ge 4 -and $teile[3].Trim() -eq 'true')
                }
            }
        }
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] choco outdated: {0}" -f $_.Exception.Message))
    }
    $AusgabeQueue.Enqueue(("[DIAG] choco outdated: {0} als veraltet erkannt" -f $veraltet.Count))
    foreach ($probe in @($veraltet.Keys | Sort-Object)) {
        $AusgabeQueue.Enqueue(("[DIAG]   veraltet['{0}'] -> verfuegbar '{1}', pinned {2}" -f
            $probe, $veraltet[$probe].Verfuegbar, $veraltet[$probe].Pinned))
    }

    # 3. Gegen den Katalog zusammenfuehren
    $behandelt = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($paket in $Katalogliste) {
        $schluessel = $paket.Id.ToLower()
        $zeile = New-Object ChocoDashboard.UpdateItem
        $zeile.Id   = $paket.Id
        $zeile.Name = $paket.Name

        if ($veraltet.ContainsKey($schluessel)) {
            # '?' statt leer, damit im Bild erkennbar ist ob der Wert fehlt oder die Anzeige klemmt
            $zeile.Installiert = $(if ($installiert.ContainsKey($schluessel)) { [string]$installiert[$schluessel] } else { '?' })
            $zeile.Verfuegbar  = [string]$veraltet[$schluessel].Verfuegbar
            $zeile.Zustand     = 'Update verfuegbar'
            $zeile.Reihenfolge = 1
            if ($veraltet[$schluessel].Pinned) {
                $zeile.IstWaehlbar = $false
                $zeile.Hinweis     = 'angeheftet - kein Upgrade moeglich'
            }
            else {
                $zeile.IstWaehlbar = $true
                $zeile.Hinweis     = ''
            }
        }
        elseif ($installiert.ContainsKey($schluessel)) {
            $zeile.Installiert = [string]$installiert[$schluessel]
            $zeile.Verfuegbar  = [string]$installiert[$schluessel]
            $zeile.Zustand     = 'Aktuell'
            $zeile.Reihenfolge = 2
            $zeile.IstWaehlbar = $false
            $zeile.Hinweis     = ''
        }
        else {
            $zeile.Installiert = '-'
            $zeile.Verfuegbar  = '-'
            $zeile.Zustand     = 'Nicht installiert'
            $zeile.Reihenfolge = 3
            $zeile.IstWaehlbar = $false
            $zeile.Hinweis     = 'ueber den Reiter Chocolatey einrichten'
        }
        if ($paket.PSObject.Properties.Name -contains 'IstBasis' -and $paket.IstBasis) {
            $zusatz = 'Chocolatey selbst - Basis-Werkzeug'
            $zeile.Hinweis = $(if ([string]::IsNullOrWhiteSpace($zeile.Hinweis)) { $zusatz }
                               else { "$zusatz - $($zeile.Hinweis)" })
        }

        if ($zeile.Zustand -ne 'Nicht installiert') {
            $AusgabeQueue.Enqueue(("[DIAG] {0} -> {1} inst=[{2}] verf=[{3}]" -f
                $zeile.Id, $zeile.Zustand, $zeile.Installiert, $zeile.Verfuegbar))
        }
        $UpdateQueue.Enqueue($zeile)
        $null = $behandelt.Add($schluessel)
    }

    # 4. Alles, was installiert ist aber nicht im Katalog steht - sonst blieben
    #    virtualbox, vscode, Laufzeiten und Co. im Dashboard unsichtbar.
    $alleIds = @($installiert.Keys)
    foreach ($schluessel in ($installiert.Keys | Sort-Object)) {
        if ($behandelt.Contains($schluessel)) { continue }

        $zeile = New-Object ChocoDashboard.UpdateItem
        $zeile.Id          = $schluessel
        $zeile.Name        = $schluessel
        $zeile.Installiert = [string]$installiert[$schluessel]
        $zeile.IstZusatz   = (Test-Zusatzpaket -Id $schluessel -AlleIds $alleIds)

        if ($veraltet.ContainsKey($schluessel)) {
            $zeile.Verfuegbar  = [string]$veraltet[$schluessel].Verfuegbar
            $zeile.Zustand     = 'Update verfuegbar'
            $zeile.Reihenfolge = 1
            $zeile.IstWaehlbar = (-not $veraltet[$schluessel].Pinned)
            $zeile.Hinweis     = $(if ($veraltet[$schluessel].Pinned) { 'angeheftet - nicht im Katalog' } else { 'nicht im Katalog' })
        }
        else {
            $zeile.Verfuegbar  = [string]$installiert[$schluessel]
            $zeile.Zustand     = 'Aktuell'
            $zeile.Reihenfolge = 2
            $zeile.IstWaehlbar = $false
            $zeile.Hinweis     = 'nicht im Katalog'
        }
        $UpdateQueue.Enqueue($zeile)
    }
    $AusgabeQueue.Enqueue(("[DIAG] zusaetzlich gefunden: {0} installierte Pakete ausserhalb des Katalogs" -f
        (@($installiert.Keys | Where-Object { -not $behandelt.Contains($_) }).Count)))
}

$wuSucheSkript = {
    # Bereitgestellt: $AusgabeQueue, $WuQueue, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen
    $AusgabeQueue.Enqueue('')
    $AusgabeQueue.Enqueue(("[{0}] Windows Update: Suche nach fehlenden Updates ..." -f (Get-Date -Format 'HH:mm:ss')))
    $anzahl = 0
    try {
        $sitzung = New-Object -ComObject 'Microsoft.Update.Session'
        $sucher  = $sitzung.CreateUpdateSearcher()
        $treffer = $sucher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")

        foreach ($u in $treffer.Updates) {
            $kategorieIds = @()
            $kategorie    = ''
            foreach ($k in $u.Categories) {
                $kategorieIds += [string]$k.CategoryID
                if (-not $kategorie) { $kategorie = [string]$k.Name }
            }
            $kb = ''
            foreach ($nr in $u.KBArticleIDs) { if (-not $kb) { $kb = 'KB' + [string]$nr } }

            $neustart = 'nein'
            $verhalten = [int]$u.InstallationBehavior.RebootBehavior
            if ($verhalten -eq 1) { $neustart = 'moeglich' }
            elseif ($verhalten -ge 2) { $neustart = 'ja' }

            $funktion = Test-WuFunktionsupdate -Titel ([string]$u.Title) -KategorieIds $kategorieIds

            $eintrag = New-Object ChocoDashboard.WinUpdateItem
            $eintrag.UpdateId           = [string]$u.Identity.UpdateID
            $eintrag.Kb                 = $kb
            $eintrag.Titel              = [string]$u.Title
            $eintrag.Kategorie          = $kategorie
            $eintrag.Groesse            = Format-WuGroesse -Bytes ([double]$u.MaxDownloadSize)
            $eintrag.Neustart           = $neustart
            $eintrag.IstFunktionsupdate = $funktion
            $eintrag.Gruppe             = $(if ($funktion) { 'Funktionsupdates (nicht vorgewaehlt)' } else { 'Empfohlene Updates' })
            $eintrag.IsSelected         = (-not $funktion)
            $WuQueue.Enqueue($eintrag)
            $anzahl++
        }
        $AusgabeQueue.Enqueue(("[OK] Windows Update: {0} fehlende Updates gefunden" -f $anzahl))
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] Windows Update Suche: {0}" -f $_.Exception.Message))
    }
}

$wuInstallSkript = {
    # Bereitgestellt: $AusgabeQueue, $ErgebnisQueue, $Steuerung, $Auftrag, $TrockenLauf, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen

    $name = { param($p) if ($p.Kb) { ('{0} {1}' -f $p.Kb, $p.Titel) } else { [string]$p.Titel } }

    # Der Windows Update Agent liefert nur in der eigenen Sitzung nutzbare Objekte -
    # deshalb wird hier neu gesucht und anhand der UpdateId zugeordnet.
    $gefunden = @{}
    try {
        $AusgabeQueue.Enqueue('')
        $AusgabeQueue.Enqueue(("[{0}] Windows Update: Installation von {1} Update(s) startet" -f (Get-Date -Format 'HH:mm:ss'), @($Auftrag).Count))
        $sitzung = New-Object -ComObject 'Microsoft.Update.Session'
        $sucher  = $sitzung.CreateUpdateSearcher()
        $treffer = $sucher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
        foreach ($u in $treffer.Updates) { $gefunden[[string]$u.Identity.UpdateID] = $u }
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] Windows Update Suche: {0}" -f $_.Exception.Message))
        foreach ($paket in $Auftrag) {
            $z = New-Object ChocoDashboard.ResultItem
            $z.Paket = (& $name $paket); $z.Status = 'FEHLER'; $z.Exitcode = '-'; $z.Dauer = '-'
            $z.Hinweis = 'Suche fehlgeschlagen: ' + $_.Exception.Message
            $ErgebnisQueue.Enqueue($z)
        }
        return
    }

    foreach ($paket in $Auftrag) {
        $anzeige = (& $name $paket)
        $z = New-Object ChocoDashboard.ResultItem
        $z.Paket = $anzeige

        if ($Steuerung.Abbruch) {
            $z.Status = 'Abgebrochen'; $z.Exitcode = '-'; $z.Dauer = '-'; $z.Hinweis = 'Vom Benutzer abgebrochen'
            $ErgebnisQueue.Enqueue($z)
            continue
        }
        if (-not $gefunden.ContainsKey([string]$paket.UpdateId)) {
            $z.Status = 'Uebersprungen'; $z.Exitcode = '-'; $z.Dauer = '-'
            $z.Hinweis = 'Nicht mehr verfuegbar (bereits installiert oder zurueckgezogen)'
            $ErgebnisQueue.Enqueue($z)
            continue
        }

        $u = $gefunden[[string]$paket.UpdateId]
        $AusgabeQueue.Enqueue('')
        $AusgabeQueue.Enqueue(('=' * 78))
        $AusgabeQueue.Enqueue(("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $anzeige))
        $AusgabeQueue.Enqueue(('=' * 78))

        $start     = Get-Date
        $code      = 4
        $hr        = 0
        $neustart  = $false
        $fehlerText = ''

        if ($TrockenLauf) {
            $AusgabeQueue.Enqueue('[DRY-RUN] Update wurde NICHT heruntergeladen oder installiert.')
            $code = 2
        }
        else {
            try {
                if (-not $u.EulaAccepted) { $u.AcceptEula() }
                $sammlung = New-Object -ComObject 'Microsoft.Update.UpdateColl'
                $null = $sammlung.Add($u)

                $weiter = $true
                if (-not $u.IsDownloaded) {
                    $AusgabeQueue.Enqueue('Download ...')
                    $lader = $sitzung.CreateUpdateDownloader()
                    $lader.Updates = $sammlung
                    $dl = $lader.Download()
                    if ([int]$dl.ResultCode -ne 2) {
                        $weiter = $false
                        $hr = [int]$dl.HResult
                        $fehlerText = 'Download fehlgeschlagen'
                    }
                }
                if ($weiter) {
                    $AusgabeQueue.Enqueue('Installation ...')
                    $installer = $sitzung.CreateUpdateInstaller()
                    $installer.Updates = $sammlung
                    $installer.AllowSourcePrompts = $false
                    $installer.ForceQuiet = $true
                    $ir = $installer.Install()
                    $code     = [int]$ir.ResultCode
                    $hr       = [int]$ir.HResult
                    $neustart = [bool]$ir.RebootRequired
                }
            }
            catch {
                $hr = [int]$_.Exception.HResult
                $fehlerText = $_.Exception.Message
                $AusgabeQueue.Enqueue(("[FEHLER] {0}" -f $_.Exception.Message))
            }
        }

        $dauer = (Get-Date) - $start
        $erg = ConvertTo-WuErgebnis -ResultCode $code -HResult $hr -Neustart $neustart
        if ($fehlerText) {
            $erg.Status  = 'FEHLER'
            $erg.Hinweis = ("{0} ({1})" -f $fehlerText, ('0x{0:X8}' -f $hr))
        }

        $z.Status   = $erg.Status
        $z.Exitcode = [string]$code
        $z.Dauer    = ('{0:mm\:ss}' -f $dauer)
        $z.Hinweis  = $erg.Hinweis
        $ErgebnisQueue.Enqueue($z)

        $AusgabeQueue.Enqueue(("[{0}] {1} -> {2} (ResultCode {3}, {4:mm\:ss})" -f
            $(if ($erg.Status -eq 'FEHLER') { 'FEHLER' } else { 'OK' }), $anzeige, $erg.Status, $code, $dauer))
    }
}

$storeListeSkript = {
    # Bereitgestellt: $AusgabeQueue, $StoreQueue, $HilfsFunktionen, $Modus ('Pruefen'|'Suche'), $Suchbegriff, $BekannteIds
    Invoke-Expression -Command $HilfsFunktionen
    # Ohne Konsole (EXE mit -noConsole) kann das Setzen fehlschlagen - dann bleibt die Standardcodierung.
    try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

    $holen = {
        param($argumente)
        $roh = New-Object 'System.Collections.Generic.List[string]'
        & winget.exe @argumente 2>&1 | ForEach-Object { $roh.Add((ConvertTo-StoreZeile ($_.ToString()))) }
        return ,$roh.ToArray()
    }
    $erzeuge = {
        param($zeile, $zustand, $reihenfolge, $quelle)
        $e = New-Object ChocoDashboard.StoreItem
        $e.Quelle = $quelle
        $e.Id = [string]$zeile.Id; $e.Name = [string]$zeile.Name
        $e.Version = [string]$zeile.Version; $e.Verfuegbar = [string]$zeile.Verfuegbar
        $e.Zustand = $zustand; $e.Reihenfolge = $reihenfolge
        $e.IsSelected = ($zustand -eq 'Update verfuegbar')
        return $e
    }
    $diag = {
        param($titel, $zeilen, $anzahl)
        $AusgabeQueue.Enqueue(("[DIAG] {0}: {1} Zeilen gelesen, {2} Eintraege erkannt" -f $titel, @($zeilen).Count, $anzahl))
        foreach ($probe in @($zeilen | Where-Object { -not (Test-StoreRauschen $_) } | Select-Object -First 3)) {
            $AusgabeQueue.Enqueue(("[DIAG]   {0}" -f $probe))
        }
    }

    # Quellen: Microsoft Store (msstore) und winget-Community-Katalog (winget)
    $quellen = @(
        @{ Name = 'Microsoft Store'; Arg = 'msstore' },
        @{ Name = 'winget';          Arg = 'winget' }
    )
    try {
        $AusgabeQueue.Enqueue('')
        $gesehen = @{}
        foreach ($q in $quellen) {
            if ($Modus -eq 'Pruefen') {
                $AusgabeQueue.Enqueue(("[{0}] winget upgrade --source {1}" -f (Get-Date -Format 'HH:mm:ss'), $q.Arg))
                $up = & $holen @('upgrade', '--source', $q.Arg, '--accept-source-agreements')
                $upZeilen = @(ConvertFrom-WingetTabelle -Zeilen $up)
                & $diag ('upgrade ' + $q.Arg) $up $upZeilen.Count
                foreach ($z in $upZeilen) {
                    if ($gesehen.ContainsKey($z.Id.ToLower())) { continue }
                    $gesehen[$z.Id.ToLower()] = $true
                    $StoreQueue.Enqueue((& $erzeuge $z 'Update verfuegbar' 1 $q.Name))
                }

                $AusgabeQueue.Enqueue(("[{0}] winget list --source {1}" -f (Get-Date -Format 'HH:mm:ss'), $q.Arg))
                $li = & $holen @('list', '--source', $q.Arg, '--accept-source-agreements')
                $liZeilen = @(ConvertFrom-WingetTabelle -Zeilen $li)
                & $diag ('list ' + $q.Arg) $li $liZeilen.Count
                foreach ($z in $liZeilen) {
                    if ($gesehen.ContainsKey($z.Id.ToLower())) { continue }
                    $gesehen[$z.Id.ToLower()] = $true
                    $StoreQueue.Enqueue((& $erzeuge $z 'Installiert' 2 $q.Name))
                }
            }
            else {
                $AusgabeQueue.Enqueue(("[{0}] winget search --query '{1}' --source {2}" -f (Get-Date -Format 'HH:mm:ss'), $Suchbegriff, $q.Arg))
                $se = & $holen @('search', '--query', $Suchbegriff, '--source', $q.Arg, '--accept-source-agreements')
                $seZeilen = @(ConvertFrom-WingetTabelle -Zeilen $se)
                & $diag ('search ' + $q.Arg) $se $seZeilen.Count
                foreach ($z in $seZeilen) {
                    if (@($BekannteIds) -contains $z.Id) { continue }
                    if ($gesehen.ContainsKey($z.Id.ToLower())) { continue }
                    $gesehen[$z.Id.ToLower()] = $true
                    $StoreQueue.Enqueue((& $erzeuge $z 'Suchergebnis' 0 $q.Name))
                }
            }
        }
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] winget: {0}" -f $_.Exception.Message))
    }
}

$storeAktionSkript = {
    # Bereitgestellt: $AusgabeQueue, $ErgebnisQueue, $Steuerung, $Auftrag, $TrockenLauf, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen
    try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

    foreach ($p in $Auftrag) {
        $z = New-Object ChocoDashboard.ResultItem
        $z.Paket = ('{0} ({1})' -f $p.Name, $p.Id)

        if ($Steuerung.Abbruch) {
            $z.Status = 'Abgebrochen'; $z.Exitcode = '-'; $z.Dauer = '-'; $z.Hinweis = 'Vom Benutzer abgebrochen'
            $ErgebnisQueue.Enqueue($z)
            continue
        }
        $befehl = [string]$p.Befehl
        if (-not (Test-StoreId ([string]$p.Id)) -or (@('install', 'upgrade', 'uninstall') -notcontains $befehl)) {
            $z.Status = 'FEHLER'; $z.Exitcode = '-'; $z.Dauer = '-'
            $z.Hinweis = 'Ungueltige Paket-ID oder Aktion - nicht ausgefuehrt'
            $ErgebnisQueue.Enqueue($z)
            continue
        }

        # Argumente als Feld, nie als zusammengesetzte Zeichenkette
        $quelleArg = $(if ([string]$p.Quelle -eq 'winget') { 'winget' } else { 'msstore' })
        $argumente = @($befehl, '--id', [string]$p.Id, '--exact', '--source', $quelleArg, '--silent')
        if ($befehl -ne 'uninstall') { $argumente += @('--accept-package-agreements', '--accept-source-agreements') }

        $AusgabeQueue.Enqueue('')
        $AusgabeQueue.Enqueue(('=' * 78))
        $AusgabeQueue.Enqueue(("[{0}] winget {1}" -f (Get-Date -Format 'HH:mm:ss'), ($argumente -join ' ')))
        $AusgabeQueue.Enqueue(('=' * 78))

        $start = Get-Date
        $lauf  = Invoke-StoreWinget -Argumente $argumente -TrockenLauf ([bool]$TrockenLauf) -AusgabeQueue $AusgabeQueue
        $dauer = (Get-Date) - $start
        $code  = $lauf.Code
        $erg   = ConvertTo-StoreErgebnis -ExitCode $code -LetzteZeile $lauf.Letzte

        $z.Status   = $erg.Status
        $z.Exitcode = $(if ($code -eq 0) { '0' } else { ('0x{0:X8}' -f $code) })
        $z.Dauer    = ('{0:mm\:ss}' -f $dauer)
        $z.Hinweis  = $erg.Hinweis
        $ErgebnisQueue.Enqueue($z)

        $AusgabeQueue.Enqueue(("[{0}] {1} -> {2} (Exitcode {3}, {4:mm\:ss})" -f
            $(if ($erg.Status -eq 'FEHLER') { 'FEHLER' } else { 'OK' }), $z.Paket, $erg.Status, $z.Exitcode, $dauer))
    }
}

$statusSkript = {
    # Bereitgestellt: $AusgabeQueue, $StatusQueue, $ListeArgumente, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen
    $AusgabeQueue.Enqueue(("[{0}] choco {1} (Installationsstand)" -f
        (Get-Date -Format 'HH:mm:ss'), ($ListeArgumente -join ' ')))
    $gefunden = New-Object 'System.Collections.Generic.List[object]'
    try {
        & choco.exe @ListeArgumente 2>&1 | ForEach-Object {
            $text = $_.ToString()
            $teile = $text -split '\|'
            if ($teile.Count -ge 2 -and -not [string]::IsNullOrWhiteSpace($teile[0])) {
                $eintrag = New-Object ChocoDashboard.InstalledItem
                $eintrag.Id      = $teile[0].Trim()
                $eintrag.Version = $teile[1].Trim()
                $gefunden.Add($eintrag)
            }
            else { $AusgabeQueue.Enqueue($text) }
        }
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] choco list: {0}" -f $_.Exception.Message))
    }
    # Erst wenn alle Ids bekannt sind, laesst sich entscheiden was ein Zusatzpaket ist.
    $alleIds = @($gefunden | ForEach-Object { $_.Id })
    foreach ($eintrag in $gefunden) {
        $eintrag.IstZusatz = (Test-Zusatzpaket -Id $eintrag.Id -AlleIds $alleIds)
        $StatusQueue.Enqueue($eintrag)
    }
    $erkannt = $gefunden.Count
    $AusgabeQueue.Enqueue(("[OK] Installationsstand: {0} Pakete auf dem Rechner" -f $erkannt))
}

$onlineSkript = {
    # Bereitgestellt: $AusgabeQueue, $OnlineQueue, $SuchArgumente, $BekannteIds, $StoreBegriff, $HilfsFunktionen
    Invoke-Expression -Command $HilfsFunktionen
    try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
    $AusgabeQueue.Enqueue('')
    $AusgabeQueue.Enqueue(("[{0}] choco {1}" -f (Get-Date -Format 'HH:mm:ss'), ($SuchArgumente -join ' ')))
    try {
        & choco.exe @SuchArgumente 2>&1 | ForEach-Object {
            $text = $_.ToString()
            $teile = $text -split '\|'
            if ($teile.Count -ge 2 -and -not [string]::IsNullOrWhiteSpace($teile[0])) {
                $id = $teile[0].Trim()
                if (-not $BekannteIds.Contains($id.ToLower())) {
                    $treffer = New-Object ChocoDashboard.PackageItem
                    $treffer.Id          = $id
                    $treffer.Name        = $id
                    $treffer.Category    = 'Online-Treffer'
                    $treffer.Version     = $teile[1].Trim()
                    $treffer.Description = ("Version {0} - aus dem Chocolatey-Online-Katalog" -f $teile[1].Trim())
                    $treffer.Args        = ''
                    $treffer.IstOnline   = $true
                    $OnlineQueue.Enqueue($treffer)
                }
            }
            else {
                $AusgabeQueue.Enqueue($text)
            }
        }
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] choco search: {0}" -f $_.Exception.Message))
    }

    # Weitere Quellen: Microsoft Store und winget (nur bei Suchbegriff und vorhandenem winget)
    if (-not [string]::IsNullOrWhiteSpace($StoreBegriff)) {
        $gemeldet = New-Object 'System.Collections.Generic.HashSet[string]'
        foreach ($q in @(@{ Name = 'Microsoft Store'; Arg = 'msstore' }, @{ Name = 'winget'; Arg = 'winget' })) {
            try {
                $AusgabeQueue.Enqueue(("[{0}] winget search --query '{1}' --source {2}" -f (Get-Date -Format 'HH:mm:ss'), $StoreBegriff, $q.Arg))
                $roh = New-Object 'System.Collections.Generic.List[string]'
                & winget.exe @('search', '--query', $StoreBegriff, '--source', $q.Arg, '--accept-source-agreements') 2>&1 |
                    ForEach-Object { $roh.Add((ConvertTo-StoreZeile ($_.ToString()))) }
                $storeZeilen = @(ConvertFrom-WingetTabelle -Zeilen $roh.ToArray())
                $AusgabeQueue.Enqueue(("[DIAG] winget search {0}: {1} Zeilen gelesen, {2} Eintraege erkannt" -f $q.Arg, $roh.Count, $storeZeilen.Count))
                foreach ($z in $storeZeilen) {
                    if ($BekannteIds.Contains($z.Id.ToLower())) { continue }
                    if (-not $gemeldet.Add($z.Id.ToLower())) { continue }
                    $st = New-Object ChocoDashboard.PackageItem
                    $st.Id          = [string]$z.Id
                    $st.Name        = [string]$z.Name
                    $st.Category    = 'Online-Treffer'
                    $st.Version     = [string]$z.Version
                    $st.Description = ("Version {0} - aus {1}" -f $z.Version, $q.Name)
                    $st.Args        = ''
                    $st.IstOnline   = $true
                    $st.Quelle      = $q.Name
                    $OnlineQueue.Enqueue($st)
                }
            }
            catch {
                $AusgabeQueue.Enqueue(("[FEHLER] winget search {0}: {1}" -f $q.Arg, $_.Exception.Message))
            }
        }
    }
}

$upgradeSkript = {
    # Bereitgestellt: $AusgabeQueue, $TrockenLauf
    $AusgabeQueue.Enqueue('')
    $AusgabeQueue.Enqueue(("[{0}] choco upgrade all -y --acceptlicense --no-progress" -f (Get-Date -Format 'HH:mm:ss')))
    if ($TrockenLauf) {
        $AusgabeQueue.Enqueue('[DRY-RUN] Kommando wurde NICHT ausgefuehrt.')
        return
    }
    try {
        & choco.exe upgrade all -y --acceptlicense --no-progress 2>&1 | ForEach-Object {
            $AusgabeQueue.Enqueue($_.ToString())
        }
        $AusgabeQueue.Enqueue(("[OK] choco upgrade all beendet (Exitcode {0})" -f $LASTEXITCODE))
    }
    catch {
        $AusgabeQueue.Enqueue(("[FEHLER] {0}" -f $_.Exception.Message))
    }
}

# ---------------------------------------------------------------------------
# 7. Ereignisse
# ---------------------------------------------------------------------------

$txtSuche.Add_TextChanged({
    $script:Suchtext = $txtSuche.Text
    $script:View.Refresh()
})

$btnSucheLeeren.Add_Click({ $txtSuche.Text = '' })

$cmbKategorie.Add_SelectionChanged({
    if ($null -ne $cmbKategorie.SelectedItem) {
        $script:Kategorie = [string]$cmbKategorie.SelectedItem
        $script:View.Refresh()
    }
})

$chkNurAusgewaehlt.Add_Checked({   $script:NurAusgewaehlte = $true;  $script:View.Refresh() })
$chkNurAusgewaehlt.Add_Unchecked({ $script:NurAusgewaehlte = $false; $script:View.Refresh() })

# Eine Einstellung fuer beide Reiter, damit die Ansichten nicht auseinanderlaufen.
$zusatzUmschalten = {
    $script:ZusatzZeigen = [bool]$chkZusatz.IsChecked
    $script:View.Refresh()
    $script:UpdateView.Refresh()
    Update-Auswahlanzeige
}
$chkZusatz.Add_Checked($zusatzUmschalten)
$chkZusatz.Add_Unchecked($zusatzUmschalten)

# Anhaken per Leertaste auf dem markierten Eintrag
$lstPakete.Add_PreviewKeyDown({
    param($absender, $e)
    if ($e.Key -eq [System.Windows.Input.Key]::Space) {
        $treffer = @($lstPakete.SelectedItems)
        if ($treffer.Count -gt 0) {
            # Sind alle markierten Eintraege bereits angehakt, wird abgehakt - sonst angehakt.
            $alleAn = @($treffer | Where-Object { $_.IsSelected }).Count -eq $treffer.Count
            foreach ($t in $treffer) { $t.IsSelected = -not $alleAn }
            Update-Auswahlanzeige
            $e.Handled = $true
        }
    }
})

$btnAlleAb.Add_Click({
    foreach ($it in $script:Items) { $it.IsSelected = $false }
    Update-Auswahlanzeige
    if ($script:NurAusgewaehlte) { $script:View.Refresh() }
})

# Bundle-Buttons dynamisch aus dem Katalog
foreach ($bundle in @($katalog.bundles)) {
    $btn = New-Object System.Windows.Controls.Button
    $btn.Content = $bundle.name
    $btn.ToolTip = ("{0}`n{1} Pakete: {2}" -f $bundle.description, $bundle.packages.Count, ($bundle.packages -join ', '))
    $btn.Tag     = @($bundle.packages)
    $null = $btn.Add_Click({
        param($absender, $e)
        $ids = @($absender.Tag)
        $unbekannt = @()
        foreach ($id in $ids) {
            $treffer = $script:Items | Where-Object { $_.Id -eq $id }
            if ($treffer) { $treffer.IsSelected = $true } else { $unbekannt += $id }
        }
        Update-Auswahlanzeige
        if ($script:NurAusgewaehlte) { $script:View.Refresh() }
        if ($unbekannt.Count -gt 0) {
            Show-Hinweis -Text ("Diese Bundle-Pakete stehen nicht im Katalog:`n{0}" -f ($unbekannt -join ', ')) -Symbol 'Warning'
        }
    })
    $null = $pnlBundles.Children.Add($btn)
}

$btnInstallieren.Add_Click({
    if (-not $chocoDa) {
        Show-Hinweis -Text 'Chocolatey ist auf diesem Rechner nicht installiert.' -Symbol 'Warning'
        return
    }
    $auswahl = @($script:Items | Where-Object { $_.IsSelected })
    if ($auswahl.Count -eq 0) {
        Show-Hinweis -Text 'Es ist kein Paket ausgewählt.' -Symbol 'Warning'
        return
    }

    $namen = ($auswahl | ForEach-Object { if ($_.Quelle -eq 'Microsoft Store') { $_.Name + ' (Store)' } elseif ($_.Quelle -eq 'winget') { $_.Name + ' (winget)' } else { $_.Name } }) -join ', '

    if ($script:Modus -eq 'Deinstall') {
        # Meldung bewusst vorher zusammenbauen: steht der Formatausdruck direkt in der
        # Methodenklammer, trennt das Komma dort Argumente statt Array-Elemente - dann
        # bekommt -f zu wenige Werte und wirft.
        $meldung = ("{0} Paket(e) DEINSTALLIEREN?`n`n{1}`n`n" +
                    "Achtung: Es wird mit --remove-dependencies deinstalliert. Dabei koennen auch " +
                    "Abhaengigkeiten entfernt werden, die andere Software noch benoetigt. " +
                    "Was tatsaechlich entfernt wurde, steht anschliessend im Log.") -f $auswahl.Count, $namen
        $frage = [System.Windows.MessageBox]::Show(
            $meldung, 'Deinstallation starten', 'YesNo', 'Warning')
        if ($frage -ne 'Yes') { return }

        $script:Ergebnisse.Clear()
        $tabHaupt.SelectedItem = $tabLog
        Add-LogZeile ''
        Add-LogZeile ("### Deinstallation gestartet - {0} Paket(e): {1}" -f
            $auswahl.Count, (($auswahl | ForEach-Object { $_.Id }) -join ', '))

        $auftrag = $auswahl | ForEach-Object {
            [PSCustomObject]@{ Id = $_.Id; Name = $_.Name; Args = '--remove-dependencies'; Befehl = 'uninstall' }
        }
        Start-Hintergrundjob -Skript $installSkript -Aktion 'Install' -Schritte $auswahl.Count -Variablen @{
            Auftrag     = $auftrag
            TrockenLauf = [bool]$DryRun
        }
        return
    }

    $frage = [System.Windows.MessageBox]::Show(
        ("{0} Paket(e) installieren?`n`n{1}" -f $auswahl.Count, $namen),
        'Installation starten', 'YesNo', 'Question')
    if ($frage -ne 'Yes') { return }

    $script:Ergebnisse.Clear()
    $tabHaupt.SelectedItem = $tabLog

    Add-LogZeile ''
    Add-LogZeile ("### Installation gestartet - {0} Paket(e): {1}" -f
        $auswahl.Count, (($auswahl | ForEach-Object { $_.Id }) -join ', '))

    # Einfache Kopie fuer den Runspace - keine UI-gebundenen Objekte hinueberreichen
    $auftrag = $auswahl | ForEach-Object {
        [PSCustomObject]@{ Id = $_.Id; Name = $_.Name; Args = $_.Args; Quelle = $_.Quelle }
    }

    Start-Hintergrundjob -Skript $installSkript -Aktion 'Install' -Schritte $auswahl.Count -Variablen @{
        Auftrag     = $auftrag
        TrockenLauf = [bool]$DryRun
    }
})

$btnUpgradeAll.Add_Click({
    $frage = [System.Windows.MessageBox]::Show(
        "'choco upgrade all' aktualisiert ALLE über Chocolatey installierten Pakete auf diesem Rechner - " +
        "auch solche, die nicht aus diesem Dashboard stammen.`n`nFortfahren?",
        'Alle aktualisieren', 'YesNo', 'Warning')
    if ($frage -ne 'Yes') { return }
    $tabHaupt.SelectedItem = $tabLog
    Start-Hintergrundjob -Skript $upgradeSkript -Aktion 'UpgradeAll' -Schritte 1 -Variablen @{
        TrockenLauf = [bool]$DryRun
    }
})

$btnAbbrechen.Add_Click({
    $script:Steuerung.Abbruch = $true
    Add-LogZeile '[HINWEIS] Abbruch angefordert - es wird nach dem aktuell laufenden Paket gestoppt.'
    $btnAbbrechen.IsEnabled = $false
})

$btnLogOeffnen.Add_Click({
    if (Test-Path -LiteralPath $script:LogDatei) {
        Start-Process -FilePath 'notepad.exe' -ArgumentList ('"{0}"' -f $script:LogDatei)
    }
    else {
        Show-Hinweis -Text 'Es wurde noch nichts protokolliert.' -Symbol 'Warning'
    }
})

# ---------------------------------------------------------------------------
# 7b. Update-Reiter und Online-Katalog
# ---------------------------------------------------------------------------

# Ermittelt im Hintergrund, welche Katalog-Pakete auf dem Rechner installiert sind.
function Start-Statusabfrage {
    if (-not $chocoDa) { return }
    # Zuvor ergaenzte Fremdpakete entfernen, sonst bleiben Karteileichen stehen
    foreach ($alt in @($script:Items | Where-Object { $_.Category -eq 'Installiert, nicht im Katalog' })) {
        $null = $script:Items.Remove($alt)
    }
    foreach ($it in $script:Items) { $it.IstInstalliert = $false; $it.InstallierteVersion = '' }
    $listeArgumente = @('list', '--limit-output')
    if ($script:ChocoHauptversion -lt 2) { $listeArgumente += '--local-only' }
    Start-Hintergrundjob -Skript $statusSkript -Aktion 'Status' -Schritte 1 -Variablen @{
        ListeArgumente = $listeArgumente
    }
}

function Start-Updatepruefung {
    if (-not $chocoDa) { return }
    $script:Updates.Clear()
    $txtUpdateInfo.Text = 'Pruefung laeuft ...'

    # choco 2.x listet mit "list" lokal; aeltere Staende brauchen --local-only
    $listeArgumente = @('list', '--limit-output')
    if ($script:ChocoHauptversion -lt 2) { $listeArgumente += '--local-only' }

    # Chocolatey selbst steht nicht im Katalog, muss aber aktualisierbar sein.
    $katalogliste = @([PSCustomObject]@{
        Id = 'chocolatey'; Name = 'Chocolatey (Paketverwaltung)'; IstBasis = $true })
    $katalogliste += $script:Items |
        Where-Object { -not $_.IstOnline } |
        ForEach-Object { [PSCustomObject]@{ Id = $_.Id; Name = $_.Name; IstBasis = $false } }

    Start-Hintergrundjob -Skript $updateSkript -Aktion 'Update' -Schritte 1 -Variablen @{
        Katalogliste   = @($katalogliste)
        ListeArgumente = $listeArgumente
    }
}

function Start-Onlinesuche {
    param([switch]$Weiter)

    if (-not $chocoDa) { return }
    if (-not $Weiter) {
        $script:OnlineSeite = 0
        foreach ($alt in @($script:Items | Where-Object { $_.IstOnline })) {
            $null = $script:Items.Remove($alt)
        }
    }

    $argumente = @('search')
    if (-not [string]::IsNullOrWhiteSpace($script:OnlineBegriff)) { $argumente += $script:OnlineBegriff }
    $argumente += @('--limit-output', '--page', [string]$script:OnlineSeite, '--page-size', '50')
    if ([string]::IsNullOrWhiteSpace($script:OnlineBegriff)) { $argumente += '--order-by-popularity' }

    $bekannt = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($vorhanden in $script:Items) { $null = $bekannt.Add($vorhanden.Id.ToLower()) }

    # Store nur bei der ersten Seite einer Suche mit Begriff; "Stoebern" und "Mehr laden" bleiben bei Chocolatey.
    $storeBegriff = ''
    if (-not $Weiter -and $script:WingetDa -and (Test-StoreSuchbegriff $script:OnlineBegriff)) { $storeBegriff = $script:OnlineBegriff }

    $txtOnlineInfo.Text = 'Suche laeuft ...'
    $script:OnlineSeite = $script:OnlineSeite + 1

    Start-Hintergrundjob -Skript $onlineSkript -Aktion 'Online' -Schritte 1 -Variablen @{
        SuchArgumente = $argumente
        BekannteIds   = $bekannt
        StoreBegriff  = $storeBegriff
    }
}

# Erfolgreich installierte Online-Pakete dauerhaft in den Katalog uebernehmen.
function Add-KatalogEintraege {
    $erfolgreich = @($script:Ergebnisse | Where-Object { $_.Status -like 'OK*' } | ForEach-Object { $_.Paket })
    # Store-Treffer gehoeren nicht in packages.json (reiner Chocolatey-Katalog)
    $neue = @($script:Items | Where-Object { $_.IstOnline -and $_.Quelle -ne 'Microsoft Store' -and $_.Quelle -ne 'winget' -and $erfolgreich -contains $_.Id })
    if ($neue.Count -eq 0) { return }

    try {
        $roh = Get-Content -LiteralPath $CatalogPath -Raw -Encoding UTF8 | ConvertFrom-Json
        Copy-Item -LiteralPath $CatalogPath -Destination ("{0}.bak" -f $CatalogPath) -Force

        $liste = New-Object 'System.Collections.Generic.List[object]'
        foreach ($vorhanden in @($roh.packages)) { $liste.Add($vorhanden) }

        foreach ($neu in $neue) {
            $liste.Add([PSCustomObject]@{
                id          = $neu.Id
                name        = $neu.Name
                category    = 'Online hinzugefuegt'
                description = $neu.Description
            })
            $neu.IstOnline = $false
            $neu.Category  = 'Online hinzugefuegt'
        }
        $roh.packages = $liste.ToArray()
        $roh | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $CatalogPath -Encoding UTF8

        $script:KatalogGeaendert = $true
        Add-LogZeile ("[OK] {0} Paket(e) in den Katalog uebernommen: {1}" -f
            $neue.Count, (($neue | ForEach-Object { $_.Id }) -join ', '))
        $script:View.Refresh()
    }
    catch {
        Add-LogZeile ("[FEHLER] Katalog konnte nicht ergaenzt werden: {0}" -f $_.Exception.Message)
    }
}

$btnOutdated.Add_Click({
    $script:UpdatesGeprueft = $true
    Start-Updatepruefung
})

$btnUpgradeAuswahl.Add_Click({
    $auswahl = @($script:Updates | Where-Object { $_.IsSelected -and $_.IstWaehlbar })
    if ($auswahl.Count -eq 0) {
        Show-Hinweis -Text 'Es ist kein Paket zum Aktualisieren ausgewählt.' -Symbol 'Warning'
        return
    }
    $script:Ergebnisse.Clear()
    $tabHaupt.SelectedItem = $tabLog
    Add-LogZeile ''
    Add-LogZeile ("### Update gestartet - {0} Paket(e): {1}" -f
        $auswahl.Count, (($auswahl | ForEach-Object { $_.Id }) -join ', '))

    $auftrag = $auswahl | ForEach-Object {
        [PSCustomObject]@{ Id = $_.Id; Name = $_.Name; Args = ''; Befehl = 'upgrade' }
    }
    Start-Hintergrundjob -Skript $installSkript -Aktion 'Install' -Schritte $auswahl.Count -Variablen @{
        Auftrag     = $auftrag
        TrockenLauf = [bool]$DryRun
    }
})

# Automatik: beim ersten Oeffnen des Update-Reiters einmal pruefen.
# SelectionChanged blubbert aus der ListView hoch - daher die Herkunft pruefen.
$tabHaupt.Add_SelectionChanged({
    param($absender, $e)
    # SelectionChanged blubbert aus den Listen hoch - nur auf das TabControl reagieren
    if ($e.OriginalSource -ne $tabHaupt) { return }

    # Die Fussleiste gehoert ausschliesslich zur Installieren-Liste. In den uebrigen
    # Reitern wuerde ihr Knopf so aussehen, als gaelte er fuer die dortige Ansicht.
    $brdFuss.Visibility = $(if ($tabHaupt.SelectedItem -eq $tabInstallieren) {
        [System.Windows.Visibility]::Visible } else { [System.Windows.Visibility]::Collapsed })

    if ($tabHaupt.SelectedItem -eq $tabWindows) { Update-WuNeustartHinweis }
    if ($tabHaupt.SelectedItem -eq $tabStore) { Update-StoreHinweis }

    # Automatik nur, wenn gerade kein Job laeuft - sonst beim naechsten Oeffnen.
    if ($null -ne $script:Handle -and -not $script:Handle.IsCompleted) { return }

    if ($tabHaupt.SelectedItem -eq $tabUpdates) {
        if ($script:UpdatesGeprueft -or -not $chocoDa) { return }
        $script:UpdatesGeprueft = $true
        Start-Updatepruefung
        return
    }

    if ($tabHaupt.SelectedItem -eq $tabWindows) {
        if ($script:WuGeprueft) { return }
        $script:WuGeprueft = $true
        Start-WuSuche
    }

    if ($tabHaupt.SelectedItem -eq $tabStore) {
        if ($script:StoreGeprueft -or -not $script:WingetDa) { return }
        $script:StoreGeprueft = $true
        Start-StorePruefung
    }
})

$btnOnlineSuche.Add_Click({
    $script:OnlineBegriff = $txtOnline.Text.Trim()
    if ([string]::IsNullOrWhiteSpace($script:OnlineBegriff)) {
        Show-Hinweis -Text 'Bitte einen Suchbegriff eingeben oder "Stöbern" verwenden.' -Symbol 'Warning'
        return
    }
    Start-Onlinesuche
})

$btnOnlineStoebern.Add_Click({
    $script:OnlineBegriff = ''
    $txtOnline.Text = ''
    Start-Onlinesuche
})

$btnOnlineMehr.Add_Click({ Start-Onlinesuche -Weiter })

$btnOnlineLeeren.Add_Click({
    foreach ($alt in @($script:Items | Where-Object { $_.IstOnline })) { $null = $script:Items.Remove($alt) }
    $script:OnlineSeite = 0
    $btnOnlineMehr.IsEnabled = $false
    $txtOnlineInfo.Text = ''
    Update-Auswahlanzeige
})

# Klick auf einen "Info"-Knopf in einer Zeile -> Paketseite im Browser
$infoHandler = [System.Windows.RoutedEventHandler] {
    param($absender, $e)
    $quelle = $e.OriginalSource
    if ($quelle -is [System.Windows.Controls.Button] -and $null -ne $quelle.Tag) {
        Open-Paketseite -Id ([string]$quelle.Tag)
        $e.Handled = $true
    }
}
$lstPakete.AddHandler([System.Windows.Controls.Button]::ClickEvent, $infoHandler)
$lstUpdates.AddHandler([System.Windows.Controls.Button]::ClickEvent, $infoHandler)

# ---------------------------------------------------------------------------
# 7c. Windows-Updates (Windows Update Agent, ohne Zusatzmodul)
# ---------------------------------------------------------------------------

# Ausstehender Neustart laut Windows (Komponentenwartung bzw. Windows Update).
function Test-NeustartAusstehend {
    $schluessel = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending',
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired')
    foreach ($k in $schluessel) {
        if (Test-Path -LiteralPath $k) { return $true }
    }
    return $false
}

function Update-WuNeustartHinweis {
    $brdWuReboot.Visibility = $(if (Test-NeustartAusstehend) {
        [System.Windows.Visibility]::Visible } else { [System.Windows.Visibility]::Collapsed })
}

function Start-WuSuche {
    $script:WuUpdates.Clear()
    $txtWuInfo.Text = 'Suche läuft - das kann bis zu einer Minute dauern ...'
    Update-WuNeustartHinweis
    Start-Hintergrundjob -Skript $wuSucheSkript -Aktion 'WuSuche' -Schritte 1 -Variablen @{}
}

function Start-WuInstallation {
    param(
        [Parameter(Mandatory = $true)][object[]]$Auswahl,
        [bool]$OhneFunktionsupdates = $false
    )

    if ($Auswahl.Count -eq 0) {
        Show-Hinweis -Text 'Es ist kein Windows-Update zum Installieren ausgewählt.' -Symbol 'Warning'
        return
    }

    $zeilen = (($Auswahl | Select-Object -First 8 | ForEach-Object { '- ' + $_.Titel }) -join "`n")
    if ($Auswahl.Count -gt 8) { $zeilen += ("`n- ... und {0} weitere" -f ($Auswahl.Count - 8)) }
    $zusatz = $(if ($OhneFunktionsupdates) { "`n- Funktionsupdates sind nicht enthalten." } else { '' })

    # Meldung vorher bauen: -f direkt in der Methodenklammer wuerde das Komma als
    # Argumenttrenner lesen und werfen.
    $meldung = ("{0} Windows-Update(s) installieren?`n`n{1}`n`nHinweise:`n" +
                "- Es wird NICHT automatisch neu gestartet.`n" +
                "- Die Installation kann mehrere Minuten dauern.{2}") -f $Auswahl.Count, $zeilen, $zusatz
    $frage = [System.Windows.MessageBox]::Show($meldung, 'Windows-Updates installieren', 'YesNo', 'Question')
    if ($frage -ne 'Yes') { return }

    $script:Ergebnisse.Clear()
    Add-LogZeile ''
    Add-LogZeile ("### Windows-Updates gestartet - {0} Update(s)" -f $Auswahl.Count)

    $auftrag = $Auswahl | ForEach-Object {
        [PSCustomObject]@{ UpdateId = $_.UpdateId; Kb = $_.Kb; Titel = $_.Titel }
    }
    $script:WuSchritte = $Auswahl.Count
    $txtWuInfo.Text = ("Installation läuft: 0 von {0} abgeschlossen" -f $script:WuSchritte)
    Start-Hintergrundjob -Skript $wuInstallSkript -Aktion 'WuInstall' -Schritte $Auswahl.Count -Variablen @{
        Auftrag     = $auftrag
        TrockenLauf = [bool]$DryRun
    }
}

$btnWuPruefen.Add_Click({
    $script:WuGeprueft = $true
    Start-WuSuche
})

$btnWuAuswahl.Add_Click({
    $auswahl = @($script:WuUpdates | Where-Object { $_.IsSelected })
    Start-WuInstallation -Auswahl $auswahl
})

$btnWuAlle.Add_Click({
    $auswahl = @($script:WuUpdates | Where-Object { -not $_.IstFunktionsupdate })
    Start-WuInstallation -Auswahl $auswahl -OhneFunktionsupdates $true
})

$btnWuAbbrechen.Add_Click({
    $script:Steuerung.Abbruch = $true
    Add-LogZeile '[HINWEIS] Abbruch angefordert - es wird nach dem aktuell laufenden Update gestoppt.'
    $btnWuAbbrechen.IsEnabled = $false
})

# ---------------------------------------------------------------------------
# 7d. Microsoft Store (winget, Quelle msstore)
# ---------------------------------------------------------------------------

function Update-StoreHinweis {
    $brdStoreHinweis.Visibility = $(if ($script:WingetDa) {
        [System.Windows.Visibility]::Collapsed } else { [System.Windows.Visibility]::Visible })
}

function Add-StoreEintrag {
    param([Parameter(Mandatory = $true)]$Eintrag)
    $vorhanden = $script:StoreUpdates | Where-Object { $_.Id -eq $Eintrag.Id } | Select-Object -First 1
    if ($null -ne $vorhanden) { return }
    $script:StoreUpdates.Add($Eintrag)
}

function Start-StorePruefung {
    if (-not $script:WingetDa) { Update-StoreHinweis; return }
    $script:StoreUpdates.Clear()
    $txtStoreInfo.Text = 'Prüfung läuft ...'
    Start-Hintergrundjob -Skript $storeListeSkript -Aktion 'StorePruefung' -Schritte 1 -Variablen @{
        Modus = 'Pruefen'; Suchbegriff = ''; BekannteIds = @()
    }
}

function Start-StoreSuche {
    if (-not $script:WingetDa) { Update-StoreHinweis; return }
    $begriff = $txtStoreSuche.Text.Trim()
    if (-not (Test-StoreSuchbegriff $begriff)) {
        Show-Hinweis -Text 'Bitte einen Suchbegriff mit 1 bis 60 Zeichen eingeben.' -Symbol 'Warning'
        return
    }
    foreach ($alt in @($script:StoreUpdates | Where-Object { $_.Zustand -eq 'Suchergebnis' })) {
        $null = $script:StoreUpdates.Remove($alt)
    }
    $bekannt = @($script:StoreUpdates | ForEach-Object { $_.Id })
    $txtStoreInfo.Text = 'Suche läuft ...'
    Start-Hintergrundjob -Skript $storeListeSkript -Aktion 'StoreSuche' -Schritte 1 -Variablen @{
        Modus = 'Suche'; Suchbegriff = $begriff; BekannteIds = $bekannt
    }
}

# Art: 'Installieren' (Suchergebnis -> install, Update -> upgrade) oder 'Deinstallieren' (uninstall)
function Start-StoreAktion {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Auswahl,
        [Parameter(Mandatory = $true)][string]$Art
    )

    $passend = @($Auswahl | Where-Object {
        if ($Art -eq 'Deinstallieren') { $_.Zustand -in 'Installiert', 'Update verfuegbar' }
        else { $_.Zustand -in 'Suchergebnis', 'Update verfuegbar' } })
    $uebersprungen = @($Auswahl).Count - $passend.Count

    if ($passend.Count -eq 0) {
        Show-Hinweis -Text ("Es ist kein passender Eintrag für '{0}' ausgewählt." -f $Art) -Symbol 'Warning'
        return
    }

    $namen = (($passend | Select-Object -First 8 | ForEach-Object { '- ' + $_.Name }) -join "`n")
    if ($passend.Count -gt 8) { $namen += ("`n- ... und {0} weitere" -f ($passend.Count - 8)) }
    $zusatz = $(if ($uebersprungen -gt 0) { "`n`nNicht passend und übersprungen: {0}" -f $uebersprungen } else { '' })
    $kopf = $(if ($Art -eq 'Deinstallieren') { '{0} Store-App(s) DEINSTALLIEREN?' } else { '{0} Store-App(s) installieren bzw. aktualisieren?' })

    # Meldung vorher bauen: -f direkt in der Methodenklammer wuerde das Komma als Argumenttrenner lesen.
    $vorlage = $kopf + "`n`n{1}{2}"
    $meldung = $vorlage -f $passend.Count, $namen, $zusatz
    $symbol  = $(if ($Art -eq 'Deinstallieren') { 'Warning' } else { 'Question' })
    $frage = [System.Windows.MessageBox]::Show($meldung, ('Microsoft Store: ' + $Art), 'YesNo', $symbol)
    if ($frage -ne 'Yes') { return }

    $script:Ergebnisse.Clear()
    Add-LogZeile ''
    Add-LogZeile ("### Microsoft Store: {0} gestartet - {1} Eintrag/Eintraege" -f $Art, $passend.Count)

    $auftrag = $passend | ForEach-Object {
        $befehl = $(if ($Art -eq 'Deinstallieren') { 'uninstall' } elseif ($_.Zustand -eq 'Update verfuegbar') { 'upgrade' } else { 'install' })
        [PSCustomObject]@{ Id = $_.Id; Name = $_.Name; Befehl = $befehl; Quelle = $_.Quelle }
    }
    $script:StoreSchritte = $passend.Count
    $txtStoreInfo.Text = ("Läuft: 0 von {0} abgeschlossen" -f $script:StoreSchritte)
    Start-Hintergrundjob -Skript $storeAktionSkript -Aktion 'StoreAktion' -Schritte $passend.Count -Variablen @{
        Auftrag     = $auftrag
        TrockenLauf = [bool]$DryRun
    }
}

$btnStorePruefen.Add_Click({
    $script:StoreGeprueft = $true
    Start-StorePruefung
})
$btnStoreSuchen.Add_Click({ Start-StoreSuche })
$txtStoreSuche.Add_KeyDown({
    param($absender, $e)
    if ($e.Key -eq [System.Windows.Input.Key]::Return) { $e.Handled = $true; Start-StoreSuche }
})
$btnStoreInstall.Add_Click({
    Start-StoreAktion -Auswahl @($script:StoreUpdates | Where-Object { $_.IsSelected }) -Art 'Installieren'
})
$btnStoreDeinstall.Add_Click({
    Start-StoreAktion -Auswahl @($script:StoreUpdates | Where-Object { $_.IsSelected }) -Art 'Deinstallieren'
})
$btnStoreAbbrechen.Add_Click({
    $script:Steuerung.Abbruch = $true
    Add-LogZeile '[HINWEIS] Abbruch angefordert - es wird nach dem aktuell laufenden Eintrag gestoppt.'
    $btnStoreAbbrechen.IsEnabled = $false
})

$window.Add_Closing({
    param($absender, $e)
    if ($null -ne $script:Handle -and -not $script:Handle.IsCompleted) {
        $frage = [System.Windows.MessageBox]::Show(
            "Es läuft noch eine Installation. Fenster trotzdem schließen?`n" +
            '(Chocolatey läuft im Hintergrund weiter.)',
            'Chocolatey Dashboard', 'YesNo', 'Warning')
        if ($frage -ne 'Yes') { $e.Cancel = $true; return }
        $script:Steuerung.Abbruch = $true
    }
    $script:Timer.Stop()
    Write-Log ("Ende {0}" -f (Get-Date -Format 'dd.MM.yyyy HH:mm:ss'))
})

# Ohne Chocolatey: Installation sperren und Bootstrap anbieten
if (-not $chocoDa) {
    Set-UiBeschaeftigt -Beschaeftigt $false
    $btnInstallieren.IsEnabled = $false
    $btnOutdated.IsEnabled     = $false
    $btnUpgradeAll.IsEnabled   = $false

    $btnChocoSetup = New-Object System.Windows.Controls.Button
    $btnChocoSetup.Content = 'Chocolatey installieren'
    $btnChocoSetup.MinWidth = 180
    $btnChocoSetup.Background = [System.Windows.Media.Brushes]::Orange
    $null = $btnChocoSetup.Add_Click({
        $frage = [System.Windows.MessageBox]::Show(
            "Chocolatey wird jetzt von community.chocolatey.org installiert.`n`nFortfahren?",
            'Chocolatey einrichten', 'YesNo', 'Question')
        if ($frage -ne 'Yes') { return }
        try {
            Add-LogZeile '[HINWEIS] Chocolatey-Setup wird gestartet ...'
            Set-ExecutionPolicy -ExecutionPolicy Bypass -Scope Process -Force
            [System.Net.ServicePointManager]::SecurityProtocol =
                [System.Net.ServicePointManager]::SecurityProtocol -bor 3072
            $setup = (New-Object System.Net.WebClient).DownloadString('https://community.chocolatey.org/install.ps1')
            Invoke-Expression -Command $setup
            Add-LogZeile '[OK] Chocolatey-Setup beendet. Bitte das Dashboard neu starten.'
            Show-Hinweis -Text 'Chocolatey wurde installiert. Bitte das Dashboard neu starten.'
        }
        catch {
            Add-LogZeile ("[FEHLER] Chocolatey-Setup: {0}" -f $_.Exception.Message)
            Show-Hinweis -Text ("Chocolatey-Setup fehlgeschlagen:`n{0}" -f $_.Exception.Message) -Symbol 'Error'
        }
    })
    $null = $pnlBundles.Children.Insert(0, $btnChocoSetup)
}


# ---------------------------------------------------------------------------
# 9. Hell/Dunkel-Schalter
#    Die Farben liegen als Pinsel in den Fenster-Ressourcen (DynamicResource). Der Dunkelmodus
#    tauscht die Pinsel und legt dunkle Stile fuer Knopf, Reiter, Eingabefelder, Listen und
#    Auswahlfeld darueber. Die Stile werden erst beim ersten Umschalten geladen; scheitert das,
#    bleibt das helle Design und das Log nennt den Grund. Nicht umgefaerbt werden Rollbalken,
#    Fortschrittsbalken und Windows-Meldungsfenster (Systemfarben).
# ---------------------------------------------------------------------------

$script:DesignDatei = Join-Path -Path $env:ProgramData -ChildPath 'ChocoDashboard\design.txt'
$script:DunkelStile = $null
$script:KnopfHell   = $window.Resources[[System.Windows.Controls.Button]].psobject.BaseObject
$script:ImDunkeln   = $false

$dunkelXaml = @'
<ResourceDictionary xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
  <Style x:Key="DunkelKnopf" TargetType="Button">
    <Setter Property="Padding" Value="12,5"/>
    <Setter Property="Margin" Value="0,0,6,0"/>
    <Setter Property="MinWidth" Value="90"/>
    <Setter Property="Background" Value="{DynamicResource BrKnopf}"/>
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
    <Setter Property="Template">
      <Setter.Value>
        <ControlTemplate TargetType="Button">
          <Border x:Name="Rd" Background="{TemplateBinding Background}" BorderBrush="{DynamicResource BrRand}"
                  BorderThickness="1" CornerRadius="2" Padding="{TemplateBinding Padding}">
            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
          </Border>
          <ControlTemplate.Triggers>
            <Trigger Property="IsMouseOver" Value="True">
              <Setter TargetName="Rd" Property="Background" Value="{DynamicResource BrKnopfHover}"/>
            </Trigger>
            <Trigger Property="IsEnabled" Value="False">
              <Setter TargetName="Rd" Property="Opacity" Value="0.45"/>
            </Trigger>
          </ControlTemplate.Triggers>
        </ControlTemplate>
      </Setter.Value>
    </Setter>
  </Style>

  <Style x:Key="DunkelReiter" TargetType="TabItem">
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
    <Setter Property="Template">
      <Setter.Value>
        <ControlTemplate TargetType="TabItem">
          <Border x:Name="Rd" Background="{DynamicResource BrReiterAus}" BorderBrush="{DynamicResource BrRand}"
                  BorderThickness="1,1,1,0" Padding="9,4" Margin="0,0,1,0">
            <ContentPresenter ContentSource="Header" HorizontalAlignment="Center" VerticalAlignment="Center"/>
          </Border>
          <ControlTemplate.Triggers>
            <Trigger Property="IsMouseOver" Value="True">
              <Setter TargetName="Rd" Property="Background" Value="{DynamicResource BrKnopfHover}"/>
            </Trigger>
            <Trigger Property="IsSelected" Value="True">
              <Setter TargetName="Rd" Property="Background" Value="{DynamicResource BrKarte}"/>
            </Trigger>
          </ControlTemplate.Triggers>
        </ControlTemplate>
      </Setter.Value>
    </Setter>
  </Style>

  <Style x:Key="DunkelReiterfeld" TargetType="TabControl">
    <Setter Property="Background" Value="{DynamicResource BrKarte}"/>
    <Setter Property="BorderBrush" Value="{DynamicResource BrRand}"/>
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
  </Style>

  <Style x:Key="DunkelListe" TargetType="ListView">
    <Setter Property="Background" Value="{DynamicResource BrKarte}"/>
    <Setter Property="BorderBrush" Value="{DynamicResource BrRand}"/>
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
  </Style>

  <Style x:Key="DunkelListenkopf" TargetType="GridViewColumnHeader">
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
    <Setter Property="Background" Value="{DynamicResource BrKopf}"/>
    <Setter Property="Template">
      <Setter.Value>
        <ControlTemplate TargetType="GridViewColumnHeader">
          <Grid>
            <Border Background="{TemplateBinding Background}" BorderBrush="{DynamicResource BrRand}"
                    BorderThickness="0,0,1,1" Padding="4,3">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <Thumb x:Name="PART_HeaderGripper" HorizontalAlignment="Right" Width="6" Cursor="SizeWE">
              <Thumb.Template>
                <ControlTemplate TargetType="Thumb"><Border Background="Transparent"/></ControlTemplate>
              </Thumb.Template>
            </Thumb>
          </Grid>
        </ControlTemplate>
      </Setter.Value>
    </Setter>
  </Style>

  <Style x:Key="DunkelEingabe" TargetType="TextBox">
    <Setter Property="Background" Value="{DynamicResource BrEingabe}"/>
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
    <Setter Property="BorderBrush" Value="{DynamicResource BrRand}"/>
    <Setter Property="CaretBrush" Value="{DynamicResource BrText}"/>
  </Style>

  <Style x:Key="DunkelHaken" TargetType="CheckBox">
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
  </Style>

  <Style x:Key="DunkelAuswahlEintrag" TargetType="ComboBoxItem">
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
    <Setter Property="Template">
      <Setter.Value>
        <ControlTemplate TargetType="ComboBoxItem">
          <Border x:Name="Rd" Background="Transparent" Padding="6,3">
            <ContentPresenter/>
          </Border>
          <ControlTemplate.Triggers>
            <Trigger Property="IsHighlighted" Value="True">
              <Setter TargetName="Rd" Property="Background" Value="{DynamicResource BrKnopfHover}"/>
            </Trigger>
          </ControlTemplate.Triggers>
        </ControlTemplate>
      </Setter.Value>
    </Setter>
  </Style>

  <Style x:Key="DunkelAuswahl" TargetType="ComboBox">
    <Setter Property="Foreground" Value="{DynamicResource BrText}"/>
    <Setter Property="Background" Value="{DynamicResource BrEingabe}"/>
    <Setter Property="BorderBrush" Value="{DynamicResource BrRand}"/>
    <Setter Property="Template">
      <Setter.Value>
        <ControlTemplate TargetType="ComboBox">
          <Grid>
            <ToggleButton Focusable="False" ClickMode="Press"
                          IsChecked="{Binding IsDropDownOpen, Mode=TwoWay, RelativeSource={RelativeSource TemplatedParent}}">
              <ToggleButton.Template>
                <ControlTemplate TargetType="ToggleButton">
                  <Border Background="{DynamicResource BrEingabe}" BorderBrush="{DynamicResource BrRand}" BorderThickness="1">
                    <Path Data="M0,0 L4,4 L8,0 Z" Fill="{DynamicResource BrText}"
                          HorizontalAlignment="Right" VerticalAlignment="Center" Margin="0,0,8,0"/>
                  </Border>
                </ControlTemplate>
              </ToggleButton.Template>
            </ToggleButton>
            <ContentPresenter IsHitTestVisible="False" Margin="8,3,26,3" VerticalAlignment="Center"
                              HorizontalAlignment="Left" Content="{TemplateBinding SelectionBoxItem}"
                              ContentTemplate="{TemplateBinding SelectionBoxItemTemplate}"/>
            <Popup IsOpen="{TemplateBinding IsDropDownOpen}" Placement="Bottom" Focusable="False">
              <Border MinWidth="{Binding ActualWidth, RelativeSource={RelativeSource TemplatedParent}}"
                      MaxHeight="{TemplateBinding MaxDropDownHeight}"
                      Background="{DynamicResource BrEingabe}" BorderBrush="{DynamicResource BrRand}" BorderThickness="1">
                <ScrollViewer>
                  <StackPanel IsItemsHost="True"/>
                </ScrollViewer>
              </Border>
            </Popup>
          </Grid>
        </ControlTemplate>
      </Setter.Value>
    </Setter>
  </Style>
</ResourceDictionary>
'@

# Liefert einen echten SolidColorBrush (kein von PowerShell umhuelltes Objekt - WPF lehnt das als
# Wert fuer Foreground ab).
function ConvertTo-Pinsel {
    param([string]$Hex)
    [System.Windows.Media.Color]$farbe = [System.Windows.Media.ColorConverter]::ConvertFromString($Hex)
    [System.Windows.Media.SolidColorBrush]$pinsel = New-Object System.Windows.Media.SolidColorBrush -ArgumentList $farbe
    return $pinsel.psobject.BaseObject
}

# Eintrag in die Fenster-Ressourcen immer als Basisobjekt (ohne PowerShell-Huelle).
function Set-FensterRessource {
    param($Schluessel, $Wert)
    $window.Resources[$Schluessel] = $(if ($Wert -is [System.Management.Automation.PSObject]) { $Wert.psobject.BaseObject } else { $Wert })
}

function Set-Design {
    param([bool]$Dunkel)
    try { Set-DesignAnwenden -Dunkel $Dunkel }
    catch {
        $meldung = $_.Exception.Message
        Add-LogZeile ("[WARNUNG] Design konnte nicht gewechselt werden, zurueck zum hellen Design: {0}" -f $meldung)
        if ($Dunkel) {
            try { Set-DesignAnwenden -Dunkel $false } catch { Add-LogZeile ("[WARNUNG] Rueckschaltung: {0}" -f $_.Exception.Message) }
        }
        $script:ImDunkeln = $false
        $chkDunkel.IsChecked = $false
    }
}

function Set-DesignAnwenden {
    param([bool]$Dunkel)

    if ($Dunkel -and $null -eq $script:DunkelStile) {
        try { $script:DunkelStile = [System.Windows.Markup.XamlReader]::Parse($dunkelXaml) }
        catch {
            Add-LogZeile ("[WARNUNG] Dunkelmodus nicht verfuegbar: {0}" -f $_.Exception.Message)
            $chkDunkel.IsChecked = $false
            return
        }
    }

    $farben = @{ }
    if ($Dunkel) {
        $farben = @{
            BrFenster = '#1B1D22'; BrKarte = '#252830'; BrRand = '#3A3F4B'; BrText = '#E6E8EC'
            BrGedaempft = '#A0A6B2'; BrHinweis = '#8A90A0'; BrGruppe = '#6FA8EE'
            BrWarnBg = '#4A3B12'; BrWarnRand = '#B8860B'; BrWarnText = '#F3D9A0'
            BrKopf = '#2E323C'; BrKnopf = '#343946'; BrKnopfHover = '#454C5E'
            BrEingabe = '#1E2026'; BrReiterAus = '#2A2D35'
        }
    }
    else {
        $farben = @{
            BrFenster = '#F4F6F9'; BrKarte = '#FFFFFF'; BrRand = '#D8DEE7'; BrText = '#1A1A1A'
            BrGedaempft = '#555555'; BrHinweis = '#777777'; BrGruppe = '#1F5FA8'
            BrWarnBg = '#FFF4CE'; BrWarnRand = '#F59E0B'; BrWarnText = '#7A4B00'
            BrKopf = '#F0F0F0'; BrKnopf = '#E1E1E1'; BrKnopfHover = '#BEE6FD'
            BrEingabe = '#FFFFFF'; BrReiterAus = '#F0F0F0'
        }
    }
    foreach ($schluessel in $farben.Keys) {
        Set-FensterRessource -Schluessel $schluessel -Wert (ConvertTo-Pinsel $farben[$schluessel])
    }

    $zuordnung = @(
        @{ Typ = [System.Windows.Controls.Button];            Stil = 'DunkelKnopf' },
        @{ Typ = [System.Windows.Controls.TabItem];           Stil = 'DunkelReiter' },
        @{ Typ = [System.Windows.Controls.TabControl];        Stil = 'DunkelReiterfeld' },
        @{ Typ = [System.Windows.Controls.ListView];          Stil = 'DunkelListe' },
        @{ Typ = [System.Windows.Controls.GridViewColumnHeader]; Stil = 'DunkelListenkopf' },
        @{ Typ = [System.Windows.Controls.TextBox];           Stil = 'DunkelEingabe' },
        @{ Typ = [System.Windows.Controls.CheckBox];          Stil = 'DunkelHaken' },
        @{ Typ = [System.Windows.Controls.ComboBoxItem];      Stil = 'DunkelAuswahlEintrag' },
        @{ Typ = [System.Windows.Controls.ComboBox];          Stil = 'DunkelAuswahl' }
    )
    foreach ($z in $zuordnung) {
        if ($Dunkel) { Set-FensterRessource -Schluessel $z.Typ -Wert $script:DunkelStile[$z.Stil] }
        elseif ($z.Typ -eq [System.Windows.Controls.Button]) { Set-FensterRessource -Schluessel $z.Typ -Wert $script:KnopfHell }
        elseif ($window.Resources.Contains($z.Typ)) { $window.Resources.Remove($z.Typ) }
    }

    if ($Dunkel) { $window.Foreground = [System.Windows.Media.Brush]($window.Resources['BrText'].psobject.BaseObject) } else { $window.ClearValue([System.Windows.Window]::ForegroundProperty) }
    $script:ImDunkeln = $Dunkel
}

$chkDunkel.Add_Click({
    $dunkel = [bool]$chkDunkel.IsChecked
    Set-Design -Dunkel $dunkel
    try {
        $ordner = Split-Path -Path $script:DesignDatei -Parent
        if (-not (Test-Path -LiteralPath $ordner)) { $null = New-Item -ItemType Directory -Path $ordner -Force }
        Set-Content -LiteralPath $script:DesignDatei -Value $(if ($script:ImDunkeln) { 'dunkel' } else { 'hell' }) -Encoding ASCII
    }
    catch { Add-LogZeile ("[WARNUNG] Design-Einstellung nicht gespeichert: {0}" -f $_.Exception.Message) }
})

# Gespeicherte Einstellung beim Start anwenden (-Hell erzwingt das helle Design)
if (-not $Hell) {
    try {
        if ((Test-Path -LiteralPath $script:DesignDatei) -and
            ((Get-Content -LiteralPath $script:DesignDatei -Raw).Trim() -eq 'dunkel')) {
            $chkDunkel.IsChecked = $true
            Set-Design -Dunkel $true
        }
    }
    catch { Add-LogZeile ("[WARNUNG] Design-Einstellung nicht gelesen: {0}" -f $_.Exception.Message) }
}

# Sicherheitsnetz: Eine unbehandelte Ausnahme in einem Ereignishandler beendet sonst den
# Dispatcher - das Fenster verschwindet dann kommentarlos. Hier wird sie stattdessen
# angezeigt und protokolliert, das Fenster bleibt bedienbar.
$window.Dispatcher.add_UnhandledException({
    param($absender, $e)
    $text = ("Unbehandelte Ausnahme:`n`n{0}`n`nQuelle:`n{1}" -f
             $e.Exception.Message, $e.Exception.StackTrace)
    try { Add-LogZeile ("[FEHLER] Unbehandelte Ausnahme: {0}" -f $e.Exception.Message) } catch { }
    $null = [System.Windows.MessageBox]::Show($text, 'Fehler', 'OK', 'Error')
    $e.Handled = $true
})

# Sobald das Fenster steht, den Installationsstand im Hintergrund holen.
# ContentRendered feuert einmal, das Fenster ist da bevor choco laeuft.
$window.Add_ContentRendered({
    if ($chocoDa -and $null -eq $script:Handle) { Start-Statusabfrage }
})

Update-Auswahlanzeige
$script:View.Refresh()

# Beim Start steht der Reiter Chocolatey vorn - der SelectionChanged-Handler
# hat bis hier noch nie gefeuert, also die Sichtbarkeit einmal selbst setzen.
$brdFuss.Visibility = $(if ($tabHaupt.SelectedItem -eq $tabInstallieren) {
    [System.Windows.Visibility]::Visible } else { [System.Windows.Visibility]::Collapsed })

$null = $window.ShowDialog()

# Aufraeumen: ohne das bleibt bei einem noch laufenden Job ein powershell.exe als Waise zurueck.
$script:Timer.Stop()
if ($null -ne $script:Powershell) {
    try {
        if ($null -ne $script:Handle -and -not $script:Handle.IsCompleted) {
            $null = $script:Powershell.Stop()
        }
        $script:Powershell.Dispose()
    }
    catch { Write-Log ("[FEHLER] Aufraeumen Powershell: {0}" -f $_.Exception.Message) }
}
if ($null -ne $script:Runspace) {
    try { $script:Runspace.Close(); $script:Runspace.Dispose() }
    catch { Write-Log ("[FEHLER] Aufraeumen Runspace: {0}" -f $_.Exception.Message) }
}

# Beschreibung: WPF-Dashboard zur Auswahl und Installation von Software ueber Chocolatey, Windows-Updates und den Microsoft Store.
# Katalog und Bundles kommen aus packages.json, Installation laeuft im Hintergrund-Runspace,
# Ergebnisse landen im Ergebnis-Register und in der Logdatei unter %ProgramData%\ChocoDashboard\Logs.
# Ersteller Torsten Seelinger und Co. | Datum 13.12.2026 | Version 3.8
