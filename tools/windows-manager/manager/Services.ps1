# Windows PowerShell 5.1+. Discovery uses only local files, processes and loopback.
$script:NexusCatalogFile = Join-Path $PSScriptRoot '..\config\manager-services.json'

function Get-NexusCatalog {
    param([string]$Root)
    Get-Content -Raw -Encoding UTF8 -LiteralPath $script:NexusCatalogFile | ConvertFrom-Json | ForEach-Object {
        foreach ($entry in $_) {
            $entry.Modes = [string[]]$entry.Modes
            $entry.Dependencies = [string[]]$entry.Dependencies
            if (-not $entry.PSObject.Properties['ManualOnly']) { $entry | Add-Member ManualOnly $false }
            $entry
        }
    }
}

function New-NexusServiceResult($State, $Detail, $Port = 0, $ProcessId = 0) {
    [pscustomobject]@{State=$State;Detail=$Detail;Pid=[int]$ProcessId;Port=[int]$Port}
}

function Get-NexusSetting($Object, $Key) {
    if ($null -ne $Object) {
        $property = $Object.PSObject.Properties[$Key]
        if ($property) { return $property.Value }
    }
}

function Get-NexusServiceFile($Path, [int]$Limit = 16384) {
    $file = Get-Item -LiteralPath $Path -ErrorAction Stop
    if ($file.PSIsContainer -or $file.Length -gt $Limit -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Invalid local configuration file'
    }
    Get-Content -Raw -Encoding UTF8 -LiteralPath $file.FullName -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
}

function Get-NexusStateDirectory($Root) {
    $profilePath = Join-Path $Root 'config\install.local.json'
    if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf)) { return (Join-Path $Root '.nexus') }
    $location = (Get-NexusServiceFile $profilePath 4096).state
    if ($location -notmatch '^[A-Za-z]:[\\/]') { throw 'Expected local absolute state path' }
    [IO.Path]::GetFullPath($location)
}

function Find-NexusServiceExe($Id, $Root) {
    $localPrograms = Join-Path $env:USERPROFILE 'AppData\Local'
    $paths = @()
    switch ($Id) {
        python {
            $paths += Join-Path $Root '.venv\Scripts\python.exe'
            $paths += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object Source)
            $paths += @(Get-ChildItem -Path "$localPrograms\Programs\Python\Python3*\python.exe" -File -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object FullName)
        }
        docker { $paths += Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe' }
        desktop { $paths += Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe' }
        ollama { $paths += Join-Path $localPrograms 'Programs\Ollama\ollama.exe' }
        gemini { $paths += Join-Path $localPrograms 'agy\bin\agy.exe'; $paths += @(Get-Command agy.exe -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object Source) }
        grok { $paths += Join-Path $env:USERPROFILE '.grok\bin\grok.exe' }
        codex {
            $paths += @(Get-Command codex.exe -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object Source)
            $paths += Join-Path $env:USERPROFILE '.local\bin\codex.exe'
            if (-not @($paths | Where-Object {Test-Path -LiteralPath $_ -PathType Leaf}).Count) {
                try {
                    $package = Get-AppxPackage -Name OpenAI.Codex -ErrorAction Stop | Select-Object -First 1
                    if ($package) { $paths += Join-Path $package.InstallLocation 'app\resources\codex.exe' }
                } catch {}
            }
        }
    }
    foreach ($candidate in $paths) {
        if (-not $candidate -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        if ($Id -eq 'python') {
            if ($candidate -match '\\Microsoft\\WindowsApps\\python.exe$') { continue }
            $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($candidate)
            if ($version.FileMajorPart -ne 3 -or $version.FileMinorPart -lt 12) { continue }
        }
        return [IO.Path]::GetFullPath($candidate)
    }
}

function Get-NexusListener([int]$Port) {
    # Windows netstat reports bound listeners even when the CIM network provider is unavailable.
    $program = Join-Path $env:SystemRoot 'System32\netstat.exe'
    $rows = @(& $program -ano -p TCP 2>$null)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to enumerate local listeners' }
    foreach ($row in $rows) {
        if ($row -match ('^\s*TCP\s+(\S+):' + $Port + '\s+(?:0\.0\.0\.0:0|\[::\]:0)\s+\S+\s+(\d+)\s*$')) {
            [pscustomobject]@{Address=$Matches[1];ProcessId=[int]$Matches[2]}
        }
    }
}

function Get-NexusProcessSet($Filter) {
    Get-CimInstance Win32_Process -Filter $Filter -Property ProcessId,ExecutablePath,Name,CommandLine -ErrorAction Stop
}

function Get-NexusLease($Path) {
    if (-not [IO.File]::Exists($Path)) { return $false }
    $handle = [IO.File]::Open($Path, 'Open','Read', ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    try {
        try { $null = $handle.ReadByte(); return $false }
        catch [IO.IOException] {
            if (($_.Exception.GetBaseException().HResult -band 65535) -eq 33) { return $true }
            throw
        }
    } finally { $handle.Dispose() }
}

function Read-NexusLoopback([int]$Port, [string]$Path, [string]$ViewToken) {
    $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port$Path")
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Timeout = 1600
    $request.ReadWriteTimeout = 1600
    if ($ViewToken) { $request.Headers['Authorization'] = 'Bearer ' + $ViewToken }
    try { $reply = $request.GetResponse() }
    catch [Net.WebException] {
        $reply = $_.Exception.Response
        if (-not $reply) { return @{Code=0;Server='';Body=''} }
    }
    try {
        $reader = New-Object IO.StreamReader($reply.GetResponseStream())
        try {
            $chars = New-Object char[] 131073
            $count = $reader.ReadBlock($chars,0,$chars.Length)
            $body = if ($count -lt $chars.Length) { [string]::new($chars,0,$count) } else { '' }
            return @{Code=[int]$reply.StatusCode;Server=[string]$reply.Headers['Server'];Body=$body}
        } finally { $reader.Dispose() }
    } finally { $reply.Dispose() }
}

function Get-NexusApiResult($Reply, $Port, $ProcessId) {
    if ($Reply.Server.Trim() -ne 'NEXUS') { return New-NexusServiceResult Conflict 'Listener does not identify as the NEXUS control API.' $Port $ProcessId }
    if ($Reply.Code -eq 401) { return New-NexusServiceResult AuthRequired 'HTTP 401: missing, invalid or stale local view credential.' $Port $ProcessId }
    if ($Reply.Code -eq 403) { return New-NexusServiceResult AuthRequired 'HTTP 403: loopback access denied by API.' $Port $ProcessId }
    if ($Reply.Code -eq 200) {
        try {
            $payload = $Reply.Body | ConvertFrom-Json -ErrorAction Stop
            if ($payload.schema -eq 1 -and $payload.stopped -is [bool] -and $null -ne $payload.tasks -and $payload.jobs -is [array]) {
                $detail = if ($payload.stopped) { 'Authenticated local status; NEXUS STOP is set.' } else { 'Authenticated local status.' }
                return New-NexusServiceResult Ready $detail $Port $ProcessId
            }
        } catch {}
    }
    New-NexusServiceResult Error "NEXUS status check failed (HTTP $($Reply.Code) or invalid schema)." $Port $ProcessId
}

function Get-NexusLocalServer($Id, $Root) {
    $port = if ($Id -eq 'api') { 8765 } else { 11435 }
    $listeners = @(Get-NexusListener $port)
    if (-not $listeners.Count) { return New-NexusServiceResult Stopped 'Local port is free.' $port }
    $owner = $listeners[0].ProcessId
    if ($listeners.Count -ne 1 -or $listeners[0].Address -ne '127.0.0.1') { return New-NexusServiceResult Conflict 'Expected a dedicated IPv4 loopback listener.' $port $owner }
    $process = Get-NexusProcessSet "ProcessId=$owner"
    $state = Get-NexusStateDirectory $Root
    if ($Id -eq 'ollama') {
        $marker = $null
        try { $marker = Get-NexusServiceFile (Join-Path $state 'local-server.json') 4096 } catch {}
        if (-not $process -or $process.ExecutablePath -ne (Find-NexusServiceExe ollama $Root) -or
            -not $marker -or $marker.pid -ne $owner -or $marker.host -ne '127.0.0.1:11435' -or $marker.cloud_disabled -ne $true) {
            return New-NexusServiceResult Conflict 'Port owner and dedicated cloud-disabled Ollama marker do not match.' $port $owner
        }
        $reply = Read-NexusLoopback $port '/api/version'
        try {
            if ($reply.Code -eq 200 -and ($reply.Body | ConvertFrom-Json -ErrorAction Stop).version -match '^[0-9]+\.[0-9]+') {
                return New-NexusServiceResult Ready 'Dedicated Ollama version and process verified.' $port $owner
            }
        } catch {}
        return New-NexusServiceResult Error 'Dedicated Ollama is listening but its version check failed.' $port $owner
    }
    if (-not $process -or $process.Name -notmatch '^python(?:w)?\.exe$' -or $process.CommandLine -notmatch '(?:^|\s)-m\s+"?nexus\.api"?(?:\s|$)' -or
        -not (Get-NexusLease (Join-Path $state 'api-service.lock'))) { return New-NexusServiceResult Conflict 'Port owner or installation API lease does not match NEXUS.' $port $owner }
    $reply = Read-NexusLoopback $port '/v1/status'
    if ($reply.Code -ne 401 -or $reply.Server.Trim() -ne 'NEXUS') {
        if ($reply.Code -eq 200) { return New-NexusServiceResult Conflict 'Expected a protected API endpoint.' $port $owner }
        return Get-NexusApiResult $reply $port $owner
    }
    $view = $null
    try { $view = (Get-NexusServiceFile (Join-Path $state 'api-tokens.json') 2048).view } catch {}
    if ($view -cnotmatch '^[A-Za-z0-9_-]{43}$') { return Get-NexusApiResult $reply $port $owner }
    $recheck = @(Get-NexusListener $port)
    if ($recheck.Count -ne 1 -or $recheck[0].ProcessId -ne $owner -or $recheck[0].Address -ne '127.0.0.1') { return New-NexusServiceResult Conflict 'API listener changed during identity check.' $port }
    $reply = Read-NexusLoopback $port '/v1/status' $view
    Get-NexusApiResult $reply $port $owner
}

function Get-NexusDockerResult($Root) {
    $exe = Find-NexusServiceExe docker $Root
    if (-not $exe) { return New-NexusServiceResult Unavailable 'Local Docker Desktop CLI is missing.' }
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $exe
    $start.Arguments = '--host npipe:////./pipe/dockerDesktopLinuxEngine version --format "{{.Server.Version}}"'
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $child = [Diagnostics.Process]::Start($start)
    try {
        $out = $child.StandardOutput.ReadToEndAsync()
        $err = $child.StandardError.ReadToEndAsync()
        if (-not $child.WaitForExit(4000)) {
            try { $child.Kill() } catch {}
            return New-NexusServiceResult Unknown 'Local Docker engine did not answer within four seconds.'
        }
        if ($child.ExitCode -eq 0 -and $out.Result.Trim() -match '^\d+\.\d+') { return New-NexusServiceResult Ready 'Local Linux engine answered docker version.' }
        if ($err.Result -match '(?i)access is denied|permission denied|access denied|액세스가 거부') { return New-NexusServiceResult AuthRequired 'Docker named pipe access denied.' }
        if (Get-Process -Name 'Docker Desktop','com.docker.backend' -ErrorAction SilentlyContinue) { return New-NexusServiceResult Unknown 'Docker Desktop is running but the local Linux engine is unavailable.' }
        if (Find-NexusServiceExe desktop $Root) { return New-NexusServiceResult Stopped 'Docker Desktop is installed; engine offline.' }
        New-NexusServiceResult Unavailable 'Docker Desktop launcher is missing.'
    } finally { $child.Dispose() }
}

function Get-NexusExpiryHint($File) {
    if (![IO.File]::Exists($File)) {return 'Cloud authentication and quota unverified.'}
    try {
        # Read only the local session clock; never log the cache or return a token.
        $cache=Get-NexusServiceFile $File 262144
        $expiry=$null
        foreach ($section in @($cache,$cache.tokens,$cache.credentials)) {
            if (!$section) {continue}
            foreach ($field in @('expires_at','expiresAt','expiry_date')) {
                $raw=Get-NexusSetting $section $field
                if ($raw -match '^\d{10}(\d{3})?$') {
                    $epoch=[long]$raw
                    if ($epoch -gt 9999999999) {$epoch=[long][Math]::Floor($epoch / 1000)}
                    $expiry=[DateTimeOffset]::FromUnixTimeSeconds($epoch)
                    break
                }
                if ($raw -is [string] -and $raw -match '^\d{4}-\d\d-\d\dT') {
                    $expiry=[DateTimeOffset]::Parse($raw,[Globalization.CultureInfo]::InvariantCulture)
                    break
                }
            }
            if ($expiry) {break}
            $jwt=Get-NexusSetting $section 'access_token'
            if ($jwt -is [string] -and $jwt -match '^[\w-]+\.([\w-]{1,32768})\.[\w-]+$') {
                $part=$Matches[1].Replace('-','+').Replace('_','/')
                $part=$part.PadRight($part.Length+((4-$part.Length%4)%4),'=')
                $claims=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($part)) | ConvertFrom-Json
                if ($claims.exp -match '^\d{10}$') {$expiry=[DateTimeOffset]::FromUnixTimeSeconds([long]$claims.exp); break}
            }
        }
        if ($expiry -and $expiry -le [DateTimeOffset]::UtcNow) {return 'Cached access credential expired; refresh/sign-in and quota unverified.'}
        if ($expiry) {return 'Cached expiry is in the future; online authorization and quota unverified.'}
        return 'Cache exists; expiration, authorization and quota unverified.'
    } catch [UnauthorizedAccessException] { return 'Permission denied reading local credential metadata.' }
    catch {return 'Local credential expiry could not be verified.'}
}

function Get-NexusCliProbe($Id, $Root) {
    $exe = Find-NexusServiceExe $Id $Root
    if ($Id -eq 'grok') {
        $availability = if ($exe) { 'Executable installed.' } else { 'Executable not found.' }
        return New-NexusServiceResult Reserved ("Reserve only. $availability "+(Get-NexusExpiryHint (Join-Path $env:USERPROFILE '.grok\auth.json')))
    }
    if (-not $exe) { return New-NexusServiceResult Unavailable 'CLI executable not found.' }
    $hint = 'Cloud sign-in and quota are unverified.'
    if ($Id -eq 'codex') {
        $credentialDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
        $hint=Get-NexusExpiryHint (Join-Path $credentialDir 'auth.json')
    }
    $name = [IO.Path]::GetFileName($exe)
    $open = @(Get-NexusProcessSet "Name='$name'" | Where-Object { $_.ExecutablePath -eq $exe -and $_.CommandLine -match '^\s*(?:"[^"]+"|\S+)\s*$' })
    if ($open.Count) { return New-NexusServiceResult Ready "Interactive CLI process present. $hint" 0 $open[0].ProcessId }
    New-NexusServiceResult Stopped "Available for manual use. $hint"
}

function Get-NexusAdapter($Id, $Root) {
    $path = Join-Path $Root 'config\manager-integrations.local.json'
    if (-not [IO.File]::Exists($path)) { return }
    $spec = Get-NexusSetting (Get-NexusServiceFile $path) $Id
    if (-not $spec) { return }
    $serviceName = Get-NexusSetting $spec 'ServiceName'
    $executable = Get-NexusSetting $spec 'Executable'
    $directory = Get-NexusSetting $spec 'WorkingDirectory'
    $arguments = @()
    $argsProp = $spec.PSObject.Properties['Arguments']
    if ($argsProp) {
        if ($argsProp.Value -isnot [array]) { throw 'Arguments must be an array' }
        $arguments = @($argsProp.Value)
        foreach ($argument in $arguments) {
            if ($argument -isnot [string] -or $argument -match '[\x00-\x1f"]') { throw 'Invalid integration argument' }
        }
    }
    if ($serviceName) {
        if ($executable -or $directory -or $arguments.Count -or $serviceName -notmatch '^[A-Za-z0-9_.-]{1,128}$') { throw 'Invalid native service integration' }
    } else {
        if ($executable -notmatch '^[A-Za-z]:[\\/].+\.exe$' -or -not [IO.File]::Exists($executable) -or
            $directory -notmatch '^[A-Za-z]:[\\/]' -or -not [IO.Directory]::Exists($directory)) { throw 'Integration requires existing local executable and working directory' }
        # A generic interpreter alone cannot identify this bot or automation process.
        if ([IO.Path]::GetFileNameWithoutExtension($executable) -in @('python','pythonw','node','dotnet')) {
            if (-not @($arguments | Where-Object { $_ -match '^[A-Za-z]:[\\/]' -and [IO.File]::Exists($_) }).Count) { throw 'An absolute existing script or assembly must identify this integration' }
        }
        if ([IO.Path]::GetFileName($executable) -in @('powershell.exe','pwsh.exe','cmd.exe','wscript.exe','cscript.exe','rundll32.exe','mshta.exe')) { throw 'Use the service executable or an explicit application script' }
    }
    $port = Get-NexusSetting $spec 'Port'
    if ($Id -eq 'n8n' -and $null -eq $port) { $port = 5678 }
    if ($null -ne $port -and ([int]$port -lt 1 -or [int]$port -gt 65535)) { throw 'Invalid integration port' }
    $opt = Get-NexusSetting $spec 'AllowStart'
    [pscustomobject]@{ServiceName=$serviceName;Executable=$executable;WorkingDirectory=$directory;Arguments=[string[]]$arguments;Port=[int]$port;AllowStart=($opt -is [bool] -and $opt)}
}

function Get-NexusIntegrationResult($Id, $Root) {
    $spec = Get-NexusAdapter $Id $Root
    $owner = 0
    if ($spec -and $spec.ServiceName) {
        $service = Get-CimInstance Win32_Service -Filter "Name='$($spec.ServiceName)'" -Property State,ProcessId -ErrorAction Stop
        if (-not $service) { return New-NexusServiceResult Unavailable 'Configured Windows service was not found.' }
        if ($service.State -eq 'Running') { $owner = $service.ProcessId }
        elseif ($service.State -ne 'Stopped') { return New-NexusServiceResult Unknown 'Configured Windows service is transitioning.' }
    } elseif ($spec) {
        $name = [IO.Path]::GetFileName($spec.Executable).Replace("'","''")
        $expected = foreach ($arg in $spec.Arguments) { '(?:"' + [regex]::Escape($arg) + '"|' + [regex]::Escape($arg) + ')' }
        $matcher = '^\s*(?:"[^"]+"|\S+)' + $(if ($expected) { '\s+' + ($expected -join '\s+') } else { '' }) + '\s*$'
        $found = @(Get-NexusProcessSet "Name='$name'" | Where-Object {$_.ExecutablePath -eq $spec.Executable -and $_.CommandLine -match $matcher})
        if ($found.Count -gt 1) { return New-NexusServiceResult Conflict 'Multiple configured integration processes are running.' }
        if ($found.Count) { $owner = $found[0].ProcessId }
    }
    if ($Id -eq 'n8n') {
        $port = if ($spec) { $spec.Port } else { 5678 }
        $listeners = @(Get-NexusListener $port)
        if ($listeners.Count) {
            $bound = @($listeners | Where-Object {$_.Address -in @('127.0.0.1','0.0.0.0','[::]')})
            if (-not $bound.Count -or ($spec -and -not ($bound.ProcessId -contains $owner))) { return New-NexusServiceResult Conflict 'Port owner differs from configured n8n.' $port }
            $reply = Read-NexusLoopback $port '/healthz/readiness'
            # A generic {"status":"ok"} response alone is not n8n identity.
            $listenerPid = $bound[0].ProcessId
            if (-not $spec) {
                $process = Get-NexusProcessSet "ProcessId=$listenerPid"
                if (-not $process -or $process.Name -notmatch '^(node|n8n)\.exe$' -or $process.CommandLine -notmatch '(?:[\\/]n8n[\\/]bin[\\/]n8n|[\\/]n8n\.exe)(?:"|\s|$)') {
                    return New-NexusServiceResult Unknown 'Port is in use; configure its n8n identity to verify readiness.' $port $listenerPid
                }
            }
            if ($reply.Code -in @(401,403)) { return New-NexusServiceResult AuthRequired "n8n readiness denied (HTTP $($reply.Code))." $port $listenerPid }
            try {
                if ($reply.Code -eq 200 -and ($reply.Body | ConvertFrom-Json -ErrorAction Stop).status -eq 'ok') {
                    return New-NexusServiceResult Ready 'n8n process and local readiness endpoint verified.' $port $listenerPid
                }
            } catch {}
            return New-NexusServiceResult Error 'n8n listener exists but readiness failed.' $port $listenerPid
        }
        if ($owner) { return New-NexusServiceResult Unknown 'n8n process is running; readiness port is offline.' $port $owner }
    } elseif ($owner) { return New-NexusServiceResult Ready 'Configured bot process running; Discord login and delivery unverified.' 0 $owner }
    if (-not $spec) { return New-NexusServiceResult Unavailable 'No confirmed local integration. Configure config/manager-integrations.local.json.' }
    if (-not $spec.AllowStart) { return New-NexusServiceResult Unavailable 'Configured integration offline; operator enabled monitoring only.' }
    New-NexusServiceResult Stopped 'Configured integration offline; operator opted in to startup.'
}

function Get-NexusModuleSpec($Id) {
    switch ($Id) {
        'ollama' { 'launcher.py' }
        'api' { 'api.py' }
        'improve' { 'improvement_service.py' }
        'chat' { 'launcher.py' }
        'office' { 'team_office.py' }
    }
}

function Get-NexusProbe {
    param($Service, [string]$Root)
    $id = $Service.Id
    try {
        if ($id -eq 'docker') { return Get-NexusDockerResult $Root }
        if ($id -in @('gemini','codex','grok')) { return Get-NexusCliProbe $id $Root }
        if ($id -in @('discord','n8n')) { return Get-NexusIntegrationResult $id $Root }
        $module = Get-NexusModuleSpec $id
        if (-not $module -or -not [IO.File]::Exists((Join-Path (Join-Path $Root 'nexus') $module))) { return New-NexusServiceResult Unavailable 'Required installed NEXUS module is missing.' }
        if ($id -in @('api','chat','improve')) {
            $cfg = Get-NexusServiceFile (Join-Path $Root 'config\desktop.example.json')
            if ($cfg.mode -ne 'local') { return New-NexusServiceResult Unavailable 'NEXUS local-only configuration is required.' }
        }
        if ($id -in @('api','ollama')) {
            $result = Get-NexusLocalServer $id $Root
            if ($result.State -ne 'Stopped') { return $result }
            if ($id -eq 'ollama' -and -not (Find-NexusServiceExe ollama $Root)) { return New-NexusServiceResult Unavailable 'Ollama executable is missing.' }
        } else {
            $state = Get-NexusStateDirectory $Root
            $pattern = switch ($id) {
                'chat' { '(?:^|\s)-m\s+"?nexus\.launcher"?\s+"?run"?(?:\s|$)' }
                'office' { '(?:^|\s)-m\s+"?nexus\.team_office"?(?:\s|$)' }
                'improve' { '(?:^|\s)-m\s+"?nexus"?\s+.*?\bimprove"?\s+"?watch"?(?:\s|$)' }
            }
            $processes = @(Get-NexusProcessSet "Name='python.exe' OR Name='pythonw.exe'" | Where-Object {
                $_.CommandLine -match $pattern -and $_.CommandLine -notmatch '(?:^|\s)--smoke(?:-ui)?(?:\s|$)'
            })
            if ($processes.Count -gt 1) { return New-NexusServiceResult Conflict 'Multiple matching NEXUS processes found; review their installations.' }
            if ($id -eq 'improve') {
                $held = Get-NexusLease (Join-Path $state 'improvement-service.lock')
                if ($processes.Count -and $held) { return New-NexusServiceResult Ready 'Independent watcher process and installation lease verified.' 0 $processes[0].ProcessId }
                if ($processes.Count -or $held) { return New-NexusServiceResult Unknown 'Watcher process and installation lease do not yet match.' }
                if ([IO.File]::Exists((Join-Path $state 'STOP'))) { return New-NexusServiceResult Unavailable 'NEXUS STOP is set; watcher startup suspended.' }
            } elseif ($processes.Count) {
                return New-NexusServiceResult Ready 'Matching local UI process found; legacy launches do not expose their installation path.' 0 $processes[0].ProcessId
            }
        }
        if (-not (Find-NexusServiceExe python $Root)) { return New-NexusServiceResult Unavailable 'Python 3.12 or later is required.' }
        if ($id -in @('api','ollama')) { return $result }
        New-NexusServiceResult Stopped 'Installed and available to start.'
    } catch {
        # Exceptions from subprocesses, credential parsing or HTTP can carry sensitive data.
        New-NexusServiceResult Unknown 'Local discovery could not verify identity, permissions or configuration.'
    }
}

function Get-NexusLaunch {
    param($Service, [string]$Root)
    $id = $Service.Id
    $argsList = @()
    $exe = $null
    $visible = $false
    $shared = $false
    $detached = $false
    $directory = $Root
    $envAdd = @{}
    $console = Join-Path $env:SystemRoot 'System32\conhost.exe'
    switch ($id) {
        docker { $exe = Find-NexusServiceExe desktop $Root; $shared = $true }
        grok { throw 'Grok Build is reserved.' }
        { $_ -in @('gemini','codex') } {
            $tool = Find-NexusServiceExe $id $Root
            if (-not $tool) { throw 'CLI executable is missing.' }
            $exe = $console
            $argsList = @($tool)
            $visible = $true
        }
        { $_ -in @('discord','n8n') } {
            $spec = Get-NexusAdapter $id $Root
            if (-not $spec -or -not $spec.AllowStart) { throw 'Optional integration requires explicit startup configuration.' }
            if ($spec.ServiceName) {
                $exe = Join-Path $env:SystemRoot 'System32\sc.exe'
                $argsList = @('start',$spec.ServiceName)
                $shared = $true
            } else {
                $exe = $spec.Executable
                $argsList = $spec.Arguments
                $directory = $spec.WorkingDirectory
            }
        }
        { $_ -in @('ollama','api','chat','improve','office') } {
            $python = Find-NexusServiceExe python $Root
            if (-not $python) { throw 'Python executable is missing.' }
            $exe = $python
            $argsList = @('-B','-X','utf8','-m')
            $config = Join-Path $Root 'config\desktop.example.json'
            if ($id -in @('api','chat','improve') -and (Get-NexusServiceFile $config).mode -ne 'local') { throw 'NEXUS local-only configuration is required.' }
            switch ($id) {
                ollama {
                    $argsList += @('nexus.launcher','start')
                    $detached = $true
                }
                api { $argsList += @('nexus.api','--config',$config,'--port','8765') }
                chat {
                    $envAdd['NEXUS_EXTERNAL_IMPROVEMENT'] = '1'
                    $exe = $console
                    $argsList = @($python) + $argsList + @('nexus.launcher','run')
                    $visible = $true
                }
                improve { $argsList += @('nexus','--config',$config,'improve','watch') }
                office { $argsList += @('nexus.team_office','--state-dir',(Get-NexusStateDirectory $Root)) }
            }
        }
        default { throw 'Unknown NEXUS service.' }
    }
    if (-not $exe -or -not [IO.File]::Exists($exe)) { throw 'Required local executable is missing.' }
    [pscustomobject]@{Exe=$exe;Args=[string[]]$argsList;Visible=$visible;WorkingDirectory=$directory;Environment=$envAdd;Detached=$detached;Shared=$shared;LeaveRunning=$shared}
}
