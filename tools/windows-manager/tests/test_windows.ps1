$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../manager/Windows.ps1')
Add-Type -AssemblyName System.Drawing

function Assert-True($Condition, $Message) { if (-not $Condition) { throw $Message } }

$temp = Join-Path ([IO.Path]::GetTempPath()) ('nexus-windows-' + [guid]::NewGuid().ToString('N'))
$install = Join-Path $temp 'Install with spaces'
$desktop = Join-Path $temp 'Desktop'
$startup = Join-Path $temp 'Startup'
try {
    foreach ($dir in @($install, $desktop, $startup)) { [void][IO.Directory]::CreateDirectory($dir) }
    foreach ($name in @('Start-NEXUS-All.cmd', 'Stop-NEXUS-All.cmd', 'NEXUS-Status.cmd', 'NEXUS-Manager.ps1')) {
        [IO.File]::WriteAllText((Join-Path $install $name), '@echo off')
    }
    Install-NexusShortcuts -Root $install -DesktopDirectory $desktop
    Install-NexusShortcuts -Root $install -DesktopDirectory $desktop
    $shell = New-Object -ComObject WScript.Shell
    $links = @(Get-ChildItem -LiteralPath $desktop -Filter '*.lnk')
    Assert-True ($links.Count -eq 3) 'Expected three desktop links after repeated install'
    $targets = @($links | ForEach-Object { $shell.CreateShortcut($_.FullName).TargetPath })
    foreach ($name in @('Start-NEXUS-All.cmd', 'Stop-NEXUS-All.cmd', 'NEXUS-Status.cmd')) {
        Assert-True ($targets -contains (Join-Path $install $name)) "Missing shortcut target $name"
    }
    Assert-True (@(Get-ChildItem -LiteralPath $startup).Count -eq 0) 'Startup must be opt-in'
    Set-NexusAutoStart -Root $install -Enable $true -StartupDirectory $startup
    Set-NexusAutoStart -Root $install -Enable $true -StartupDirectory $startup
    $loginLinks = @(Get-ChildItem -LiteralPath $startup -Filter '*.lnk')
    Assert-True ($loginLinks.Count -eq 1) 'Expected exactly one login shortcut'
    $login = $shell.CreateShortcut($loginLinks[0].FullName)
    Assert-True ($login.Arguments -eq '-Mode Unattended' -and $login.TargetPath -eq (Join-Path $install 'Start-NEXUS-All.cmd')) 'Wrong unattended command'
    Set-NexusAutoStart -Root $install -Enable $false -StartupDirectory $startup
    Set-NexusAutoStart -Root $install -Enable $false -StartupDirectory $startup
    Assert-True (@(Get-ChildItem -LiteralPath $startup).Count -eq 0) 'Login link should be removed'
    Set-NexusBootCheck -Root $install -Enable $true -StartupDirectory $startup
    $bootLinks = @(Get-ChildItem -LiteralPath $startup -Filter '*.lnk')
    Assert-True ($bootLinks.Count -eq 1) 'Boot check must be independent of service autostart'
    $boot = $shell.CreateShortcut($bootLinks[0].FullName)
    Assert-True ($boot.TargetPath -like '*\powershell.exe' -and $boot.Arguments -like '*-WindowStyle Hidden -ExecutionPolicy RemoteSigned*' -and $boot.Arguments.Contains('"' + (Join-Path $install 'NEXUS-Manager.ps1') + '" -Action VerifyBoot')) 'Boot check must run passive verification'
    Set-NexusBootCheck -Root $install -Enable $false -StartupDirectory $startup
    Assert-True (@(Get-ChildItem -LiteralPath $startup).Count -eq 0) 'Boot check removal failed'
    $login.Description = 'User-created shortcut'
    $login.Save()
    foreach ($enable in @($true, $false)) {
        $blocked = $false
        try { Set-NexusAutoStart -Root $install -Enable $enable -StartupDirectory $startup } catch { $blocked = $true }
        Assert-True $blocked 'Expected an explicit collision result'
        Assert-True ((Test-Path -LiteralPath $loginLinks[0].FullName) -and $shell.CreateShortcut($loginLinks[0].FullName).Description -eq 'User-created shortcut') 'Modified a foreign shortcut'
    }
    Install-NexusShortcuts -Root $install -DesktopDirectory $desktop -Remove
    Assert-True (@(Get-ChildItem -LiteralPath $desktop).Count -eq 0) 'Desktop removal failed'

    $row = [pscustomobject]@{ Monitor='Display 2'; WorkWidth=1600; WorkHeight=900; X=100; Y=20; Width=1000; Height=800 }
    $screens = @(
        [pscustomobject]@{DeviceName='Display 1'; Primary=$true; WorkingArea=[Drawing.Rectangle]::new(0,40,1200,760)}
        [pscustomobject]@{DeviceName='Display 2'; Primary=$false; WorkingArea=[Drawing.Rectangle]::new(-1600,-80,1600,900)}
    )
    $r = Get-NexusTargetRectangle $row $screens
    Assert-True ($r.X -eq -1500 -and $r.Y -eq -60 -and $r.Width -eq 1000 -and $r.Height -eq 800) 'Lost signed monitor position'
    $row.Monitor = 'Removed'
    $row.X = 1900
    $row.Width = 2300
    $r = Get-NexusTargetRectangle $row $screens
    Assert-True ($r.X -eq 0 -and $r.Y -ge 40 -and $r.Bottom -le 800 -and $r.Width -eq 1200) 'Missing monitor fallback failed'

    Initialize-NexusWindowApi
    Assert-True ([NexusLayoutNative]::Find(0, [IntPtr]::Zero) -eq [IntPtr]::Zero) 'Missing PID was accepted'
    Save-NexusLayout -Directory $temp -Windows @()
    Restore-NexusLayout -Directory $temp -Windows @()
    Write-Output 'PASS Windows integration: shortcuts, login ownership, signed and changed monitor geometry, empty layout'
} finally {
    if ((Split-Path -Parent ([IO.Path]::GetFullPath($temp))).TrimEnd('\') -eq ([IO.Path]::GetTempPath()).TrimEnd('\') -and
        (Split-Path -Leaf $temp) -match '^nexus-windows-[a-f0-9]{32}$' -and [IO.Directory]::Exists($temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
