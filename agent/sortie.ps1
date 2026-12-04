<#
  La sortie manuelle du mode événement, sur le PC lui-même : elle marche sans
  MeshCentral ni relais (hors ligne le 03/12). Lancé par l'agent MeshCentral
  (compte SYSTEM), à part de pilote.ps1 pour rester sous la longueur de
  commande. Compatible Windows PowerShell 5.1.

  PNPL_PARAMS, avec `op` :
    sortie_pose     pose la sortie, juste après le mode événement : le script
                    du mode (maj.ps1 + pilote.ps1) arrive dans $PiloteSource,
                    que le worker place en tête de ce script
    sortie_retire   la retire (mode rendu depuis AVDiagram) ; le journal reste
    sortie_lue      { evenement, pose, sorties } : les sorties pas encore
                    remontées à AVDiagram
    sortie_vue      { le: [...] } : ces sorties sont remontées
  Sortie : PNPL1:<jeton>:<JSON en base64>, comme pilote.ps1.

  Pose : C:\ProgramData\PointeNoire\sortie (SYSTEM et Administrateurs seuls
  y écrivent), la tâche PointeNoire-Sortie (SYSTEM, sans déclencheur, que tout
  compte connecté peut lancer) et l'icône « Sortir du mode événement » du
  Bureau public. L'icône demande confirmation, puis lance la tâche, qui joue
  le même retour que « désactiver » depuis AVDiagram : chaque réglage reprend
  sa valeur d'avant. Chaque sortie s'inscrit dans journal.json, que le relais
  relit et remonte dans Parc › Postes quand il joint de nouveau le PC.
#>

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$base = Join-Path $env:ProgramData 'PointeNoire'
$dossier = Join-Path $base 'sortie'
$journal = Join-Path $dossier 'journal.json'
$tache = 'PointeNoire-Sortie'
$icone = Join-Path $env:PUBLIC 'Desktop\Sortir du mode événement.lnk'
$result = [ordered]@{ op = $null; ok = $false; detail = '' }

function Write-Texte([string]$Chemin, [string]$Texte, [bool]$Bom) {
    [IO.File]::WriteAllText($Chemin, $Texte, (New-Object System.Text.UTF8Encoding $Bom))
}

# Le journal, des plus récentes aux plus anciennes. Windows PowerShell 5.1 rend
# un tableau JSON comme un seul objet : les parenthèses le déroulent.
function Read-Journal {
    if (-not (Test-Path $journal)) { return @() }
    try { @((Get-Content -Raw -Encoding UTF8 $journal | ConvertFrom-Json) | Where-Object { $_ }) } catch { @() }
}

# Côté SYSTEM, lancé par la tâche : le retour de pilote.ps1, puis le journal.
$scriptSysteme = @'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$journal = Join-Path $dir 'journal.json'
$le = (Get-Date).ToString('o')
$compte = [string](Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue).UserName
$ok = $false
$detail = ''
try {
    $env:PNPL_NONCE = 'local'
    $env:PNPL_PARAMS = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('{"op":"evenement","actif":false}'))
    $out = & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $dir 'pilote.ps1') 2>&1 | Out-String
    $ligne = @($out -split "`r?`n" | Where-Object { $_.StartsWith('PNPL1:local:') }) | Select-Object -Last 1
    if ($ligne) {
        $r = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ligne.Substring(12))) | ConvertFrom-Json
        $ok = [bool]$r.ok
        $detail = [string]$r.detail
    } else { $detail = 'pas de réponse du mode événement : ' + $out.Trim() }
} catch { $detail = $_.Exception.Message }
if ($detail.Length -gt 600) { $detail = $detail.Substring(0, 599) + '…' }
$entree = [ordered]@{ le = $le; compte = $compte; ok = $ok; detail = $detail; remonte = $false }
$lus = @()
if (Test-Path $journal) { try { $lus = @((Get-Content -Raw -Encoding UTF8 $journal | ConvertFrom-Json) | Where-Object { $_ }) } catch { } }
$tout = @(@($entree) + $lus | Select-Object -First 20)
$sans = New-Object System.Text.UTF8Encoding $false
[IO.File]::WriteAllText($journal, (ConvertTo-Json -InputObject $tout -Depth 3), $sans)
[IO.File]::WriteAllText((Join-Path $dir 'resultat.json'), (ConvertTo-Json -InputObject $entree -Compress), $sans)
# Rendu : l'icône et la tâche s'en vont, le journal reste pour le relais.
if ($ok) {
    Remove-Item (Join-Path $env:PUBLIC 'Desktop\Sortir du mode événement.lnk') -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $dir 'pilote.ps1'), (Join-Path $dir 'sortie.ps1') -Force -ErrorAction SilentlyContinue
    & schtasks.exe /delete /tn 'PointeNoire-Sortie' /f | Out-Null
}
'@

# Côté compte, lancé par l'icône : la confirmation, la tâche, puis son bilan.
$scriptCompte = @'
Add-Type -AssemblyName System.Windows.Forms
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$titre = 'Mode événement'
$f = Join-Path $dir 'resultat.json'
function Show-Boite([string]$Texte, [string]$Icone, [string]$Boutons = 'OK') {
    $haut = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true }
    # « Non » par défaut sur la question : Entrée ne sort pas du mode par mégarde.
    $defaut = if ($Boutons -eq 'YesNo') { 'Button2' } else { 'Button1' }
    try { [System.Windows.Forms.MessageBox]::Show($haut, $Texte, $titre, $Boutons, $Icone, $defaut) } finally { $haut.Dispose() }
}
$q = Show-Boite "Sortir ce PC du mode événement ?`n`nChaque réglage reprend sa valeur d'avant : Windows Update, la veille, les notifications, Teams et l'écran. Les redémarrages redeviennent possibles.`n`nÀ faire après le direct, ou si AVDiagram ne joint plus le PC." 'Warning' 'YesNo'
if ($q -ne 'Yes') { return }
$avant = if (Test-Path $f) { (Get-Item $f).LastWriteTimeUtc } else { [datetime]::MinValue }
& schtasks.exe /run /tn 'PointeNoire-Sortie' | Out-Null
if ($LASTEXITCODE) {
    Show-Boite "Windows a refusé de lancer la sortie (code $LASTEXITCODE). Le PC reste en mode événement : demandez à la régie de le désactiver depuis AVDiagram." 'Error' | Out-Null
    return
}
for ($i = 0; $i -lt 180; $i++) {
    Start-Sleep -Seconds 1
    if ((Test-Path $f) -and (Get-Item $f).LastWriteTimeUtc -gt $avant) { break }
}
if (-not ((Test-Path $f) -and (Get-Item $f).LastWriteTimeUtc -gt $avant)) {
    Show-Boite "La sortie n'a pas répondu en 3 minutes. Regardez l'icône « État du poste » : elle dit si le mode événement est encore actif." 'Warning' | Out-Null
    return
}
$r = Get-Content -Raw -Encoding UTF8 $f | ConvertFrom-Json
if ($r.ok) { Show-Boite "Le PC est sorti du mode événement.`n`n$($r.detail)" 'Information' | Out-Null }
else { Show-Boite "La sortie a échoué, le PC reste en mode événement :`n`n$($r.detail)" 'Error' | Out-Null }
'@

function Install-Sortie {
    if (-not (Test-Path (Join-Path $base 'mode-evenement.json'))) { $result.ok = $true; $result.detail = 'mode événement inactif : sortie manuelle pas posée'; return }
    if (-not $PiloteSource) { throw 'le script du mode événement manque à la pose' }
    if (-not (Test-Path $dossier)) { New-Item -ItemType Directory -Path $dossier -Force | Out-Null }
    # SYSTEM propriétaire de tout, et seul à écrire avec les Administrateurs :
    # un compte ne peut pas changer ce que la tâche lance en SYSTEM.
    & icacls.exe $dossier /setowner '*S-1-5-18' /T /C /Q | Out-Null
    & icacls.exe $dossier /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' /Q | Out-Null
    if ($LASTEXITCODE) { throw "droits du dossier de sortie refusés (icacls $LASTEXITCODE)" }
    if (@(Get-ChildItem $dossier -Force).Count) { & icacls.exe (Join-Path $dossier '*') /reset /T /C /Q | Out-Null }
    # Le script voyage avec ses lignes '@ échappées (voir pilot.with_pilote_source).
    Write-Texte (Join-Path $dossier 'pilote.ps1') ($PiloteSource -replace "(?m)^~'@", "'@") $true
    Write-Texte (Join-Path $dossier 'sortie-systeme.ps1') $scriptSysteme $true
    Write-Texte (Join-Path $dossier 'sortie.ps1') $scriptCompte $true
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $action = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $dossier 'sortie-systeme.ps1')`""
    $reglages = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $tache -Action $action -Settings $reglages -Principal $principal -Force | Out-Null
    # Lecture et lancement pour les comptes connectés (AU) : schtasks /run
    # depuis l'icône, sans droits d'administrateur.
    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    $t = $svc.GetFolder('\').GetTask($tache)
    $sd = $t.GetSecurityDescriptor(4)
    if ($sd -notmatch ';;;AU\)') { $t.SetSecurityDescriptor($sd + '(A;;GRGX;;;AU)', 0) }
    $w = New-Object -ComObject WScript.Shell
    $l = $w.CreateShortcut($icone)
    $l.TargetPath = $ps
    $l.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $dossier 'sortie.ps1')`""
    $l.IconLocation = "$env:SystemRoot\System32\shell32.dll,27"
    $l.Description = 'Sortir ce PC du mode événement, avec confirmation, sans passer par AVDiagram'
    $l.Save()
    $result.ok = $true
    $result.detail = 'sortie manuelle posée : icône « Sortir du mode événement » sur le Bureau'
}

function Remove-Sortie {
    Remove-Item $icone -Force -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $tache -Confirm:$false -ErrorAction SilentlyContinue
    foreach ($n in @('pilote.ps1', 'sortie-systeme.ps1', 'sortie.ps1', 'resultat.json')) { Remove-Item (Join-Path $dossier $n) -Force -ErrorAction SilentlyContinue }
    $result.ok = $true
    $result.detail = 'sortie manuelle retirée'
}

try {
    $p = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:PNPL_PARAMS)) | ConvertFrom-Json
    $result.op = $p.op
    switch ($p.op) {
        'sortie_pose' { Install-Sortie }
        'sortie_retire' { Remove-Sortie }
        'sortie_lue' {
            $result.evenement = (Test-Path (Join-Path $base 'mode-evenement.json'))
            $result.pose = [bool]((Test-Path $icone) -and (Get-ScheduledTask -TaskName $tache -ErrorAction SilentlyContinue))
            $result.sorties = @(Read-Journal | Where-Object { -not $_.remonte } | Select-Object -First 10 | ForEach-Object { [ordered]@{ le = [string]$_.le; compte = [string]$_.compte; ok = [bool]$_.ok; detail = [string]$_.detail } })
            $result.ok = $true
        }
        'sortie_vue' {
            $vues = @($p.le | ForEach-Object { [string]$_ })
            $tout = @(Read-Journal)
            foreach ($e in $tout) { if ($vues -contains [string]$e.le) { $e.remonte = $true } }
            if ($tout.Count) { Write-Texte $journal (ConvertTo-Json -InputObject $tout -Depth 3) $false }
            $result.ok = $true
            $result.detail = "$($vues.Count) sortie(s) remontée(s)"
        }
        default { $result.detail = "opération inconnue : $($p.op)" }
    }
} catch {
    $result.ok = $false
    $i = $_.InvocationInfo
    $result.detail = "$($_.Exception.Message) (sortie.ps1, ligne $($i.ScriptLineNumber))"
}
$json = $result | ConvertTo-Json -Compress -Depth 5
'PNPL1:' + $env:PNPL_NONCE + ':' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
