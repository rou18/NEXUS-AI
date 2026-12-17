function Read-NexusJson([string]$Path) {
    Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
}

function Write-NexusJson([string]$Path, $Value) {
    $temp = $Path + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [IO.File]::WriteAllText($temp, (ConvertTo-Json -InputObject $Value -Depth 16), [Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temp,$Path,$Path+'.previous') }
        else { [IO.File]::Move($temp,$Path) }
    } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
}

function Get-NexusOrder($Catalog) {
    $done = @{}
    $rows = @($Catalog)
    if (@($rows.Id | Sort-Object -Unique).Count -ne $rows.Count) { throw 'Duplicate service ID in settings' }
    while ($done.Count -lt $rows.Count) {
        $before = $done.Count
        foreach ($item in $rows) {
            if ($done.ContainsKey($item.Id)) { continue }
            if (@($item.Dependencies | Where-Object { $_ -and !$done.ContainsKey($_) }).Count) { continue }
            $done[$item.Id] = $true
            $item
        }
        if ($before -eq $done.Count) { throw 'Missing dependency or cycle in service settings' }
    }
}

function ConvertTo-NexusArg([AllowEmptyString()][string]$Value) {
    if ($Value -ne '' -and $Value -notmatch '[\s"]') { return $Value }
    $escaped = [regex]::Replace($Value,'(\\*)"','$1$1\"')
    '"' + [regex]::Replace($escaped,'(\\+)$','$1$1') + '"'
}

function New-NexusProcessInfo($Spec,[string]$Root) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $exe = [string]$Spec.Exe
    if (![IO.Path]::IsPathRooted($exe) -or ![IO.File]::Exists($exe) -or [IO.Path]::GetExtension($exe) -ne '.exe') {
        throw 'A verified executable path is required'
    }
    $info.FileName = $exe
    $info.WorkingDirectory = if ($Spec.WorkingDirectory) { $Spec.WorkingDirectory } else { $Root }
    $info.Arguments = (@($Spec.Args | ForEach-Object { ConvertTo-NexusArg $_ }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = !$Spec.Visible
    if (!$Spec.Visible) { $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden }
    # Build the child environment from known OS/runtime settings. No inherited API, GH or provider credentials.
    $info.EnvironmentVariables.Clear()
    foreach ($name in @('SystemRoot','SystemDrive','ComSpec','WINDIR','PATH','PATHEXT','TEMP','TMP','USERPROFILE',
        'USERNAME','USERDOMAIN','APPDATA','LOCALAPPDATA','ProgramData','ProgramFiles','ProgramFiles(x86)','ProgramW6432',
        'CommonProgramFiles','CommonProgramFiles(x86)','PUBLIC','HOMEDRIVE','HOMEPATH','PROCESSOR_ARCHITECTURE',
        'NUMBER_OF_PROCESSORS','PSModulePath','SESSIONNAME','COMPUTERNAME','VULKAN_SDK','HIP_PATH','ROCM_PATH')) {
        $v = [Environment]::GetEnvironmentVariable($name)
        if ($null -ne $v) { $info.EnvironmentVariables[$name] = $v }
    }
    $info.EnvironmentVariables['PYTHONUTF8']='1'
    $info.EnvironmentVariables['PYTHONDONTWRITEBYTECODE']='1'
    foreach ($entry in $Spec.Environment.Keys) {
        if ($entry -notin @('OLLAMA_HOST','OLLAMA_NO_CLOUD','OLLAMA_CONTEXT_LENGTH','OLLAMA_NUM_PARALLEL','NEXUS_EXTERNAL_IMPROVEMENT')) {
            throw 'Unexpected service environment setting'
        }
        $info.EnvironmentVariables[$entry] = $Spec.Environment[$entry]
    }
    return $info
}

function Start-NexusChild($Spec,[string]$Root) {
    $info=New-NexusProcessInfo $Spec $Root
    $request=@{exe=$info.FileName;argv=@($Spec.Args);visible=[bool]$Spec.Visible}
    $info.FileName=Get-NexusPython
    $info.Arguments='-I -B '+(ConvertTo-NexusArg (Join-Path $PSScriptRoot 'spawn_service.py'))
    $info.CreateNoWindow=$true
    $info.WindowStyle=[Diagnostics.ProcessWindowStyle]::Hidden
    $info.RedirectStandardInput=$true
    $info.RedirectStandardOutput=$true
    $info.RedirectStandardError=$true
    $launcher=[Diagnostics.Process]::Start($info)
    try {
        $payload=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json $request -Compress)))
        $launcher.StandardInput.WriteLine($payload)
        $launcher.StandardInput.Close()
        if (!$launcher.WaitForExit(12000)) { $launcher.Kill(); throw 'Service creation timed out' }
        if ($launcher.ExitCode -ne 0) { throw 'Service executable could not be started' }
        $number=[int]$launcher.StandardOutput.ReadToEnd().Trim()
        try { return [Diagnostics.Process]::GetProcessById($number) }
        catch {
            if ($Spec.Shared -or $Spec.Detached) { return [pscustomobject]@{HasExited=$true} }
            throw 'Service exited before its process identity could be recorded'
        }
    } finally { $launcher.Dispose() }
}

function Invoke-NexusPython($Exe,$Arguments,$Root,[int]$Timeout=15) {
    $info=New-NexusProcessInfo ([pscustomobject]@{Exe=$Exe;Args=$Arguments;Visible=$false}) $Root
    $info.RedirectStandardOutput=$true
    $info.RedirectStandardError=$true
    $info.StandardOutputEncoding=[Text.UTF8Encoding]::new($false)
    $child=[Diagnostics.Process]::Start($info)
    try {
        $stdout=$child.StandardOutput.ReadToEndAsync()
        $stderr=$child.StandardError.ReadToEndAsync()
        if (!$child.WaitForExit($Timeout*1000)) { $child.Kill(); throw 'Local helper timed out' }
        $result=$stdout.GetAwaiter().GetResult()
        [void]$stderr.GetAwaiter().GetResult()
        if ($child.ExitCode -ne 0 -or $result.Length -gt 2000000) {throw 'Local helper failed or returned invalid output'}
        $result | ConvertFrom-Json -ErrorAction Stop
    } finally { $child.Dispose() }
}

function Get-NexusPython {
    $names = @((Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object Source))
    $pythonHome = Join-Path $env:LOCALAPPDATA 'Programs\Python'
    $names += @(Get-ChildItem -LiteralPath $pythonHome -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | ForEach-Object {Join-Path $_.FullName 'python.exe'})
    foreach ($path in $names) {
        if ($path -notmatch '\\Microsoft\\WindowsApps\\' -and [IO.File]::Exists($path)) { return $path }
    }
    throw 'Python unavailable: check PATH and the per-user Python installation'
}

function New-NexusOwner($Id,$Process,$Boot,[string]$ExpectedExe) {
    if (!$ExpectedExe) {$ExpectedExe=$Process.MainModule.FileName}
    if (!$ExpectedExe) {throw 'Executable identity unavailable'}
    [pscustomobject]@{Id=$Id;Pid=$Process.Id;StartTicks=[string]$Process.StartTime.ToUniversalTime().Ticks;
        Exe=$ExpectedExe;Boot=$Boot}
}

function Get-NexusOwnedProcess($Record,$Boot) {
    if (!$Record -or !$Record.Exe -or !$Boot -or $Record.Boot -ne $Boot) { return }
    try {
        $p = [Diagnostics.Process]::GetProcessById([int]$Record.Pid)
        if (!$p.HasExited -and [string]$p.StartTime.ToUniversalTime().Ticks -eq $Record.StartTicks -and
            $p.MainModule.FileName -eq $Record.Exe) { return $p }
        $p.Dispose()
    } catch { return }
}

function Find-NexusRoot([string]$Explicit,[string]$ScriptDir) {
    $candidates = @($Explicit)
    if (!$Explicit) { $candidates=@($ScriptDir,$env:NEXUS_INSTALL_ROOT,
            (Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'AI\NEXUS-AI')) }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath (Join-Path $candidate 'nexus\launcher.py') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $candidate 'config\desktop.example.json') -PathType Leaf)) {
            return (Get-Item -LiteralPath $candidate).FullName
        }
    }
    throw 'NEXUS installation not found; use -Root with its installation directory'
}
