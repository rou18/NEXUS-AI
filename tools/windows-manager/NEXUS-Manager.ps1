[CmdletBinding()]
param(
    [ValidateSet('Start','Stop','Status','Repair','Open','SaveLayout','RestoreLayout','InstallShortcuts',
        'EnableAutoStart','DisableAutoStart','ArmBootCheck','VerifyBoot','AcknowledgeBoot')][string]$Action='Status',
    [ValidateSet('Basic','Full','Unattended','Development')][string]$Mode='Basic',
    [string]$Service, [string]$Root, [string]$Digest, [switch]$Json
)
$ErrorActionPreference='Stop'
foreach ($name in @('GH_TOKEN','GITHUB_TOKEN','GH_ENTERPRISE_TOKEN','GITHUB_ENTERPRISE_TOKEN')) {
    [Environment]::SetEnvironmentVariable($name,$null,'Process')
}
. (Join-Path $PSScriptRoot 'manager\Lifecycle.ps1')
. (Join-Path $PSScriptRoot 'manager\Services.ps1')
. (Join-Path $PSScriptRoot 'manager\Windows.ps1')

function Save-Owners {
    Write-NexusJson $ownerFile @{version=1;services=@($owners.Values)}
}
function Get-Checkpoint([bool]$Update) {
    $a=@('-B','-X','utf8',(Join-Path $PSScriptRoot 'manager\checkpoints.py'),'--root',$Root)
    if ($Update) { $a+=@('--boot-id',$boot,'--journal',(Join-Path $directory 'boot.json')) }
    if ($Action -eq 'AcknowledgeBoot') {
        if ($Digest -notmatch '^[a-f0-9]{64}$') { throw 'Specify the reviewed checkpoint SHA-256 with -Digest' }
        $a+=@('--ack-digest',$Digest)
    }
    try { Invoke-NexusPython $python $a $Root 35 }
    catch { [pscustomobject]@{ok=$false;hold_agents=$true;hold_api=$true;emergency_stop=$null;error='Inventory unavailable'} }
}
function Get-Gate($Id) {
    if (!$checkpoint.ok) {return 'Checkpoint inventory unavailable'}
    if ($checkpoint.emergency_stop -or [IO.File]::Exists((Join-Path $stateRoot 'STOP'))) {return 'Emergency STOP is set'}
    if ($Id -eq 'api' -and $checkpoint.hold_api) {return 'Review pending API queue or changed boot checkpoints'}
    if ($Id -in @('improve','chat') -and $checkpoint.hold_agents) {return 'Review interrupted work or changed boot checkpoints'}
    if ($Id -in @('improve','chat','api') -and (Read-NexusJson (Join-Path $Root 'config\desktop.example.json')).mode -ne 'local') {
        return 'Local-only model configuration required'
    }
}
function Log-Result($Id,$Outcome,$State) {
    # Persist classifications only; external command output and environment values stay out of logs.
    $entry=@{at=[DateTime]::UtcNow.ToString('o');boot=$boot;action=$Action;mode=$Mode;service=$Id;outcome=$Outcome;state=$State}
    [IO.File]::AppendAllText((Join-Path $directory ('events-'+(Get-Date -Format 'yyyy-MM')+'.jsonl')),
        ((ConvertTo-Json $entry -Compress)+[Environment]::NewLine),[Text.UTF8Encoding]::new($false))
}
function Result($Item,$Probe,$Outcome,[string]$Reason='') {
    $ownership='ExternalOrAbsent'
    if (Get-NexusOwnedProcess $owners[$Item.Id] $boot) {$ownership='Managed'}
    if ($Action -ne 'Status') { Log-Result $Item.Id $Outcome $Probe.State }
    [pscustomobject]@{Id=$Item.Id;State=$Probe.State;Outcome=$Outcome;Pid=$Probe.Pid;Port=$Probe.Port;
        Ownership=$ownership;Detail=if($Reason){$Reason}else{$Probe.Detail}}
}
function Probe($Item) {
    try {
        $out=Get-NexusProbe -Service $Item -Root $Root
        if (!$out -or !$out.State) {throw 'No service probe'}
        $out
    } catch { [pscustomobject]@{State='Unknown';Detail='Service identity or health could not be verified'} }
}
function Get-WindowsForLayout {
    foreach ($s in $catalog) {
        if (!$s.Interactive) { continue }
        $p=Probe $s
        $owned=Get-NexusOwnedProcess $owners[$s.Id] $boot
        if ($owned) { [pscustomobject]@{Id=$s.Id;Pid=$owned.Id} }
        elseif ($p.State -eq 'Ready' -and $p.Pid) { [pscustomobject]@{Id=$s.Id;Pid=$p.Pid} }
    }
}
function Stop-Owned($Item,$Process) {
    if ($Item.Id -eq 'improve') {
        $answer=Invoke-NexusPython $python @('-B','-X','utf8','-m','nexus','improve','stop') $Root
        if (!$answer.stop_requested -and $answer.watching) {return $false}
    } elseif ($Item.Interactive) {
        if (!$Process.CloseMainWindow()) {return $false}
    } else {
        if ($Item.Id -eq 'api' -and (!$checkpoint.ok -or $checkpoint.hold_api)) { return $false }
        $Process.Kill()
    }
    return $Process.WaitForExit(8000)
}
function Start-One($Item) {
    $p=Probe $Item
    if ($p.State -eq 'Ready') {return Result $Item $p 'AlreadyReady'}
    if ($p.State -in @('Unavailable','Reserved') -and $Item.Id -in @('discord','n8n') -and !$Service) {
        return Result $Item $p 'OptionalUnavailable'
    }
    $old=Get-NexusOwnedProcess $owners[$Item.Id] $boot
    $repairable=($Action -eq 'Repair' -and $old -and $p.State -eq 'Error')
    if ($p.State -ne 'Stopped' -and !$repairable) {return Result $Item $p 'NotStarted'}
    if ($Item.ManualOnly -and $Action -ne 'Open') {return Result $Item $p 'Manual'}
    $reason=Get-Gate $Item.Id
    if ($reason) {return Result $Item $p 'Held' $reason}
    foreach ($id in $Item.Dependencies) {
        if ((Probe $byId[$id]).State -ne 'Ready') {return Result $Item $p 'DependencyBlocked' ("Dependency is not ready: "+$id)}
    }
    if ($old) {
        if ($Action -ne 'Repair') {return Result $Item $p 'NotReady' 'Existing managed process has not passed readiness'}
        if (!(Stop-Owned $Item $old)) {return Result $Item $p 'Held' 'Existing process needs manual attention'}
        $owners.Remove($Item.Id); Save-Owners
    }
    $spec=Get-NexusLaunch -Service $Item -Root $Root
    if (!$spec.Exe) {return Result $Item $p 'NotStarted' 'No verified launch configuration'}
    $reason=Get-Gate $Item.Id
    if ($reason) { return Result $Item $p 'Held' $reason }
    $child=Start-NexusChild $spec $Root
    try {
        if (!$spec.Shared -and !$spec.Detached -and !$spec.LeaveRunning -and !$child.HasExited) {
            $owners[$Item.Id]=New-NexusOwner $Item.Id $child $boot $spec.Exe
            Save-Owners
        }
        $timeout=if ($Item.TimeoutSeconds) {[int]$Item.TimeoutSeconds} elseif ($Item.Id -eq 'docker') {90} else {25}
        $timer=[Diagnostics.Stopwatch]::StartNew()
        do {
            $p=Probe $Item
            if ($p.State -eq 'Ready') {return Result $Item $p 'Started'}
            if ($p.State -in @('Conflict','AuthRequired','Reserved','Unavailable') -or
                ($child.HasExited -and !$spec.Shared -and !$spec.Detached -and !$spec.LeaveRunning)) {break}
            if ([IO.File]::Exists((Join-Path $stateRoot 'STOP'))) {break}
            Start-Sleep -Milliseconds 350
        } while ($timer.Elapsed.TotalSeconds -lt $timeout)
        return Result $Item $p 'NotReady'
    } finally {if ($child -is [Diagnostics.Process]) {$child.Dispose()}}
}

$lock=$null
$code=0
try {
    $Root=Find-NexusRoot $Root $PSScriptRoot
    $profileFile=Join-Path $Root 'config\install.local.json'
    $stateRoot=if (Test-Path -LiteralPath $profileFile) { (Read-NexusJson $profileFile).state } else {Join-Path $Root '.nexus'}
    if (![IO.Path]::IsPathRooted($stateRoot)) {throw 'Invalid installation state path'}
    $directory=Join-Path $stateRoot 'execution-manager'
    [void][IO.Directory]::CreateDirectory($directory)
    $lockTimer=[Diagnostics.Stopwatch]::StartNew()
    do {
        try {
            $lock=[IO.File]::Open((Join-Path $directory 'manager.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
        } catch [IO.IOException] {
            if ($Action -ne 'VerifyBoot' -or $lockTimer.Elapsed.TotalSeconds -gt 180) {throw 'Another manager operation is active, or manager.lock is unavailable'}
            Start-Sleep -Seconds 1
        }
    } until ($lock)
    $ownerFile=Join-Path $directory 'owned.json'
    $owners=@{}
    if ([IO.File]::Exists($ownerFile)) {
        $reg=Read-NexusJson $ownerFile
        if ($reg.version -ne 1) {throw 'Unknown process registry'}
        foreach ($row in $reg.services) {$owners[$row.Id]=$row}
    }
    $boot=(Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).LastBootUpTime.ToUniversalTime().ToString('o')
    $python=Get-NexusPython
    $catalog=@(Get-NexusOrder @(Get-NexusCatalog -Root $Root))
    $byId=@{};foreach ($s in $catalog) { $byId[$s.Id]=$s }
    if ($Action -in @('Repair','Open') -and !$Service) {throw 'Specify a service ID with -Service'}
    if ($Service -and !$byId.ContainsKey($Service)) {throw 'Unknown service ID'}
    $checkpoint=Get-Checkpoint ($Action -in @('Start','Repair','Open','ArmBootCheck','VerifyBoot','AcknowledgeBoot'))
    $rows=@()
    $message=''
    $layoutCount=$null
    switch ($Action) {
        'InstallShortcuts' { Install-NexusShortcuts -Root $Root; $message='Desktop shortcuts installed' }
        'EnableAutoStart' { Set-NexusAutoStart -Root $Root -Enable $true; $message='Current-user unattended login start enabled' }
        'DisableAutoStart' { Set-NexusAutoStart -Root $Root -Enable $false; $message='Current-user login start disabled' }
        'SaveLayout' {$layoutCount=Save-NexusLayout -Directory $directory -Windows @(Get-WindowsForLayout)}
        'RestoreLayout' {$layoutCount=Restore-NexusLayout -Directory $directory -Windows @(Get-WindowsForLayout)}
        'ArmBootCheck' {
            if (!$checkpoint.ok) { throw 'Checkpoint baseline unavailable' }
            Write-NexusJson (Join-Path $directory 'boot-test.json') @{armedBoot=$boot;armedAt=[DateTime]::UtcNow.ToString('o')}
            Set-NexusBootCheck -Root $Root -Enable $true
            $message='Next real login will record boot and service evidence'
        }
        'AcknowledgeBoot' {
            if (!$checkpoint.ok) {throw 'Checkpoint acknowledgement rejected'}
            $message='Reviewed boot checkpoint transition recorded'
        }
        default {
            $targets=@($catalog)
            if ($Service) { $targets=@($byId[$Service]) }
            if ($Action -eq 'Stop') {
                $layoutCount=Save-NexusLayout -Directory $directory -Windows @(Get-WindowsForLayout)
                [array]::Reverse($targets)
            }
            foreach ($item in $targets) {
                try {
                    if ($Action -in @('VerifyBoot','Status')) { $rows+=Result $item (Probe $item) 'Observed'; continue }
                    if ($Action -eq 'Stop') {
                        $proc=Get-NexusOwnedProcess $owners[$item.Id] $boot
                        if (!$proc) { $rows+=Result $item (Probe $item) 'LeftAsFound'; continue }
                        if (Stop-Owned $item $proc) {
                            $owners.Remove($item.Id); Save-Owners
                            $rows+=Result $item (Probe $item) 'Stopped'
                        } else {$rows+=Result $item (Probe $item) 'Held' 'Graceful stop not confirmed'}
                        continue
                    }
                    if ($Action -eq 'Start' -and !$Service -and $Mode -notin $item.Modes) {
                        $rows+=Result $item (Probe $item) 'NotSelected'; continue
                    }
                    if ($Action -eq 'Open' -and !$item.ManualOnly) {throw 'Use Repair for this service'}
                    $rows+=Start-One $item
                } catch {
                    $rows+=Result $item ([pscustomobject]@{State='Error'}) 'Failed' ('Service operation failed ('+$_.Exception.GetType().Name+')')
                }
            }
            if ($Action -eq 'Start' -and $Mode -ne 'Unattended' -and !$Service -and $checkpoint.ok -and !$checkpoint.emergency_stop) {
                $layoutCount=Restore-NexusLayout -Directory $directory -Windows @(Get-WindowsForLayout)
            }
        }
    }
    $summary=[ordered]@{Action=$Action;Mode=$Mode;Root=$Root;Boot=$boot;Services=$rows;Checkpoint=$checkpoint;
        LayoutWindows=$layoutCount;Message=$message;LogDirectory=$directory}
    if ($Action -in @('Status','VerifyBoot') -and (Get-Command Find-NexusServiceExe -ErrorAction SilentlyContinue)) {
        $pathChecks=foreach ($name in @('python','docker','ollama','gemini','grok','codex')) {
            $path=Find-NexusServiceExe $name $Root
            $fromPath=if ($path) { @(Get-Command ([IO.Path]::GetFileName($path)) -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object Source) -contains $path }
            [pscustomobject]@{Name=$name;Resolution=if (!$path){'Missing'}elseif($fromPath){'OnPath'}else{'InstallPathFallback'};Executable=$path}
        }
        $summary.PathDiagnostics=$pathChecks
        $adapters=@(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | ForEach-Object Name)
        $gpu=[ordered]@{Adapters=$adapters;LoadedModels=$null;VramBytes=$null}
        if (@($rows | Where-Object {$_.Id -eq 'ollama' -and $_.State -eq 'Ready'}).Count) {
            try {
                $reply=Read-NexusLoopback 11435 '/api/ps'
                if ($reply.Code -eq 200) {
                    $loaded=($reply.Body | ConvertFrom-Json).models
                    if ($loaded -is [array]) {
                        $gpu.LoadedModels=$loaded.Count
                        $gpu.VramBytes=[long](($loaded | Measure-Object size_vram -Sum).Sum)
                    }
                }
            } catch {}
        }
        $summary.GPU=$gpu
    }
    if ($Action -in @('Start','Open','Repair','Stop') -and
        @($rows | Where-Object Outcome -in @('NotReady','Failed','DependencyBlocked','Held','NotStarted')).Count) {$code=2}
    if (!$checkpoint.ok -and $Action -in @('Status','Start','Repair','Open','VerifyBoot')) {$code=2}
    if ($Action -eq 'VerifyBoot') {
        $armFile=Join-Path $directory 'boot-test.json'
        $armed=if ([IO.File]::Exists($armFile)) {Read-NexusJson $armFile}
        if (!$armed.armedBoot) {$summary.Message='No boot check is armed'}
        elseif ($armed.armedBoot -eq $boot) {$summary.Message='Awaiting a different Windows boot'}
        elseif ($checkpoint.ok) {
            $summary.Message='Different OS boot observed; see checkpoint comparison and individual service states'
            Write-NexusJson (Join-Path $directory 'last-reboot-verification.json') $summary
            Set-NexusBootCheck -Root $Root -Enable $false
            [IO.File]::Delete($armFile)
        }
    }
    if ($Action -eq 'Start') {Write-NexusJson (Join-Path $directory 'last-start.json') $summary}
    if ($Action -ne 'Status') {Log-Result 'manager' $Action $(if ($code) {'Partial'} else {'Recorded'})}
    if ($Json) { ConvertTo-Json $summary -Depth 16 }
    else {
        if ($summary.Message) {Write-Output $summary.Message}
        if ($rows.Count) {$rows | Format-Table Id,State,Outcome,Pid,Port,Detail -Wrap -AutoSize}
        if ($summary.PathDiagnostics) {$summary.PathDiagnostics | Format-Table Name,Resolution,Executable -AutoSize}
        Write-Output ("Checkpoint inventory: "+$checkpoint.ok+"; emergency STOP: "+$checkpoint.emergency_stop+
            "; saved tasks: "+$checkpoint.total_tasks+"; startup evidence: "+$checkpoint.boot.state)
        Write-Output ("Manager records: "+$directory)
    }
} catch {
    $code=1
    if ($Json) {ConvertTo-Json @{Action=$Action;State='Failed';Reason=$_.Exception.Message} -Compress}
    else {[Console]::Error.WriteLine($_.Exception.Message)}
} finally {if ($lock) {$lock.Dispose()}}
exit $code
