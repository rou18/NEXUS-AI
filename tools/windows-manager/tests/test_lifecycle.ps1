$ErrorActionPreference = 'Stop'
$core = Join-Path $PSScriptRoot '../manager/Lifecycle.ps1'
. $core
$root = Join-Path ([IO.Path]::GetTempPath()) ('nexus-lifecycle-'+[guid]::NewGuid())
[void](New-Item -ItemType Directory $root)
function Expect($ok,$why) { if (-not $ok) { throw $why } }
try {
    $file = Join-Path $root 'registry.json'
    Write-NexusJson $file @{ services=@(); revision=1 }
    Write-NexusJson $file @{ services=@(); revision=2 }
    Expect ((Read-NexusJson $file).revision -eq 2) 'atomic replacement'
    $list = @([pscustomobject]@{Id='child';Dependencies=@('base')},[pscustomobject]@{Id='base';Dependencies=@()})
    Expect (((Get-NexusOrder $list | ForEach-Object Id) -join ',') -eq 'base,child') 'dependency ordering'
    $list[1].Dependencies=@('child')
    $failed=$false
    try { Get-NexusOrder $list | Out-Null } catch { $failed=$true }
    Expect $failed 'cycle detection'
    $env:GH_TOKEN='synthetic-token-for-child-test'
    $spec=[pscustomobject]@{Exe=(Get-Command powershell.exe).Source; Args=@('-NoProfile','-Command','if ($env:GH_TOKEN) { exit 3 }; Start-Sleep 8');Visible=$false}
    $process=Start-NexusChild $spec $root
    try {
        Start-Sleep -Milliseconds 400
        $record=New-NexusOwner 'test' $process 'boot-A'
        Expect ($null -ne (Get-NexusOwnedProcess $record 'boot-A')) 'verified owned process'
        Expect ($null -eq (Get-NexusOwnedProcess $record 'boot-B')) 'stale boot must not authorize stop'
        $record.StartTicks='0'
        Expect ($null -eq (Get-NexusOwnedProcess $record 'boot-A')) 'recycled pid must not authorize stop'
    } finally {if (!$process.HasExited) {$process.Kill()}; $process.Dispose()}
    'Lifecycle checks passed'
} finally {
    Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue
    Get-ChildItem -LiteralPath $root -File | Remove-Item
    [IO.Directory]::Delete($root)
}
