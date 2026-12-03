<#
  Services de mise à jour du mode événement, envoyé devant pilote.ps1 pour
  l'op `evenement` seulement (la commande reste sous la longueur permise).
  Utilise Get-Valeur, Set-Valeur, Write-Utf8, $base et les clés des comptes
  de pilote.ps1, définis avant l'appel.
  Comptes : tous ceux du poste, leur ruche chargée le temps du réglage.
  Compatible Windows PowerShell 5.1.
#>

# La pause ne retient ni le Microsoft Store ni les définitions de Defender, et
# Windows Famille ignore les stratégies de Windows Update : pendant le mode, les
# services de mise à jour sont désactivés et arrêtés. Windows (WaaSMedicSvc)
# peut les relancer : la tâche PointeNoire-Evenement les recoupe toutes les
# 15 minutes tant que mode-evenement.json existe, puis s'efface.
$servicesMaj = @('wuauserv', 'UsoSvc', 'InstallService')
$tacheGarde = 'PointeNoire-Evenement'
# Teams (nouveau et classique), Slack, Discord, WhatsApp : leurs fenêtres
# d'appel et de message passent par-dessus le diaporama, réglages Windows
# coupés ou non (photo de Vannh, PN15, 03/12). Le mode les ferme, bloque leur
# lancement (Image File Execution Options) et la garde les referme (même
# liste dans $scriptGarde, vérifié par les tests).
$applisDirect = @('ms-teams', 'Teams', 'slack', 'Discord', 'WhatsApp')
$cleIfeo = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options'
$cleOutlook = 'Software\Microsoft\Office\16.0\Outlook\Preferences'
$scriptGarde = @'
$fichier = Join-Path $env:ProgramData 'PointeNoire\mode-evenement.json'
if (-not (Test-Path $fichier)) {
    Unregister-ScheduledTask -TaskName 'PointeNoire-Evenement' -Confirm:$false -ErrorAction SilentlyContinue
    return
}
$e = Get-Content -Raw $fichier | ConvertFrom-Json
if (@($e.parties) -contains 'windows_update') {
    foreach ($n in @('wuauserv', 'UsoSvc', 'InstallService')) {
        & sc.exe config $n start= disabled | Out-Null
        Stop-Service -Name $n -Force -ErrorAction SilentlyContinue
    }
}
if (@($e.parties) -contains 'notifications') { Get-Process -Name 'ms-teams', 'Teams', 'slack', 'Discord', 'WhatsApp' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue }
'@

# Le démarrage d'un service, lu dans le registre : Start (2 auto, 3 manuel,
# 4 désactivé) et DelayedAutostart, que Get-Service ne rend pas en 5.1.
function Get-Demarrage([string]$Nom) {
    $cle = "HKLM:\SYSTEM\CurrentControlSet\Services\$Nom"
    if (-not (Test-Path $cle)) { return $null }
    $svc = Get-Service -Name $Nom -ErrorAction SilentlyContinue
    [ordered]@{
        start   = Get-Valeur $cle 'Start'
        differe = Get-Valeur $cle 'DelayedAutostart'
        marche  = [bool]($svc -and $svc.Status -eq 'Running')
    }
}

function Set-Demarrage([string]$Nom, $Avant) {
    $mot = switch ([int]$Avant.start) { 2 { if ($Avant.differe -eq 1) { 'delayed-auto' } else { 'auto' } } 3 { 'demand' } 4 { 'disabled' } default { $null } }
    if ($mot) { & sc.exe config $Nom start= $mot | Out-Null }
    if ($Avant.marche) { Start-Service -Name $Nom -ErrorAction SilentlyContinue }
}

# La garde, partagée par Windows Update et les notifications : toutes les
# 15 minutes, au démarrage et à chaque ouverture de session.
function Register-Garde {
    $f = Join-Path $base 'evenement-garde.ps1'
    Write-Utf8 $f $scriptGarde
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$f`""
    $quand = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
    $reglages = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
    $session = New-ScheduledTaskTrigger -AtLogOn
    $session.Delay = 'PT1M'
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $tacheGarde -Action $action -Trigger @($quand, (New-ScheduledTaskTrigger -AtStartup), $session) -Settings $reglages -Principal $principal -Force | Out-Null
}

function Stop-ServicesMaj($Avant) {
    $Avant.services = [ordered]@{}
    $ko = @()
    foreach ($n in $servicesMaj) {
        $d = Get-Demarrage $n
        if (-not $d) { continue }
        $Avant.services[$n] = $d
        & sc.exe config $n start= disabled | Out-Null
        if ($LASTEXITCODE -ne 0) { $ko += "$n (sc.exe $LASTEXITCODE)" }
        try { Stop-Service -Name $n -Force -ErrorAction Stop } catch { $ko += "$n (arrêt refusé)" }
    }
    Register-Garde
    if ($ko.Count) { return "services de mise à jour arrêtés, sauf : $($ko -join ', ')" }
    'services de mise à jour et du Store arrêtés'
}

# $partiesRestantes : posé par Disable-Evenement, les parties gardées actives.
function Remove-Garde {
    if (@($partiesRestantes) | Where-Object { $_ -in @('windows_update', 'notifications') }) { return }
    Unregister-ScheduledTask -TaskName $tacheGarde -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $base 'evenement-garde.ps1') -Force -ErrorAction SilentlyContinue
}

function Start-ServicesMaj($Avant) {
    Remove-Garde
    if (-not $Avant.services) { return $null }
    foreach ($p in @($Avant.services.PSObject.Properties)) { Set-Demarrage $p.Name $p.Value }
    'services de mise à jour rendus'
}

# Tous les comptes du poste, session ouverte ou non : un mode posé PC
# verrouillé (PN15, 24/11) ne réglait aucun compte, et les notifications
# revenaient à l'ouverture de session.
$cleProfils = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
function Get-Comptes {
    @(Get-ChildItem $cleProfils -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -match '^S-1-5-21-[\d-]+$' } | Where-Object {
        $chemin = [string](Get-ItemProperty $_.PSPath).ProfileImagePath
        (Test-Path "Registry::HKEY_USERS\$($_.PSChildName)") -or ($chemin -and (Test-Path (Join-Path $chemin 'NTUSER.DAT')))
    } | ForEach-Object { $_.PSChildName })
}

# Lance $Bloc sur la ruche du compte : celle de sa session, ou NTUSER.DAT
# chargé le temps du réglage.
function Invoke-Ruche([string]$Sid, [scriptblock]$Bloc) {
    # Noms à part : $Bloc voit les variables de cette fonction.
    if (Test-Path "Registry::HKEY_USERS\$Sid") { return & $Bloc "Registry::HKEY_USERS\$Sid" }
    $ruchePN = [string](Get-ItemProperty "$cleProfils\$Sid" -ErrorAction SilentlyContinue).ProfileImagePath
    if (-not $ruchePN -or -not (Test-Path (Join-Path $ruchePN 'NTUSER.DAT'))) { return }
    $ruchePN = Join-Path $ruchePN 'NTUSER.DAT'
    $cleRuchePN = 'PNEV_' + ($Sid -replace '-', '_')
    & cmd.exe /c "reg load `"HKU\$cleRuchePN`" `"$ruchePN`" >nul 2>&1"
    if ($LASTEXITCODE) { return }
    try { & $Bloc "Registry::HKEY_USERS\$cleRuchePN" }
    finally {
        [GC]::Collect(); [GC]::WaitForPendingFinalizers()
        & cmd.exe /c "reg unload `"HKU\$cleRuchePN`" >nul 2>&1"
    }
}

function Set-Notifications($Avant, [string]$Sid) {
    Invoke-Ruche $Sid {
        param($h)
        $Avant.toasts[$Sid] = Get-Valeur "$h\$cleToast" 'ToastEnabled'
        $Avant.global[$Sid] = Get-Valeur "$h\$cleNotif" 'NOC_GLOBAL_SETTING_TOASTS_ENABLED'
        Set-Valeur "$h\$cleToast" 'ToastEnabled' 0 'DWord'
        Set-Valeur "$h\$cleNotif" 'NOC_GLOBAL_SETTING_TOASTS_ENABLED' 0 'DWord'
        # Outlook de bureau affiche ses propres alertes de nouveau message.
        if ($null -ne $Avant.outlook -and (Test-Path "$h\Software\Microsoft\Office\16.0\Outlook")) {
            $Avant.outlook[$Sid] = Get-Valeur "$h\$cleOutlook" 'NewmailDesktopAlerts'
            Set-Valeur "$h\$cleOutlook" 'NewmailDesktopAlerts' 0 'DWord'
        }
    }
}

# Ferme les applis de discussion et bloque leur lancement : Windows lance
# systray.exe (qui ne fait rien) à leur place. Le Debugger d'avant est gardé.
function Stop-Applis($Avant) {
    $Avant.applis = [ordered]@{}
    foreach ($a in $applisDirect) {
        $Avant.applis[$a] = Get-Valeur "$cleIfeo\$a.exe" 'Debugger'
        Set-Valeur "$cleIfeo\$a.exe" 'Debugger' 'systray.exe' 'String'
    }
    Get-Process -Name $applisDirect -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Register-Garde
    'Teams et applis de discussion fermés'
}

function Start-Applis($Avant) {
    Remove-Garde
    if (-not $Avant.applis) { return $null }
    foreach ($p in @($Avant.applis.PSObject.Properties)) {
        Set-Valeur "$cleIfeo\$($p.Name).exe" 'Debugger' $p.Value 'String'
    }
    'applis de discussion permises (rouvertes à la prochaine session)'
}

function Set-Conseils($Avant, [string]$Sid) {
    Invoke-Ruche $Sid {
        param($h)
        $c = [ordered]@{ scoobe = (Get-Valeur "$h\$cleScoobe" 'ScoobeSystemSettingEnabled') }
        foreach ($n in $valeursConseils) { $c[$n] = Get-Valeur "$h\$cleCdm" $n; Set-Valeur "$h\$cleCdm" $n 0 'DWord' }
        Set-Valeur "$h\$cleScoobe" 'ScoobeSystemSettingEnabled' 0 'DWord'
        $Avant.conseils[$Sid] = $c
    }
}

# Relance d'un mode déjà actif : la pause repart pour $Jours jours, les
# services posés avant leur arrêt sont arrêtés, les comptes pas encore
# réglés (PC verrouillé à l'activation) le sont.
function Add-Complement($etat, $demandees, [int]$Jours) {
    $complement = @()
    if (@($etat.parties) -contains 'windows_update' -and $demandees -contains 'windows_update') {
        $fin = (Get-Date).ToUniversalTime().AddDays($Jours)
        foreach ($n in @('PauseUpdatesExpiryTime', 'PauseFeatureUpdatesEndTime', 'PauseQualityUpdatesEndTime')) { Set-Valeur $cleWU $n $fin.ToString('yyyy-MM-ddTHH:mm:ssZ') 'String' }
        $complement += "pause prolongée jusqu'au $($fin.ToLocalTime().ToString('dd/MM HH:mm'))"
        if (-not $etat.services) {
            $avant = [ordered]@{ services = $null }
            $complement += Stop-ServicesMaj $avant
            $etat | Add-Member -NotePropertyName services -NotePropertyValue $avant.services -Force
        }
    }
    if (@($etat.parties) -contains 'notifications' -and $demandees -contains 'notifications' -and -not $etat.applis) {
        $avant = [ordered]@{ applis = $null }
        $complement += Stop-Applis $avant
        $etat | Add-Member -NotePropertyName applis -NotePropertyValue $avant.applis -Force
    }
    foreach ($partie in @('notifications', 'conseils')) {
        if (@($etat.parties) -notcontains $partie -or $demandees -notcontains $partie) { continue }
        $cle = $(if ($partie -eq 'notifications') { 'toasts' } else { 'conseils' })
        $connus = @(@($etat.$cle.PSObject.Properties) | Where-Object { $_ } | ForEach-Object { $_.Name })
        $avant = [ordered]@{ toasts = [ordered]@{}; global = [ordered]@{}; outlook = [ordered]@{}; conseils = [ordered]@{} }
        foreach ($sid in @(Get-Comptes | Where-Object { $connus -notcontains $_ })) {
            if ($partie -eq 'notifications') { Set-Notifications $avant $sid } else { Set-Conseils $avant $sid }
        }
        if (-not $avant[$cle].Count) { continue }
        foreach ($k in @($(if ($partie -eq 'notifications') { 'toasts', 'global', 'outlook' } else { 'conseils' }))) {
            if (-not $etat.$k) { $etat | Add-Member -NotePropertyName $k -NotePropertyValue ([pscustomobject]@{}) -Force }
            foreach ($sid in @($avant[$k].Keys)) { $etat.$k | Add-Member -NotePropertyName $sid -NotePropertyValue $avant[$k][$sid] -Force }
        }
        $complement += "$(if ($partie -eq 'notifications') { 'notifications coupées' } else { 'conseils Windows coupés' }) pour $($avant[$cle].Count) compte(s) de plus"
    }
    $complement
}
