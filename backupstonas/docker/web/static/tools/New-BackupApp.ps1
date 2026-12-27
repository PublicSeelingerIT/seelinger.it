<#
.SYNOPSIS
Legt die Microsoft-App fuer BackupsToNAS an und erzeugt ein Geheimnis. Wird im Dashboard unter Einstellungen > Anbieter > Microsoft kopiert.

.DESCRIPTION
WER:   Globaler Administrator des Microsoft-365-Mandanten (Anmeldung im Browser). Auf dem PC reicht ein normaler Windows-Benutzer.
WO:    Windows-PC, Windows PowerShell ISE (5.1), neues Skriptfenster, F5.
WOMIT: Dieser Block, Module Microsoft.Graph.* (werden bei Bedarf fuer den Benutzer installiert).

Eingabe:
- Optional     $Dashboard      Adresse des Dashboards, dorthin leitet Microsoft nach der Anmeldung zurueck (setzt der Kopieren-Knopf ein).
- Pflichtfeld  Microsoft-Anmeldung im Browser, Bestaetigung der angezeigten Rechte.

Ablauf in Kurzfassung:
1. Pruefung: Module vorhanden, Anmeldung als Administrator.
2. Durchfuehrung: App "BackupsToNAS Konten" anlegen oder weiterverwenden (private und Geschaeftskonten), Ruecksprung-Adressen und Rechte setzen
   (Files.ReadWrite, User.Read, offline_access), Zustimmung fuer den eigenen Mandanten, Geheimnis fuer 24 Monate.
3. Ergebnis: ID, Geheimnis und Ablaufdatum liegen in der Zwischenablage und werden im Dashboard eingefuegt. Nichts davon wird angezeigt oder gespeichert,
   nach Enter wird die Zwischenablage geleert. Eine schon vorhandene App "BackupsToNAS" bleibt unberuehrt.
#>
# Ersteller Torsten Seelinger und Claude
# Datum 2026-12-26
# Version 1.0
$Dashboard = 'https://backup.example.com'

$ErrorActionPreference = 'Stop'
$name = 'BackupsToNAS Konten'
$perms = 'Files.ReadWrite', 'User.Read', 'offline_access'
$redirects = @(($Dashboard.TrimEnd('/') + '/oauth/callback'), 'http://localhost:53682/')
Write-Host "Start: $(Get-Date -Format 'dd.MM.yyyy HH:mm:ss')" -ForegroundColor Cyan

try {
    # 1) Pruefung
    Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force -ErrorAction SilentlyContinue
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    foreach ($m in 'Microsoft.Graph.Authentication', 'Microsoft.Graph.Applications', 'Microsoft.Graph.Identity.SignIns') {
        if (-not (Get-Module -ListAvailable -Name $m)) {
            Write-Host "Installiere Modul $m (nur fuer diesen Benutzer) ..."
            if (-not (Get-PackageProvider -ListAvailable -Name NuGet -ErrorAction SilentlyContinue)) { Install-PackageProvider -Name NuGet -MinimumVersion 2.8.5.201 -Scope CurrentUser -Force | Out-Null }
            Install-Module $m -Scope CurrentUser -Force -AllowClobber
        }
    }
    Import-Module Microsoft.Graph.Authentication
    $opt = Get-Command Set-MgGraphOption -ErrorAction SilentlyContinue
    if ($opt -and $opt.Parameters.ContainsKey('DisableLoginByWAM')) { Set-MgGraphOption -DisableLoginByWAM $true }  # in der ISE bleibt das Windows-Anmeldefenster sonst oft unsichtbar
    $scopes = 'Application.ReadWrite.All', 'DelegatedPermissionGrant.ReadWrite.All'
    Write-Host 'Bitte im Browser als Globaler Administrator anmelden ...'
    try { Connect-MgGraph -Scopes $scopes -NoWelcome }
    catch {
        Write-Host 'Das Browserfenster ging nicht. Zweiter Weg: Adresse und Code aus der naechsten Zeile im Browser eingeben.' -ForegroundColor Yellow
        Connect-MgGraph -Scopes $scopes -UseDeviceAuthentication -NoWelcome
    }
    if (-not (Get-MgContext)) { throw 'Keine Anmeldung bei Microsoft.' }

    # 2) Durchfuehrung
    $graph = Get-MgServicePrincipal -Filter "appId eq '00000003-0000-0000-c000-000000000000'"
    $app = @(Get-MgApplication -Filter "displayName eq '$name'")
    if ($app.Count -gt 1) { throw "Es gibt mehrere Apps mit dem Namen '$name'. Bitte in entra.microsoft.com bis auf eine loeschen." }
    if ($app.Count -eq 1) {
        $app = $app[0]
        $all = @(@($app.Web.RedirectUris) + $redirects | Where-Object { $_ } | Select-Object -Unique)
        Update-MgApplication -ApplicationId $app.Id -Web @{ RedirectUris = $all }
        Write-Host "App '$name' gibt es schon, sie wird weiterverwendet."
    } else {
        $access = foreach ($p in $perms) {
            $s = $graph.Oauth2PermissionScopes | Where-Object Value -eq $p
            if (-not $s) { throw "Berechtigung nicht gefunden: $p" }
            @{ Id = $s.Id; Type = 'Scope' }
        }
        $app = New-MgApplication -DisplayName $name -SignInAudience 'AzureADandPersonalMicrosoftAccount' -Api @{ RequestedAccessTokenVersion = 2 } `
            -Web @{ RedirectUris = $redirects } -RequiredResourceAccess @(@{ ResourceAppId = $graph.AppId; ResourceAccess = @($access) })
        Write-Host "App '$name' angelegt."
    }
    $sp = Get-MgServicePrincipal -Filter "appId eq '$($app.AppId)'"
    if (-not $sp) { $sp = New-MgServicePrincipal -AppId $app.AppId }
    $grant = Get-MgOauth2PermissionGrant -Filter "clientId eq '$($sp.Id)' and consentType eq 'AllPrincipals'"
    if (-not $grant) {
        New-MgOauth2PermissionGrant -ClientId $sp.Id -ConsentType 'AllPrincipals' -ResourceId $graph.Id -Scope ($perms -join ' ') | Out-Null
        Write-Host 'Zustimmung fuer den eigenen Mandanten erteilt.'
    }
    # Microsoft erlaubt hier hoechstens zwei Geheimnisse: das aelteste weicht, das zuletzt benutzte bleibt bis zum Einfuegen gueltig
    $old = @((Get-MgApplication -ApplicationId $app.Id).PasswordCredentials | Sort-Object StartDateTime)
    if ($old.Count -ge 2) { Remove-MgApplicationPassword -ApplicationId $app.Id -KeyId $old[0].KeyId }
    $end = (Get-Date).AddMonths(24)
    $pw = Add-MgApplicationPassword -ApplicationId $app.Id -PasswordCredential @{ DisplayName = 'BackupsToNAS ' + (Get-Date -Format 'yyyy-MM-dd'); EndDateTime = $end }

    # 3) Ergebnis
    Set-Clipboard -Value ('BTN-MS;{0};{1};{2}' -f $app.AppId, $pw.SecretText, $end.ToString('yyyy-MM-dd'))
    $pw = $null
    Write-Host ''
    Write-Host 'FERTIG. Alles liegt in der Zwischenablage.' -ForegroundColor Green
    Write-Host 'Jetzt im Dashboard unter Einstellungen > Anbieter > Microsoft ins Feld klicken und Strg+V druecken.'
    Read-Host 'Wenn das Dashboard "Gespeichert" meldet, hier Enter druecken (leert die Zwischenablage)' | Out-Null
    Set-Clipboard -Value ' '
    Write-Host 'Zwischenablage geleert.'
} catch {
    Write-Host ('FEHLER: ' + $_.Exception.Message) -ForegroundColor Red
} finally {
    $pw = $null
    if (Get-Command Disconnect-MgGraph -ErrorAction SilentlyContinue) { Disconnect-MgGraph -ErrorAction SilentlyContinue | Out-Null }
}
