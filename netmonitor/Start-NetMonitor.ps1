<#
.SYNOPSIS
Netzwerk-Monitor im Browser: zeigt alle Verbindungen des PCs live an (TCP eingehend/ausgehend, UDP-Endpunkte), misst die Datenmenge und blockiert IPs oder Programme per Haken ueber die Windows-Firewall.

.DESCRIPTION
Eingabe:
- Port (Optional): Port des lokalen Webservers, Standard 1234. Parameter "-Port".
- NoGeo (Optional): Schalter, schaltet die Online-Abfrage von Land und Anbieter ab. Parameter "-NoGeo".
- NoBrowser (Optional): Schalter, oeffnet beim Start keinen Browser (Betrieb als geplante Aufgabe). Parameter "-NoBrowser".
- LogDir (Optional): Ordner fuer das Verbindungsprotokoll, Standard "$HOME\NetMonitor". Parameter "-LogDir".

Ablauf in Kurzfassung:
1. Pruefung: Adminrechte vorhanden, sonst Abbruch. Geschuetzte Adressen (Gateway, DNS-Server, eigene IPs) werden ermittelt.
2. Durchfuehrung: Mini-Webserver auf 127.0.0.1 (nur lokal erreichbar) liefert die Seite und die Daten (alle 2 Sekunden neu).
3. Anzeige: TCP-Verbindungen mit Name (Reverse-DNS), Land/Anbieter (ipwho.is), Datenmenge je Verbindung und Prozess, Gesamtdurchsatz der Netzwerkkarten, UDP-Endpunkte, neue Verbindungen farbig.
4. Blockieren: Haken an einer Verbindung oder Feld "IP sperren" legt Firewall-Regeln "NetMon-Block-<IP>" an (ein- und ausgehend). Knopf "Prog. sperren" legt Regeln "NetMon-Prog-<Pfad>" an. Haken entfernen loescht die Regeln.
5. Protokoll: Jede neue Verbindung wird in "<LogDir>\netmonitor_JJJJMMTT.csv" geschrieben.
6. Messen: Knopf "Messen" je Prozess zaehlt ab dem Klick die Datenmenge aller Verbindungen dieses Prozesses (Empfangen, Gesendet, aktuell, Durchschnitt, Spitze). "Messung stoppen" schreibt das Ergebnis in "<LogDir>\netmonitor_messungen.csv".
7. Ergebnis: Beenden mit dem Stopp-Knopf der ISE bzw. Strg+C. Firewall-Regeln bleiben bestehen, bis sie in der Seite oder manuell entfernt werden.

Hinweise:
- Datenmenge je Verbindung ueber die Windows-Schnittstelle TCP-EStats, nur IPv4, gezaehlt ab dem Zeitpunkt, an dem der Monitor die Verbindung zuerst sieht.
- Land/Anbieter: die oeffentlichen Remote-IPs werden per HTTPS an ipwho.is gesendet. Mit "-NoGeo" abschaltbar.
- Gateway, DNS-Server und eigene IPs sind gegen Sperren geschuetzt (Schloss-Symbol).
- Schreibzugriffe der Seite sind durch ein Zufalls-Token und eine Host-Pruefung geschuetzt.

# Ersteller Torsten Seelinger und Claude
# Datum 07.12.2026
# Version 2.2
#>
param(
    [int]$Port = 1234,
    [switch]$NoGeo,
    [switch]$NoBrowser,
    [string]$LogDir = (Join-Path $HOME 'NetMonitor')
)

$ErrorActionPreference = 'Stop'
$prefixIp = 'NetMon-Block-'
$prefixProg = 'NetMon-Prog-'

# Adminrechte pruefen
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host 'Abbruch: Bitte PowerShell ISE als Administrator starten.' -ForegroundColor Red
    return
}

# Zustand (Hashtable, damit Funktionen ohne Scope-Probleme schreiben koennen)
$S = @{
    FirstRun    = $true
    BlockTime   = [datetime]::MinValue
    BlockedIps  = @()
    BlockedProg = @()
    AdapterPrev = $null
    AdapterTime = $null
    AdapterIn   = 0.0
    AdapterOut  = 0.0
    AdapterBase = $null
    EStatsOk    = $false
    LogFile     = ''
}
$dnsCache = @{}
$dnsPending = @{}
$geoCache = @{}
$geoPending = @{}
$seen = @{}
$bytesPrev = @{}
$estatsOn = @{}
$pathCache = @{}
$recent = New-Object System.Collections.ArrayList
$measure = @{}

# Zufalls-Token fuer Schreibzugriffe erzeugen
$tokenBytes = New-Object byte[] 24
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($tokenBytes)
$token = (($tokenBytes | ForEach-Object { $_.ToString('x2') }) -join '')

# Protokollordner anlegen
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

# Geschuetzte Adressen: Gateway, DNS-Server, eigene IPs
$protected = @{}
try { Get-NetRoute -DestinationPrefix '0.0.0.0/0', '::/0' -ErrorAction SilentlyContinue | ForEach-Object { $protected[([string]$_.NextHop -replace '%.*$', '')] = 'Gateway' } } catch { }
try { Get-DnsClientServerAddress -ErrorAction SilentlyContinue | ForEach-Object { foreach ($a in $_.ServerAddresses) { $protected[([string]$a -replace '%.*$', '')] = 'DNS-Server' } } } catch { }
try { Get-NetIPAddress -ErrorAction SilentlyContinue | ForEach-Object { $protected[([string]$_.IPAddress -replace '%.*$', '')] = 'eigene IP' } } catch { }
foreach ($k in @('0.0.0.0', '::', '')) { $protected.Remove($k) }

# Datenmenge je TCP-Verbindung (Windows TCP-EStats, nur IPv4)
$estatsCode = @'
using System;
using System.Net;
using System.Runtime.InteropServices;
public static class NetMonEStats {
    [StructLayout(LayoutKind.Sequential)]
    public struct MIB_TCPROW { public uint State; public uint LocalAddr; public uint LocalPort; public uint RemoteAddr; public uint RemotePort; }
    [StructLayout(LayoutKind.Sequential)]
    public struct DATA_ROD {
        public ulong DataBytesOut; public ulong DataSegsOut; public ulong DataBytesIn; public ulong DataSegsIn;
        public ulong SegsOut; public ulong SegsIn; public uint SoftErrors; public uint SoftErrorReason;
        public uint SndUna; public uint SndNxt; public uint SndMax; public ulong ThruBytesAcked;
        public uint RcvNxt; public ulong ThruBytesReceived;
    }
    [DllImport("iphlpapi.dll")]
    static extern uint SetPerTcpConnectionEStats(ref MIB_TCPROW row, int type, byte[] rw, uint rwVer, uint rwSize, uint offset);
    [DllImport("iphlpapi.dll")]
    static extern uint GetPerTcpConnectionEStats(ref MIB_TCPROW row, int type, IntPtr rw, uint rwVer, uint rwSize, IntPtr ros, uint rosVer, uint rosSize, out DATA_ROD rod, uint rodVer, uint rodSize);
    static uint Swap(int p) { return (uint)(((p & 0xFF) << 8) | ((p >> 8) & 0xFF)); }
    static MIB_TCPROW Row(string la, int lp, string ra, int rp) {
        MIB_TCPROW r = new MIB_TCPROW();
        r.State = 5;
        r.LocalAddr = BitConverter.ToUInt32(IPAddress.Parse(la).GetAddressBytes(), 0);
        r.LocalPort = Swap(lp);
        r.RemoteAddr = BitConverter.ToUInt32(IPAddress.Parse(ra).GetAddressBytes(), 0);
        r.RemotePort = Swap(rp);
        return r;
    }
    public static bool Enable(string la, int lp, string ra, int rp) {
        MIB_TCPROW r = Row(la, lp, ra, rp);
        byte[] rw = new byte[] { 1 };
        return SetPerTcpConnectionEStats(ref r, 1, rw, 0, 1, 0) == 0;
    }
    public static ulong[] Get(string la, int lp, string ra, int rp) {
        MIB_TCPROW r = Row(la, lp, ra, rp);
        DATA_ROD rod;
        uint rc = GetPerTcpConnectionEStats(ref r, 1, IntPtr.Zero, 0, 0, IntPtr.Zero, 0, 0, out rod, 0, (uint)Marshal.SizeOf(typeof(DATA_ROD)));
        if (rc != 0) { return null; }
        return new ulong[] { rod.DataBytesIn, rod.DataBytesOut };
    }
}
'@
try {
    if (-not ('NetMonEStats' -as [type])) { Add-Type -TypeDefinition $estatsCode -Language CSharp }
    $S.EStatsOk = $true
}
catch {
    Write-Host "Hinweis: Datenmenge je Verbindung nicht verfuegbar ($($_.Exception.Message))" -ForegroundColor Yellow
}

# HTTP-Client fuer Land/Anbieter (asynchron, HTTPS)
$http = $null
if (-not $NoGeo) {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Add-Type -AssemblyName System.Net.Http
        $http = New-Object System.Net.Http.HttpClient
        $http.Timeout = [TimeSpan]::FromSeconds(8)
    }
    catch { $http = $null }
}

# Private bzw. lokale Adressen erkennen (keine Online-Abfrage)
function Test-NetMonPrivate {
    param([string]$Ip)
    if ($Ip -match '^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)') { return $true }
    if ($Ip -match '^(fe80|fc|fd|::1$|::$)') { return $true }
    return $false
}

# Namensaufloesung (Reverse-DNS) mit Cache, ohne die Seite zu blockieren
function Update-NetMonDns {
    param([string[]]$Ips)
    foreach ($k in @($dnsPending.Keys)) {
        $ar = $dnsPending[$k]
        if ($ar.IsCompleted) {
            $nm = ''
            try { $nm = [string][System.Net.Dns]::EndGetHostEntry($ar).HostName } catch { $nm = '' }
            if ($nm -eq $k) { $nm = '' }
            $dnsCache[$k] = $nm
            $dnsPending.Remove($k)
        }
    }
    $started = 0
    foreach ($ip in $Ips) {
        if ($started -ge 20) { break }
        if ([string]::IsNullOrEmpty($ip) -or $ip -in @('0.0.0.0', '::', '127.0.0.1', '::1')) { continue }
        if ($dnsCache.ContainsKey($ip) -or $dnsPending.ContainsKey($ip)) { continue }
        try {
            $dnsPending[$ip] = [System.Net.Dns]::BeginGetHostEntry($ip, $null, $null)
            $started++
        }
        catch { $dnsCache[$ip] = '' }
    }
}

# Land/Anbieter ueber ipwho.is mit Cache, asynchron
function Update-NetMonGeo {
    param([string[]]$Ips)
    if ($null -eq $http) { return }
    foreach ($k in @($geoPending.Keys)) {
        $t = $geoPending[$k]
        if ($t.IsCompleted) {
            $txt = ''
            if (-not $t.IsFaulted -and -not $t.IsCanceled) {
                try {
                    $j = $t.Result | ConvertFrom-Json
                    if ($j.success) {
                        $org = [string]$j.connection.isp
                        if (-not $org) { $org = [string]$j.connection.org }
                        $txt = ('{0} {1}' -f $j.country_code, $org).Trim()
                        if ($j.connection.asn) { $txt += (' (AS{0})' -f $j.connection.asn) }
                    }
                }
                catch { $txt = '' }
            }
            $geoCache[$k] = $txt
            $geoPending.Remove($k)
        }
    }
    $started = 0
    foreach ($ip in $Ips) {
        if ($started -ge 5) { break }
        if ([string]::IsNullOrEmpty($ip) -or (Test-NetMonPrivate $ip)) { continue }
        if ($geoCache.ContainsKey($ip) -or $geoPending.ContainsKey($ip)) { continue }
        $addr = $null
        if (-not [ipaddress]::TryParse($ip, [ref]$addr)) { continue }
        try {
            $geoPending[$ip] = $http.GetStringAsync('https://ipwho.is/' + [uri]::EscapeDataString($addr.ToString()))
            $started++
        }
        catch { $geoCache[$ip] = '' }
    }
}

function Get-NetMonCache {
    param($Cache, [string]$Key)
    if ($Cache.ContainsKey($Key)) { return [string]$Cache[$Key] }
    return ''
}

# Programmpfad je Prozess (Cache)
function Get-NetMonPath {
    param([int]$ProcId)
    if ($pathCache.ContainsKey($ProcId)) { return $pathCache[$ProcId] }
    $p = ''
    try { $p = [string](Get-Process -Id $ProcId -ErrorAction Stop).Path } catch { $p = '' }
    $pathCache[$ProcId] = $p
    return $p
}

# Gesperrte IPs und Programme aus der Firewall lesen (Cache 30 s)
function Update-NetMonBlocked {
    param([switch]$Force)
    if (-not $Force -and ((Get-Date) - $S.BlockTime).TotalSeconds -lt 30) { return }
    $ips = @(); $progs = @()
    Get-NetFirewallRule -DisplayName 'NetMon-*' -ErrorAction SilentlyContinue | ForEach-Object {
        $n = [string]$_.DisplayName
        if ($n.StartsWith($prefixIp)) { $ips += $n.Substring($prefixIp.Length) }
        elseif ($n.StartsWith($prefixProg)) { $progs += $n.Substring($prefixProg.Length) }
    }
    $S.BlockedIps = @($ips | Select-Object -Unique)
    $S.BlockedProg = @($progs | Select-Object -Unique)
    $S.BlockTime = Get-Date
}

# Gesamtdurchsatz aller Netzwerkkarten
function Update-NetMonAdapter {
    $rx = 0.0; $tx = 0.0
    Get-NetAdapterStatistics -ErrorAction SilentlyContinue | ForEach-Object { $rx += [double]$_.ReceivedBytes; $tx += [double]$_.SentBytes }
    $now = Get-Date
    if ($null -eq $S.AdapterBase) { $S.AdapterBase = @($rx, $tx) }
    if ($null -ne $S.AdapterPrev) {
        $sec = ($now - $S.AdapterTime).TotalSeconds
        if ($sec -gt 0) {
            $S.AdapterIn = [math]::Max(0, ($rx - $S.AdapterPrev[0]) / $sec)
            $S.AdapterOut = [math]::Max(0, ($tx - $S.AdapterPrev[1]) / $sec)
        }
    }
    $S.AdapterPrev = @($rx, $tx)
    $S.AdapterTime = $now
    return @{ inRate = $S.AdapterIn; outRate = $S.AdapterOut; inTotal = ($rx - $S.AdapterBase[0]); outTotal = ($tx - $S.AdapterBase[1]) }
}

# Neue Verbindung ins CSV-Protokoll schreiben
function Write-NetMonLog {
    param($Row, [string]$When)
    $file = Join-Path $LogDir ('netmonitor_{0}.csv' -f (Get-Date -Format 'yyyyMMdd'))
    $S.LogFile = $file
    if (-not (Test-Path -LiteralPath $file)) { Add-Content -LiteralPath $file -Value 'Zeit;Protokoll;Richtung;Prozess;PID;Lokal;Remote;Port;Status' -Encoding UTF8 }
    $line = '{0};{1};{2};{3};{4};{5};{6};{7};{8}' -f $When, 'TCP', $Row.dir, $Row.proc, $Row.pid, $Row.local, $Row.remote, $Row.rport, $Row.state
    Add-Content -LiteralPath $file -Value $line -Encoding UTF8
}

# Alle Daten fuer die Seite einsammeln
function Get-NetMonData {
    Update-NetMonBlocked
    $now = Get-Date
    $all = @(Get-NetTCPConnection -ErrorAction SilentlyContinue)
    $listenPorts = @{}
    foreach ($c in $all) { if ($c.State -eq 'Listen') { $listenPorts[[int]$c.LocalPort] = $true } }
    $procs = @{}
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) { $procs[[int]$p.Id] = $p.ProcessName }

    $cand = @($all | Where-Object { $_.State -ne 'Listen' -and $_.State -ne 'Bound' } | ForEach-Object { ([string]$_.RemoteAddress) -replace '%.*$', '' } | Select-Object -Unique)
    Update-NetMonDns -Ips ($cand + $S.BlockedIps)
    Update-NetMonGeo -Ips ($cand + $S.BlockedIps)

    $rows = @()
    $current = @{}
    $md = @{}
    foreach ($c in $all) {
        if ($c.State -eq 'Listen' -or $c.State -eq 'Bound') { continue }
        $remote = ([string]$c.RemoteAddress) -replace '%.*$', ''
        $local = ([string]$c.LocalAddress) -replace '%.*$', ''
        if ($remote -in @('0.0.0.0', '::', '127.0.0.1', '::1')) { continue }
        $dir = 'out'
        if ($listenPorts.ContainsKey([int]$c.LocalPort)) { $dir = 'in' }
        $procId = [int]$c.OwningProcess
        $pname = '?'
        if ($procs.ContainsKey($procId)) { $pname = $procs[$procId] }
        $key = '{0}|{1}|{2}|{3}|{4}' -f $local, $c.LocalPort, $remote, $c.RemotePort, $procId
        $current[$key] = $true

        # Datenmenge je Verbindung
        $bin = -1.0; $bout = -1.0; $rate = 0.0
        if ($S.EStatsOk -and $local.Contains('.') -and [string]$c.State -eq 'Established') {
            try {
                if (-not $estatsOn.ContainsKey($key)) { [void][NetMonEStats]::Enable($local, [int]$c.LocalPort, $remote, [int]$c.RemotePort); $estatsOn[$key] = $true }
                $v = [NetMonEStats]::Get($local, [int]$c.LocalPort, $remote, [int]$c.RemotePort)
                if ($null -ne $v) {
                    $bin = [double]$v[0]; $bout = [double]$v[1]
                    $dIn = $bin; $dOut = $bout
                    if ($bytesPrev.ContainsKey($key)) {
                        $pv = $bytesPrev[$key]
                        $dIn = [math]::Max(0, $bin - $pv[0]); $dOut = [math]::Max(0, $bout - $pv[1])
                        $sec = ($now - $pv[2]).TotalSeconds
                        if ($sec -gt 0) { $rate = ($dIn + $dOut) / $sec }
                    }
                    $bytesPrev[$key] = @($bin, $bout, $now)
                    # Zuwachs je Prozess fuer laufende Messungen
                    if ($measure.ContainsKey($pname)) {
                        if (-not $md.ContainsKey($pname)) { $md[$pname] = @(0.0, 0.0) }
                        $md[$pname] = @(($md[$pname][0] + $dIn), ($md[$pname][1] + $dOut))
                    }
                }
            }
            catch { }
        }

        # Neue Verbindung erkennen und protokollieren
        $isNew = $false
        if (-not $seen.ContainsKey($key)) {
            $seen[$key] = $now
            $row0 = [pscustomobject]@{ dir = $dir; proc = $pname; pid = $procId; local = ('{0}:{1}' -f $local, $c.LocalPort); remote = $remote; rport = [int]$c.RemotePort; state = [string]$c.State }
            $when = $now.ToString('dd.MM.yyyy HH:mm:ss')
            try { Write-NetMonLog -Row $row0 -When $when } catch { }
            if (-not $S.FirstRun) {
                [void]$recent.Insert(0, [pscustomobject]@{ time = $when; dir = $dir; proc = $pname; remote = $remote; rport = [int]$c.RemotePort })
                while ($recent.Count -gt 50) { $recent.RemoveAt($recent.Count - 1) }
            }
        }
        if (-not $S.FirstRun -and ($now - $seen[$key]).TotalSeconds -lt 10) { $isNew = $true }

        $prot = ''
        if ($protected.ContainsKey($remote)) { $prot = $protected[$remote] }
        $path = Get-NetMonPath $procId
        $rows += [pscustomobject]@{
            dir     = $dir
            proc    = $pname
            pid     = $procId
            path    = $path
            local   = ('{0}:{1}' -f $local, $c.LocalPort)
            remote  = $remote
            name    = (Get-NetMonCache $dnsCache $remote)
            geo     = (Get-NetMonCache $geoCache $remote)
            rport   = [int]$c.RemotePort
            state   = [string]$c.State
            bin     = $bin
            bout    = $bout
            rate    = $rate
            isNew   = $isNew
            prot    = $prot
            blocked = ($S.BlockedIps -contains $remote)
            progBlk = (($path -ne '') -and ($S.BlockedProg -contains $path))
        }
    }
    # Verschwundene Verbindungen aus den Zwischenspeichern entfernen
    foreach ($k in @($seen.Keys)) { if (-not $current.ContainsKey($k)) { $seen.Remove($k); $bytesPrev.Remove($k); $estatsOn.Remove($k) } }
    $S.FirstRun = $false

    # Messungen je Prozess fortschreiben
    $measRows = @()
    foreach ($mn in @($measure.Keys)) {
        $m = $measure[$mn]
        if ($m.Running) {
            $dI = 0.0; $dO = 0.0
            if ($md.ContainsKey($mn)) { $dI = $md[$mn][0]; $dO = $md[$mn][1] }
            $m.In += $dI; $m.Out += $dO
            $sec = ($now - $m.Last).TotalSeconds
            if ($sec -gt 0) { $m.Rate = ($dI + $dO) / $sec }
            if ($m.Rate -gt $m.Peak) { $m.Peak = $m.Rate }
            $m.Last = $now
        }
        $endT = $now
        if (-not $m.Running) { $endT = $m.End }
        $dur = ($endT - $m.Start).TotalSeconds
        $avg = 0.0
        if ($dur -gt 0) { $avg = ($m.In + $m.Out) / $dur }
        $cur = 0.0
        if ($m.Running) { $cur = $m.Rate }
        $measRows += [pscustomobject]@{ proc = $mn; running = [bool]$m.Running; start = $m.Start.ToString('HH:mm:ss'); dur = [int]$dur; bin = $m.In; bout = $m.Out; rate = $cur; avg = $avg; peak = $m.Peak }
    }

    # UDP-Endpunkte
    $udp = @()
    foreach ($u in @(Get-NetUDPEndpoint -ErrorAction SilentlyContinue)) {
        $la = ([string]$u.LocalAddress) -replace '%.*$', ''
        if ($la -in @('127.0.0.1', '::1')) { continue }
        $pn = '?'
        if ($procs.ContainsKey([int]$u.OwningProcess)) { $pn = $procs[[int]$u.OwningProcess] }
        $udp += [pscustomobject]@{ proc = $pn; pid = [int]$u.OwningProcess; local = ('{0}:{1}' -f $la, $u.LocalPort) }
    }

    $blockedRows = @()
    foreach ($b in $S.BlockedIps) { $blockedRows += [pscustomobject]@{ ip = $b; name = (Get-NetMonCache $dnsCache $b); geo = (Get-NetMonCache $geoCache $b) } }
    $progRows = @()
    foreach ($p in $S.BlockedProg) { $progRows += [pscustomobject]@{ path = $p } }
    $protRows = @()
    foreach ($k in $protected.Keys) { $protRows += [pscustomobject]@{ ip = $k; why = $protected[$k] } }

    $data = @{
        conns     = @($rows)
        udp       = @($udp)
        blocked   = @($blockedRows)
        progs     = @($progRows)
        recent    = @($recent)
        measures  = @($measRows)
        adapter   = (Update-NetMonAdapter)
        estats    = $S.EStatsOk
        geo       = ($null -ne $http)
        logFile   = $S.LogFile
        protected = @($protRows)
    }
    return ($data | ConvertTo-Json -Depth 5 -Compress)
}

# Firewall-Regeln fuer eine IP anlegen oder entfernen
function Set-NetMonBlock {
    param([string]$Ip, [bool]$On)
    $addr = $null
    if (-not [ipaddress]::TryParse($Ip, [ref]$addr)) { throw 'IP-Adresse ungueltig.' }
    $clean = $addr.ToString()
    if ([ipaddress]::IsLoopback($addr) -or $clean -in @('0.0.0.0', '::')) { throw 'Diese Adresse darf nicht blockiert werden.' }
    if ($On -and $protected.ContainsKey($clean)) { throw ('Geschuetzt: {0} ist {1}.' -f $clean, $protected[$clean]) }
    $name = $prefixIp + $clean
    if ($On) {
        if (-not (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -DisplayName $name -Description 'Erstellt vom NetMonitor' -Direction Outbound -Action Block -RemoteAddress $clean -Profile Any | Out-Null
            New-NetFirewallRule -DisplayName $name -Description 'Erstellt vom NetMonitor' -Direction Inbound -Action Block -RemoteAddress $clean -Profile Any | Out-Null
        }
    }
    else {
        Remove-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
    }
    Update-NetMonBlocked -Force
}

# Firewall-Regeln fuer ein Programm anlegen oder entfernen
function Set-NetMonProgBlock {
    param([string]$Path, [bool]$On)
    $name = $prefixProg + $Path
    if ($On) {
        if ([string]::IsNullOrEmpty($Path) -or -not $Path.ToLower().EndsWith('.exe') -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'Programmpfad ungueltig oder unbekannt.' }
        $leaf = (Split-Path -Leaf $Path).ToLower()
        if ($leaf -in @('svchost.exe', 'lsass.exe', 'services.exe', 'wininit.exe', 'csrss.exe', 'powershell.exe', 'powershell_ise.exe')) { throw ('Geschuetzt: {0} ist ein Systemprogramm.' -f $leaf) }
        $exists = @(Get-NetFirewallRule -DisplayName 'NetMon-Prog-*' -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq $name })
        if ($exists.Count -eq 0) {
            New-NetFirewallRule -DisplayName $name -Description 'Erstellt vom NetMonitor' -Direction Outbound -Action Block -Program $Path -Profile Any | Out-Null
            New-NetFirewallRule -DisplayName $name -Description 'Erstellt vom NetMonitor' -Direction Inbound -Action Block -Program $Path -Profile Any | Out-Null
        }
    }
    else {
        $rules = @(Get-NetFirewallRule -DisplayName 'NetMon-Prog-*' -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq $name })
        foreach ($r in $rules) { Remove-NetFirewallRule -Name $r.Name -ErrorAction SilentlyContinue }
    }
    Update-NetMonBlocked -Force
}

# Messung eines Prozesses starten, stoppen oder entfernen
function Set-NetMonMeasure {
    param([string]$Proc, [string]$Action)
    if ([string]::IsNullOrWhiteSpace($Proc) -or $Proc -eq '?' -or $Proc.Length -gt 260) { throw 'Prozessname ungueltig.' }
    switch ($Action) {
        'start' {
            if (-not $measure.ContainsKey($Proc) -and $measure.Count -ge 20) { throw 'Maximal 20 Messungen gleichzeitig.' }
            $t = Get-Date
            $measure[$Proc] = @{ Start = $t; End = $null; In = 0.0; Out = 0.0; Last = $t; Rate = 0.0; Peak = 0.0; Running = $true }
        }
        'stop' {
            if ($measure.ContainsKey($Proc) -and $measure[$Proc].Running) {
                $m = $measure[$Proc]
                $m.Running = $false
                $m.End = Get-Date
                try {
                    $file = Join-Path $LogDir 'netmonitor_messungen.csv'
                    if (-not (Test-Path -LiteralPath $file)) { Add-Content -LiteralPath $file -Value 'Prozess;Start;Ende;Dauer_s;Empfangen_Bytes;Gesendet_Bytes;Durchschnitt_Bps;Spitze_Bps' -Encoding UTF8 }
                    $dur = [int]($m.End - $m.Start).TotalSeconds
                    $avg = 0
                    if ($dur -gt 0) { $avg = [int64](($m.In + $m.Out) / $dur) }
                    $line = '{0};{1};{2};{3};{4};{5};{6};{7}' -f $Proc, $m.Start.ToString('dd.MM.yyyy HH:mm:ss'), $m.End.ToString('dd.MM.yyyy HH:mm:ss'), $dur, [int64]$m.In, [int64]$m.Out, $avg, [int64]$m.Peak
                    Add-Content -LiteralPath $file -Value $line -Encoding UTF8
                }
                catch { }
            }
        }
        'clear' { $measure.Remove($Proc) }
        default { throw 'Aktion ungueltig.' }
    }
}

# Antwort senden
function Send-NetMonResponse {
    param($Response, [int]$Code, [string]$Type, [string]$Text)
    $bytes = [Text.Encoding]::UTF8.GetBytes($Text)
    $Response.StatusCode = $Code
    $Response.ContentType = $Type
    $Response.Headers.Add('Cache-Control', 'no-store')
    $Response.Headers.Add('X-Content-Type-Options', 'nosniff')
    $Response.ContentLength64 = $bytes.Length
    $Response.OutputStream.Write($bytes, 0, $bytes.Length)
    $Response.Close()
}

# HTML-Seite (Token wird beim Ausliefern eingesetzt)
$html = @'
<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>NetMonitor</title>
<style>
:root{--bg:#f6f7f9;--fg:#0C1222;--mut:#5b6573;--card:#fff;--line:#d8dce2;--acc:#2F6BF6;--bad:#b42318;--new:#fff4c2;--grp:#eef3fe}
@media (prefers-color-scheme:dark){:root{--bg:#0f1318;--fg:#e6e9ed;--mut:#9aa4b0;--card:#181d23;--line:#2c333b;--acc:#6b9bff;--bad:#f0706a;--new:#4a4210;--grp:#1c2433}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px system-ui,Segoe UI,sans-serif}
header{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:12px}
header svg{height:44px;width:auto}
header h1{font-size:20px;margin:0;font-weight:600}
.wm{fill:var(--fg);font-family:system-ui,Segoe UI,sans-serif;font-weight:700}
.kpi{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.kpi div{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 12px}
.kpi b{display:block;font-size:18px}
.kpi span{color:var(--mut);font-size:12px}
.bar{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
input,select,button{font:inherit;padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg)}
button{cursor:pointer}
.wrap{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px;margin-bottom:16px}
table{border-collapse:collapse;width:100%}
th,td{padding:6px 10px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{position:sticky;top:0;background:var(--card);cursor:pointer;user-select:none}
th.s::after{content:attr(data-d);color:var(--acc)}
td.n{text-align:right;font-variant-numeric:tabular-nums}
tr.blk td{color:var(--bad)}
tr.new td{background:var(--new)}
tr.grp td{font-weight:600;cursor:pointer;background:var(--grp)}
.in{color:var(--acc);font-weight:600}
.mut{color:var(--mut)}
.pb{padding:1px 6px;font-size:12px;margin-left:6px}
.pb.run{border-color:var(--acc);color:var(--acc);font-weight:600}
.meas{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.mc{background:var(--card);border:2px solid var(--acc);border-radius:8px;padding:8px 12px;min-width:260px}
.mc.done{border-color:var(--line)}
.mc h3{font-size:15px;margin:0 0 6px}
.mc table td{border:0;padding:2px 8px 2px 0}
.mc .act{margin-top:6px;display:flex;gap:8px}
#msg{color:var(--bad)}
h2{font-size:16px;margin:16px 0 8px}
details summary{cursor:pointer;font-weight:600;margin:16px 0 8px}
</style></head><body>
<header>
<svg viewBox="0 0 560 150" role="img" aria-label="Seelinger.IT">
<g transform="translate(12 15)">
<ellipse cx="58" cy="60" rx="45" ry="18" transform="rotate(-26 58 60)" fill="none" stroke="#2F6BF6" stroke-width="3.8" opacity="0.5"></ellipse>
<path d="M80 42 C80 30 70 24 58 24 C46 24 36 30 36 41 C36 51 45 56 58 59 C71 62 80 66 80 78 C80 90 70 96 58 96 C46 96 36 90 36 77" fill="none" stroke="#2F6BF6" stroke-width="12.5" stroke-linecap="round"></path>
<circle cx="95" cy="42" r="7.2" fill="#2F6BF6"></circle></g>
<text class="wm" x="156" y="97" font-size="62" letter-spacing="-1">Seelinger<tspan fill="#14B8D4">.IT</tspan></text>
</svg>
<h1>NetMonitor</h1>
</header>
<div class="kpi">
<div><span>Empfang aktuell (alle Karten)</span><b id="kIn">-</b></div>
<div><span>Senden aktuell (alle Karten)</span><b id="kOut">-</b></div>
<div><span>Seit Start empfangen / gesendet</span><b id="kTot">-</b></div>
<div><span>TCP-Verbindungen</span><b id="kCnt">-</b></div>
</div>
<div class="meas" id="meas"></div>
<div class="bar">
<label>Suche <input id="q" placeholder="Prozess, IP, Name, Land"></label>
<label>Richtung <select id="d"><option value="">alle</option><option value="in">eingehend</option><option value="out">ausgehend</option></select></label>
<label><input type="checkbox" id="g"> Nach Prozess gruppieren</label>
<label><input type="checkbox" id="p"> Anhalten</label>
<label>IP sperren <input id="m" placeholder="z. B. 203.0.113.5"></label><button id="mb">Sperren</button>
<span id="stat" class="mut"></span><span id="msg"></span>
</div>
<div class="wrap"><table><thead><tr id="hd"></tr></thead><tbody id="rows"></tbody></table></div>
<h2>Neue Verbindungen (seit Start)</h2>
<div class="wrap"><table><tbody id="rec"></tbody></table></div>
<h2>Gesperrte IPs</h2>
<div class="wrap"><table><tbody id="blk"></tbody></table></div>
<h2>Gesperrte Programme</h2>
<div class="wrap"><table><tbody id="prg"></tbody></table></div>
<details><summary>UDP-Endpunkte</summary><div class="wrap"><table><tbody id="udp"></tbody></table></div></details>
<details><summary>Geschuetzte Adressen (nicht sperrbar)</summary><div class="wrap"><table><tbody id="prot"></tbody></table></div></details>
<p class="mut" id="log"></p>
<script>
const T='__TOKEN__';
const $=id=>document.getElementById(id);
const COLS=[['blk','Block'],['dir','Richtung'],['proc','Prozess'],['pid','PID'],['local','Lokal'],['remote','Remote'],['name','Name'],['geo','Land/Anbieter'],['rport','Port'],['state','Status'],['bin','Empfangen'],['bout','Gesendet'],['rate','Rate']];
let sortCol='rate',sortDir=-1,last=null;const open=new Set();
function fmtB(v){if(v<0)return '-';const u=['B','KB','MB','GB','TB'];let i=0;while(v>=1024&&i<u.length-1){v/=1024;i++;}return v.toFixed(i?1:0).replace('.',',')+' '+u[i];}
function td(tr,t,c){const e=document.createElement('td');e.textContent=t;if(c)e.className=c;tr.appendChild(e);return e;}
function empty(tb,t){const tr=document.createElement('tr');td(tr,t,'mut');tb.appendChild(tr);}
async function post(url,obj){
  try{
    const r=await fetch(url,{method:'POST',headers:{'X-Token':T,'Content-Type':'application/json'},body:JSON.stringify(obj)});
    $('msg').textContent=r.ok?'':' Fehler: '+await r.text();
  }catch(e){$('msg').textContent=' Fehler: '+e;}
  load(true);
}
function setBlock(ip,on){if(on&&!confirm('IP '+ip+' blockieren (eingehend und ausgehend)?')){load(true);return;}post('/api/block',{ip:ip,on:on});}
function setProg(path,on){if(on&&!confirm('Programm blockieren (eingehend und ausgehend)?\n'+path)){load(true);return;}post('/api/prog',{path:path,on:on});}
function box(fn,key,checked){const c=document.createElement('input');c.type='checkbox';c.checked=checked;c.onchange=()=>fn(key,c.checked);return c;}
function measBtn(proc){const r=last&&last.measures.some(m=>m.proc===proc&&m.running);const b=document.createElement('button');b.className='pb'+(r?' run':'');b.textContent=r?'Messung stoppen':'Messen';b.onclick=e=>{e.stopPropagation();post('/api/measure',{proc:proc,action:r?'stop':'start'});};return b;}
function fmtD(s){const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return (h?h+':':'')+String(m).padStart(h?2:1,'0')+':'+String(x).padStart(2,'0');}
function renderMeas(j){
  const box=$('meas');box.textContent='';
  j.measures.slice().sort((a,b)=>(b.running-a.running)||a.proc.localeCompare(b.proc)).forEach(m=>{
    const c=document.createElement('div');c.className='mc'+(m.running?'':' done');
    const h=document.createElement('h3');h.textContent=m.proc+(m.running?' - Messung laeuft':' - Messung beendet');c.appendChild(h);
    const t=document.createElement('table');
    [['Start',m.start+' (Dauer '+fmtD(m.dur)+')'],['Empfangen',fmtB(m.bin)],['Gesendet',fmtB(m.bout)],['Gesamt',fmtB(m.bin+m.bout)],['Aktuell',m.running?fmtB(m.rate)+'/s':'-'],['Durchschnitt',fmtB(m.avg)+'/s'],['Spitze',fmtB(m.peak)+'/s']].forEach(([k,v])=>{const tr=document.createElement('tr');td(tr,k,'mut');td(tr,v,'n');t.appendChild(tr);});
    c.appendChild(t);
    const a=document.createElement('div');a.className='act';
    if(m.running){const b=document.createElement('button');b.textContent='Stopp';b.onclick=()=>post('/api/measure',{proc:m.proc,action:'stop'});a.appendChild(b);}
    else{const b=document.createElement('button');b.textContent='Neu starten';b.onclick=()=>post('/api/measure',{proc:m.proc,action:'start'});a.appendChild(b);}
    const x=document.createElement('button');x.textContent='Entfernen';x.onclick=()=>post('/api/measure',{proc:m.proc,action:'clear'});a.appendChild(x);
    c.appendChild(a);box.appendChild(c);
  });
}
function progBtn(path,blk){const b=document.createElement('button');b.className='pb';b.textContent=blk?'Prog. frei':'Prog. sperren';b.title=path;b.onclick=e=>{e.stopPropagation();setProg(path,!blk);};return b;}
function head(){
  const h=$('hd');h.textContent='';
  COLS.forEach(([k,l])=>{const th=document.createElement('th');th.textContent=l;
    if(k===sortCol){th.className='s';th.dataset.d=sortDir>0?' \u25B2':' \u25BC';}
    th.onclick=()=>{if(sortCol===k)sortDir=-sortDir;else{sortCol=k;sortDir=(k==='rate'||k==='bin'||k==='bout')?-1:1;}head();render();};
    h.appendChild(th);});
}
function cmp(a,b){let x=a[sortCol],y=b[sortCol];if(sortCol==='blk'){x=a.blocked?1:0;y=b.blocked?1:0;}
  if(typeof x==='number'&&typeof y==='number')return (x-y)*sortDir;return String(x).localeCompare(String(y),'de',{numeric:true})*sortDir;}
function connRow(x,indent){
  const tr=document.createElement('tr');if(x.blocked||x.progBlk)tr.className='blk';if(x.isNew)tr.className='new';
  const t0=document.createElement('td');
  if(x.prot){t0.textContent='\uD83D\uDD12';t0.title='Geschuetzt: '+x.prot;}else t0.appendChild(box(setBlock,x.remote,x.blocked));
  tr.appendChild(t0);
  td(tr,x.dir==='in'?'eingehend':'ausgehend',x.dir==='in'?'in':'');
  const tp=td(tr,(indent?'\u2003':'')+x.proc);
  if(!indent&&x.proc!=='?')tp.appendChild(measBtn(x.proc));
  if(!indent&&x.path)tp.appendChild(progBtn(x.path,x.progBlk));
  td(tr,x.pid,'n');td(tr,x.local);td(tr,x.remote);td(tr,x.name||'(kein Name)',x.name?'':'mut');td(tr,x.geo||'-',x.geo?'':'mut');
  td(tr,x.rport,'n');td(tr,x.state);td(tr,fmtB(x.bin),'n');td(tr,fmtB(x.bout),'n');td(tr,x.bin<0?'-':fmtB(x.rate)+'/s','n');
  return tr;
}
function render(){
  if(!last)return;const j=last;
  const q=$('q').value.toLowerCase(),d=$('d').value;
  const rows=j.conns.filter(x=>(!d||x.dir===d)&&(!q||(x.proc+' '+x.remote+' '+x.name+' '+x.geo).toLowerCase().includes(q))).sort(cmp);
  const tb=$('rows');tb.textContent='';
  if($('g').checked){
    const gr={};rows.forEach(x=>{(gr[x.proc]=gr[x.proc]||[]).push(x);});
    const groups=Object.keys(gr).map(k=>{const l=gr[k];return {k:k,l:l,bin:l.reduce((s,x)=>s+Math.max(0,x.bin),0),bout:l.reduce((s,x)=>s+Math.max(0,x.bout),0),rate:l.reduce((s,x)=>s+x.rate,0)};}).sort((a,b)=>b.rate-a.rate||b.bin-a.bin);
    groups.forEach(g=>{
      const tr=document.createElement('tr');tr.className='grp';
      td(tr,open.has(g.k)?'\u25BE':'\u25B8');td(tr,'');
      const tp=td(tr,g.k+' ('+g.l.length+')');
      const path=(g.l.find(x=>x.path)||{}).path;
      if(g.k!=='?')tp.appendChild(measBtn(g.k));
      if(path)tp.appendChild(progBtn(path,g.l.some(x=>x.progBlk)));
      for(let i=0;i<7;i++)td(tr,'');
      td(tr,fmtB(g.bin),'n');td(tr,fmtB(g.bout),'n');td(tr,fmtB(g.rate)+'/s','n');
      tr.onclick=()=>{open.has(g.k)?open.delete(g.k):open.add(g.k);render();};
      tb.appendChild(tr);
      if(open.has(g.k))g.l.forEach(x=>tb.appendChild(connRow(x,true)));
    });
  } else rows.forEach(x=>tb.appendChild(connRow(x,false)));
  renderMeas(j);
  const a=j.adapter;
  $('kIn').textContent=fmtB(a.inRate)+'/s';$('kOut').textContent=fmtB(a.outRate)+'/s';
  $('kTot').textContent=fmtB(a.inTotal)+' / '+fmtB(a.outTotal);$('kCnt').textContent=rows.length+' von '+j.conns.length;
  const rc=$('rec');rc.textContent='';
  if(!j.recent.length)empty(rc,'Noch keine neuen Verbindungen seit Start.');
  j.recent.forEach(r=>{const tr=document.createElement('tr');td(tr,r.time);td(tr,r.dir==='in'?'eingehend':'ausgehend',r.dir==='in'?'in':'');td(tr,r.proc);td(tr,r.remote);td(tr,r.rport,'n');rc.appendChild(tr);});
  const bb=$('blk');bb.textContent='';
  if(!j.blocked.length)empty(bb,'Keine.');
  j.blocked.forEach(b=>{const tr=document.createElement('tr');const t0=document.createElement('td');t0.appendChild(box(setBlock,b.ip,true));tr.appendChild(t0);td(tr,b.ip);td(tr,b.name||'(kein Name)',b.name?'':'mut');td(tr,b.geo||'-');bb.appendChild(tr);});
  const pg=$('prg');pg.textContent='';
  if(!j.progs.length)empty(pg,'Keine.');
  j.progs.forEach(p=>{const tr=document.createElement('tr');const t0=document.createElement('td');t0.appendChild(box(setProg,p.path,true));tr.appendChild(t0);td(tr,p.path);pg.appendChild(tr);});
  const ud=$('udp');ud.textContent='';
  j.udp.slice().sort((a,b)=>a.proc.localeCompare(b.proc)).forEach(u=>{const tr=document.createElement('tr');td(tr,u.proc);td(tr,u.pid,'n');td(tr,u.local);ud.appendChild(tr);});
  const pr=$('prot');pr.textContent='';
  j.protected.forEach(p=>{const tr=document.createElement('tr');td(tr,'\uD83D\uDD12');td(tr,p.ip);td(tr,p.why);pr.appendChild(tr);});
  $('log').textContent=(j.logFile?'Protokoll: '+j.logFile+'. ':'')+(j.estats?'':'Datenmenge je Verbindung nicht verfuegbar. ')+(j.geo?'Land/Anbieter ueber ipwho.is.':'Land/Anbieter abgeschaltet.');
  $('stat').textContent='Stand '+new Date().toLocaleTimeString('de-DE');
}
async function load(force){
  if($('p').checked&&!force)return;
  try{last=await (await fetch('/api/conns')).json();render();}
  catch(e){$('stat').textContent='Keine Verbindung zum Skript.';}
}
$('mb').onclick=()=>{const v=$('m').value.trim();if(v){setBlock(v,true);$('m').value='';}};
['q','d','g'].forEach(id=>$(id).addEventListener('input',render));
head();load();setInterval(load,2000);
</script></body></html>
'@
$html = $html.Replace('__TOKEN__', $token)

# Webserver starten (nur lokal)
$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("http://127.0.0.1:$Port/")
$listener.Start()
Write-Host "NetMonitor 2.2 laeuft: http://127.0.0.1:$Port/  (Beenden: Stopp-Knopf bzw. Strg+C)" -ForegroundColor Green
Write-Host "Protokoll-Ordner: $LogDir" -ForegroundColor Green
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/" }

try {
    while ($listener.IsListening) {
        $task = $listener.GetContextAsync()
        while (-not $task.AsyncWaitHandle.WaitOne(500)) { }
        $ctx = $task.Result
        $req = $ctx.Request
        $res = $ctx.Response
        try {
            $hostHdr = [string]$req.Headers['Host']
            if ($hostHdr -notin @("127.0.0.1:$Port", "localhost:$Port")) {
                Send-NetMonResponse $res 403 'text/plain' 'Host nicht erlaubt'
                continue
            }
            $path = $req.Url.AbsolutePath
            if ($req.HttpMethod -eq 'GET' -and $path -eq '/') {
                Send-NetMonResponse $res 200 'text/html; charset=utf-8' $html
            }
            elseif ($req.HttpMethod -eq 'GET' -and $path -eq '/api/conns') {
                Send-NetMonResponse $res 200 'application/json; charset=utf-8' (Get-NetMonData)
            }
            elseif ($req.HttpMethod -eq 'POST' -and ($path -eq '/api/block' -or $path -eq '/api/prog' -or $path -eq '/api/measure')) {
                if ([string]$req.Headers['X-Token'] -ne $token) {
                    Send-NetMonResponse $res 403 'text/plain' 'Token ungueltig'
                    continue
                }
                $reader = New-Object IO.StreamReader($req.InputStream, [Text.Encoding]::UTF8)
                $body = $reader.ReadToEnd() | ConvertFrom-Json
                if ($path -eq '/api/block') { Set-NetMonBlock -Ip ([string]$body.ip) -On ([bool]$body.on) }
                elseif ($path -eq '/api/prog') { Set-NetMonProgBlock -Path ([string]$body.path) -On ([bool]$body.on) }
                else { Set-NetMonMeasure -Proc ([string]$body.proc) -Action ([string]$body.action) }
                Send-NetMonResponse $res 200 'text/plain' 'ok'
            }
            else {
                Send-NetMonResponse $res 404 'text/plain' 'nicht gefunden'
            }
        }
        catch {
            try { Send-NetMonResponse $res 500 'text/plain' ([string]$_.Exception.Message) } catch { }
        }
    }
}
finally {
    $listener.Stop()
    $listener.Close()
    if ($null -ne $http) { $http.Dispose() }
    Write-Host 'NetMonitor beendet.' -ForegroundColor Yellow
}
