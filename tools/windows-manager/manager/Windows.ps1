# Desktop and login links are per user. Existing links are adopted only if
# their ownership marker, directory, target and arguments all match.
function Set-NexusManagedLink {
    param([string]$Directory, [string]$Name, [string]$Root, [string]$Target,
          [string]$Arguments, [bool]$Enable, [int]$WindowStyle = 1)
    $rootPath = [IO.Path]::GetFullPath($Root)
    $linkPath = Join-Path $Directory ($Name + '.lnk')
    $marker = 'NEXUS-AI integrated manager / ' + $Name
    $shell = New-Object -ComObject WScript.Shell
    if (Test-Path -LiteralPath $linkPath) {
        $link = $shell.CreateShortcut($linkPath)
        if ($link.Description -cne $marker -or $link.WorkingDirectory -ne $rootPath -or
            $link.TargetPath -ne $Target -or $link.Arguments -cne $Arguments) {
            throw "An existing shortcut belongs to another configuration: $linkPath"
        }
        if (-not $Enable) { [IO.File]::Delete($linkPath) }
        return
    }
    if (-not $Enable) { return }
    if (-not [IO.File]::Exists($Target)) { throw "Shortcut target is missing: $Target" }
    [void][IO.Directory]::CreateDirectory($Directory)
    $tempPath = Join-Path $Directory ([guid]::NewGuid().ToString('N') + '.lnk')
    try {
        $link = $shell.CreateShortcut($tempPath)
        $link.TargetPath = $Target
        $link.Arguments = $Arguments
        $link.WorkingDirectory = $rootPath
        $link.Description = $marker
        $link.WindowStyle = $WindowStyle
        $link.Save()
        # File.Move fails if another program claimed the name in the meantime.
        [IO.File]::Move($tempPath, $linkPath)
    } finally {
        if ([IO.File]::Exists($tempPath)) { [IO.File]::Delete($tempPath) }
    }
}

function Install-NexusShortcuts {
    param([Parameter(Mandatory)][string]$Root, [switch]$Remove,
          [string]$DesktopDirectory = [Environment]::GetFolderPath('DesktopDirectory'))
    foreach ($spec in @(
        @{Name='NEXUS AI - Start'; Script='Start-NEXUS-All.cmd'}
        @{Name='NEXUS AI - Stop'; Script='Stop-NEXUS-All.cmd'}
        @{Name='NEXUS AI - Status'; Script='NEXUS-Status.cmd'}
    )) {
        $target = Join-Path ([IO.Path]::GetFullPath($Root)) $spec.Script
        Set-NexusManagedLink -Directory $DesktopDirectory -Name $spec.Name -Root $Root -Target $target -Arguments '' -Enable (-not $Remove)
    }
}

function Set-NexusAutoStart {
    param([Parameter(Mandatory)][string]$Root, [Parameter(Mandatory)][bool]$Enable,
          [string]$StartupDirectory = [Environment]::GetFolderPath('Startup'))
    $target = Join-Path ([IO.Path]::GetFullPath($Root)) 'Start-NEXUS-All.cmd'
    Set-NexusManagedLink -Directory $StartupDirectory -Name 'NEXUS AI - Unattended' -Root $Root -Target $target -Arguments '-Mode Unattended' -Enable $Enable -WindowStyle 7
}

function Set-NexusBootCheck {
    param([Parameter(Mandatory)][string]$Root, [Parameter(Mandatory)][bool]$Enable,
          [string]$StartupDirectory = [Environment]::GetFolderPath('Startup'))
    $entry = Join-Path ([IO.Path]::GetFullPath($Root)) 'NEXUS-Manager.ps1'
    if ($Enable -and -not [IO.File]::Exists($entry)) { throw "Boot check entry is missing: $entry" }
    $target = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' + $entry + '" -Action VerifyBoot'
    Set-NexusManagedLink -Directory $StartupDirectory -Name 'NEXUS AI - Verify boot' -Root $Root -Target $target -Arguments $arguments -Enable $Enable -WindowStyle 7
}

function Initialize-NexusWindowApi {
    if ('NexusLayoutNative' -as [type]) { return }
    Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Runtime.InteropServices;

public static class NexusLayoutNative {
    [StructLayout(LayoutKind.Sequential)] struct R { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] struct P { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] struct Placement {
        public int Length, Flags, Show; public P Min, Max; public R Normal;
    }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] struct Info {
        public int Size; public R Bounds, Work; public int Flags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=32)] public string Device;
    }
    public sealed class Display {
        public string DeviceName; public bool Primary; public Rectangle WorkingArea, Bounds;
    }
    public sealed class Snapshot {
        public string Monitor; public int WorkWidth, WorkHeight, X, Y, Width, Height;
        public bool Maximized;
    }
    delegate bool WindowCallback(IntPtr h, IntPtr data);
    delegate bool MonitorCallback(IntPtr m, IntPtr dc, ref R rect, IntPtr data);
    [DllImport("user32.dll")] static extern bool EnumWindows(WindowCallback f, IntPtr data);
    [DllImport("user32.dll")] static extern bool EnumDisplayMonitors(IntPtr dc, IntPtr clip, MonitorCallback f, IntPtr data);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern bool GetMonitorInfo(IntPtr h, ref Info info);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr h, uint flags);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h, uint cmd);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint flags);
    [DllImport("user32.dll", EntryPoint="GetWindowLongW")] static extern int GetWindowLong(IntPtr h, int index);
    [DllImport("user32.dll")] static extern bool GetWindowPlacement(IntPtr h, ref Placement p);
    [DllImport("user32.dll")] static extern bool SetWindowPlacement(IntPtr h, ref Placement p);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

    public static IntPtr Dpi(IntPtr context) {
        try { return SetThreadDpiAwarenessContext(context); }
        catch (EntryPointNotFoundException) { return IntPtr.Zero; }
    }
    static Display ReadDisplay(IntPtr m) {
        Info info = new Info(); info.Size = Marshal.SizeOf(typeof(Info));
        if (!GetMonitorInfo(m, ref info)) return null;
        return new Display { DeviceName=info.Device, Primary=(info.Flags & 1) != 0,
            WorkingArea=Rectangle.FromLTRB(info.Work.Left,info.Work.Top,info.Work.Right,info.Work.Bottom),
            Bounds=Rectangle.FromLTRB(info.Bounds.Left,info.Bounds.Top,info.Bounds.Right,info.Bounds.Bottom) };
    }
    public static Display[] Displays() {
        var all = new List<Display>();
        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero,
            delegate(IntPtr m, IntPtr dc, ref R r, IntPtr data) {
                var d = ReadDisplay(m); if (d != null) all.Add(d); return true;
            }, IntPtr.Zero);
        return all.ToArray();
    }
    static bool Owned(IntPtr h, int pid) {
        uint owner;
        return pid > 0 && h != IntPtr.Zero && GetWindowThreadProcessId(h, out owner) != 0 &&
            owner == pid && IsWindowVisible(h) && GetAncestor(h,2) == h &&
            GetWindow(h,4) == IntPtr.Zero && (GetWindowLong(h,-20) & 0x80) == 0;
    }
    public static IntPtr Find(int pid, IntPtr hint) {
        if (pid <= 0) return IntPtr.Zero;
        if (hint != IntPtr.Zero) return Owned(hint,pid) ? hint : IntPtr.Zero;
        IntPtr result = IntPtr.Zero;
        EnumWindows(delegate(IntPtr h, IntPtr unused) {
            if (!Owned(h,pid)) return true;
            result=h; return false;
        },IntPtr.Zero);
        return result;
    }
    public static Snapshot Capture(IntPtr h, int pid) {
        Placement p = new Placement(); p.Length=Marshal.SizeOf(typeof(Placement));
        if (!Owned(h,pid) || !GetWindowPlacement(h,ref p)) return null;
        var d = ReadDisplay(MonitorFromWindow(h,2)); if (d == null) return null;
        // WINDOWPLACEMENT on non-tool windows uses workspace coordinates.
        return new Snapshot { Monitor=d.DeviceName, WorkWidth=d.WorkingArea.Width,
            WorkHeight=d.WorkingArea.Height, X=p.Normal.Left-d.Bounds.Left, Y=p.Normal.Top-d.Bounds.Top,
            Width=p.Normal.Right-p.Normal.Left, Height=p.Normal.Bottom-p.Normal.Top,
            Maximized=p.Show==3 || ((p.Show==2 || p.Show==7) && (p.Flags & 2)!=0) };
    }
    public static bool Apply(IntPtr h, int pid, Rectangle rect, Display d, bool maximize) {
        Placement p = new Placement(); p.Length=Marshal.SizeOf(typeof(Placement));
        if (!Owned(h,pid) || !GetWindowPlacement(h,ref p)) return false;
        int dx=d.WorkingArea.Left-d.Bounds.Left, dy=d.WorkingArea.Top-d.Bounds.Top;
        p.Normal=new R {Left=rect.Left-dx, Top=rect.Top-dy, Right=rect.Right-dx, Bottom=rect.Bottom-dy};
        p.Flags=0; p.Show=4; // SW_SHOWNOACTIVATE
        if (!SetWindowPlacement(h,ref p)) return false;
        if (!maximize) return true;
        p.Show=3; return Owned(h,pid) && SetWindowPlacement(h,ref p);
    }
}
'@
}

function Get-NexusWindowBinding($Window) {
    $processId = [int]$Window.Pid
    if ($processId -le 0) { return }
    $parent = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if (-not $parent -or $parent.ProcessName -in @('WindowsTerminal','WindowsTerminalPreview','OpenConsole')) { return }
    $hint = [IntPtr]::Zero
    if ($Window.PSObject.Properties['Handle'] -or ($Window -is [System.Collections.IDictionary] -and $Window.Contains('Handle'))) {
        $hint = [IntPtr]([long]$Window.Handle)
    }
    $handle = [NexusLayoutNative]::Find($processId, $hint)
    if ($handle -ne [IntPtr]::Zero) { return @{Handle=$handle; Pid=$processId} }
    if ($hint -ne [IntPtr]::Zero) { return }
    # Only a dedicated system console or a Python child of a known wrapper is
    # eligible. A shared Terminal window can host unrelated tabs.
    if ($parent.ProcessName -notin @('cmd','python','pythonw','conhost','powershell','pwsh')) { return }
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$processId" -ErrorAction SilentlyContinue)
    foreach ($child in $children) {
        if (-not $child.CreationDate -or $child.CreationDate -lt $parent.StartTime) { continue }
        $isConsole = $child.Name -ieq 'conhost.exe' -and $child.ExecutablePath -ieq (Join-Path ([Environment]::SystemDirectory) 'conhost.exe')
        $isPython = $parent.ProcessName -in @('cmd','conhost','powershell','pwsh') -and $child.Name -in @('python.exe','pythonw.exe')
        if (-not ($isConsole -or $isPython)) { continue }
        $handle = [NexusLayoutNative]::Find([int]$child.ProcessId, [IntPtr]::Zero)
        if ($handle -ne [IntPtr]::Zero) { return @{Handle=$handle; Pid=[int]$child.ProcessId} }
    }
}

function Get-NexusTargetDisplay($Row, $Screens) {
    foreach ($screen in $Screens) { if ($screen.DeviceName -eq $Row.Monitor) { return $screen } }
    foreach ($screen in $Screens) { if ($screen.Primary) { return $screen } }
    if ($Screens.Count) { return $Screens[0] }
}

function Get-NexusTargetRectangle($Row, $Screens) {
    $screen = Get-NexusTargetDisplay $Row $Screens
    if (-not $screen -or $Row.WorkWidth -le 0 -or $Row.WorkHeight -le 0 -or $Row.Width -le 0 -or $Row.Height -le 0) { return }
    $work = $screen.WorkingArea
    if ($work.Width -le 0 -or $work.Height -le 0) { return }
    $sx = $work.Width / [double]$Row.WorkWidth
    $sy = $work.Height / [double]$Row.WorkHeight
    $width = [int][Math]::Max(1.0,[Math]::Min([double]$work.Width,[Math]::Round($Row.Width * $sx)))
    $height = [int][Math]::Max(1.0,[Math]::Min([double]$work.Height,[Math]::Round($Row.Height * $sy)))
    $x = [int][Math]::Max(0.0,[Math]::Min([double]($work.Width-$width),[Math]::Round($Row.X * $sx)))
    $y = [int][Math]::Max(0.0,[Math]::Min([double]($work.Height-$height),[Math]::Round($Row.Y * $sy)))
    [Drawing.Rectangle]::new($work.Left+$x,$work.Top+$y,$width,$height)
}

function Save-NexusLayout {
    param([Parameter(Mandatory)][string]$Directory, [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Windows)
    if (-not $Windows.Count) { return 0 }
    Initialize-NexusWindowApi
    $layoutFile = Join-Path $Directory 'window-layout.json'
    $rows = @{}
    if ([IO.File]::Exists($layoutFile)) {
        foreach ($row in ([IO.File]::ReadAllText($layoutFile) | ConvertFrom-Json).Windows) { $rows[[string]$row.Id] = $row }
    }
    $saved = 0
    $previous = [NexusLayoutNative]::Dpi([IntPtr](-4))
    try {
        foreach ($window in $Windows) {
            $binding = Get-NexusWindowBinding $window
            if (-not $binding) { continue }
            $record = [NexusLayoutNative]::Capture($binding.Handle, $binding.Pid)
            if (-not $record -or $record.Width -le 0 -or $record.Height -le 0) { continue }
            $record = $record | Select-Object @{Name='Id'; Expression={ [string]$window.Id }}, *
            $rows[[string]$window.Id] = $record
            $saved++
        }
    } finally { if ($previous -ne [IntPtr]::Zero) { [void][NexusLayoutNative]::Dpi($previous) } }
    if ($saved) {
        [void][IO.Directory]::CreateDirectory($Directory)
        $tempFile = Join-Path $Directory ([guid]::NewGuid().ToString('N') + '.tmp')
        try {
            $json = @{ Version=1; Windows=@($rows.Values) } | ConvertTo-Json -Depth 4
            [IO.File]::WriteAllText($tempFile,$json)
            if ([IO.File]::Exists($layoutFile)) { [IO.File]::Replace($tempFile,$layoutFile,[System.Management.Automation.Language.NullString]::Value) }
            else { [IO.File]::Move($tempFile,$layoutFile) }
        } finally { if ([IO.File]::Exists($tempFile)) { [IO.File]::Delete($tempFile) } }
    }
    return $saved
}

function Restore-NexusLayout {
    param([Parameter(Mandatory)][string]$Directory, [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Windows)
    $layoutFile = Join-Path $Directory 'window-layout.json'
    if (-not $Windows.Count -or -not [IO.File]::Exists($layoutFile)) { return 0 }
    Initialize-NexusWindowApi
    $rows = @{}
    foreach ($row in ([IO.File]::ReadAllText($layoutFile) | ConvertFrom-Json).Windows) { $rows[[string]$row.Id] = $row }
    $restored = 0
    $previous = [NexusLayoutNative]::Dpi([IntPtr](-4))
    try {
        $screens = @([NexusLayoutNative]::Displays())
        foreach ($window in $Windows) {
            $row = $rows[[string]$window.Id]
            if (-not $row) { continue }
            $rect = Get-NexusTargetRectangle $row $screens
            if (-not $rect) { continue }
            $binding = Get-NexusWindowBinding $window
            if (-not $binding) { continue }
            $screen = Get-NexusTargetDisplay $row $screens
            if ([NexusLayoutNative]::Apply($binding.Handle,$binding.Pid,$rect,$screen,[bool]$row.Maximized)) { $restored++ }
        }
    } finally { if ($previous -ne [IntPtr]::Zero) { [void][NexusLayoutNative]::Dpi($previous) } }
    return $restored
}
