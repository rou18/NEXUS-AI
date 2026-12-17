$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\manager\Services.ps1')
function Assert-ServiceTest($Pass, $Message) { if (-not $Pass) { throw $Message } }
$base = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$catalog = @(Get-NexusCatalog -Root $base)
Assert-ServiceTest ($catalog.Count -eq 11) 'Expected eleven distinct services'
Assert-ServiceTest ((@($catalog | Where-Object { $_.Modes -contains 'Basic' } | ForEach-Object Id | Sort-Object) -join ',') -eq 'api,chat,docker,office,ollama') 'Basic service selection changed'
$cache = [IO.Path]::GetTempFileName()
try {
    [IO.File]::WriteAllText($cache,'{"tokens":{"expires_at":1600000000,"access_token":"test-secret"}}')
    $hint = Get-NexusExpiryHint $cache
    Assert-ServiceTest ($hint -match 'expired' -and $hint -notmatch 'test-secret') 'Expired cached credentials must be identified without disclosure'
    [IO.File]::WriteAllText($cache,'{"expiry_date":4102444800000}')
    Assert-ServiceTest ((Get-NexusExpiryHint $cache) -match 'future') 'Future cached expiry should remain separate from verified authorization'
} finally { [IO.File]::Delete($cache) }
Assert-ServiceTest (@($catalog | Where-Object { $_.Interactive -and $_.Modes -contains 'Unattended' }).Count -eq 0) 'Unattended must never open interactive windows'
Assert-ServiceTest ((Get-NexusProbe ($catalog | Where-Object Id -eq grok) $base).State -eq 'Reserved') 'Grok must remain reserved'
Assert-ServiceTest ((Get-NexusApiResult @{Code=401;Server='NEXUS'} 8765 10).State -eq 'AuthRequired') '401 must be reported'
Assert-ServiceTest ((Get-NexusApiResult @{Code=403;Server='NEXUS'} 8765 10).Detail -match '403') '403 cause must survive'
Assert-ServiceTest ((Get-NexusApiResult @{Code=200;Server='Other';Body='{}'} 8765 10).State -eq 'Conflict') 'Unrelated HTTP 200 must not count as API'
Assert-ServiceTest ((Get-NexusApiResult @{Code=200;Server='NEXUS';Body='{"schema":1,"stopped":false,"tasks":{},"jobs":[]}' } 8765 10).State -eq 'Ready') 'Authenticated status schema required'
Write-Output 'PASS service catalog, mode isolation, protected API status and reserved provider'
