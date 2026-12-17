$ErrorActionPreference = 'Stop'
$moduleFile = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../manager/Windows.ps1')).Path
# Run on a fresh thread so the test can attach to an isolated desktop. It
# never calls SwitchDesktop, touches a real application window, or shows UI.
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
public static class NexusPrivateDesktop {
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern IntPtr GetThreadDesktop(uint tid);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CreateDesktop(string name, IntPtr device, IntPtr mode, int flags, uint access, IntPtr security);
    [DllImport("user32.dll", SetLastError=true)] static extern bool SetThreadDesktop(IntPtr desktop);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CreateWindowEx(int exStyle, string cls, string name, uint style, int x, int y, int w, int h, IntPtr parent, IntPtr menu, IntPtr instance, IntPtr param);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h,IntPtr after,int x,int y,int w,int height,uint flags);
    [DllImport("user32.dll")] public static extern bool DestroyWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int show);
    public static IntPtr[] Enter() {
        IntPtr old = GetThreadDesktop(GetCurrentThreadId());
        IntPtr test = CreateDesktop("NexusLayoutTest" + Guid.NewGuid().ToString("N"), IntPtr.Zero, IntPtr.Zero, 0, 0x1ff, IntPtr.Zero);
        if (test == IntPtr.Zero) throw new Win32Exception();
        if (!SetThreadDesktop(test)) { int error=Marshal.GetLastWin32Error(); CloseDesktop(test); throw new Win32Exception(error); }
        return new IntPtr[]{old,test};
    }
    public static void Exit(IntPtr[] pair) {
        if (!SetThreadDesktop(pair[0])) throw new Win32Exception();
        CloseDesktop(pair[1]);
    }
    public static IntPtr Window(int x, int y, int w, int h) {
        var result=CreateWindowEx(0,"STATIC","NEXUS isolated test",0x90000000, x,y,w,h, IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,IntPtr.Zero);
        if (result == IntPtr.Zero) throw new Win32Exception();
        return result;
    }
}
'@
$temp = Join-Path ([IO.Path]::GetTempPath()) ('nexus-layout-' + [guid]::NewGuid().ToString('N'))
$worker = [PowerShell]::Create()
try {
    [void]$worker.AddScript({
        param($ModulePath, $Directory)
        $ErrorActionPreference = 'Stop'
        . $ModulePath
        Initialize-NexusWindowApi
        $pair = [NexusPrivateDesktop]::Enter()
        $handle = [IntPtr]::Zero
        $previous = [NexusLayoutNative]::Dpi([IntPtr](-4))
        try {
            $display = @([NexusLayoutNative]::Displays() | Where-Object Primary)[0]
            $x = $display.WorkingArea.X + 30
            $y = $display.WorkingArea.Y + 25
            $handle = [NexusPrivateDesktop]::Window($x,$y,190,140)
            $binding = [pscustomobject]@{Id='office'; Pid=$PID; Handle=$handle.ToInt64()}
            if ((Save-NexusLayout $Directory @($binding)) -ne 1) { throw 'Did not save the private test window' }
            if ((Save-NexusLayout $Directory @($binding)) -ne 1) { throw 'Atomic update failed' }
            $layout = Join-Path $Directory 'window-layout.json'
            $saved = ([IO.File]::ReadAllText($layout) | ConvertFrom-Json).Windows[0]
            if ($saved.Id -ne 'office' -or $saved.X -ne 30 -or $saved.Y -ne 25 -or $saved.Width -ne 190 -or $saved.Height -ne 140) {
                throw ('Unexpected saved rectangle: ' + ($saved | ConvertTo-Json -Compress))
            }
            [void][NexusPrivateDesktop]::SetWindowPos($handle,[IntPtr]::Zero,$x+100,$y+80,160,110,0x14)
            if ((Restore-NexusLayout $Directory @($binding)) -ne 1) { throw 'Restore failed' }
            $after = [NexusLayoutNative]::Capture($handle,$PID)
            if ($after.X -ne 30 -or $after.Y -ne 25 -or $after.Width -ne 190 -or $after.Height -ne 140) { throw 'Window geometry did not round-trip' }
            [void][NexusPrivateDesktop]::ShowWindow($handle,3)
            if ((Save-NexusLayout $Directory @($binding)) -ne 1) { throw 'Could not save maximized state' }
            [void][NexusPrivateDesktop]::ShowWindow($handle,9)
            if ((Restore-NexusLayout $Directory @($binding)) -ne 1 -or -not [NexusLayoutNative]::Capture($handle,$PID).Maximized) { throw 'Maximized state did not round-trip' }
            $foreign = [pscustomobject]@{Id='office'; Pid=[int]::MaxValue; Handle=$handle.ToInt64()}
            if ((Restore-NexusLayout $Directory @($foreign)) -ne 0) { throw 'Applied layout to a mismatched PID' }
            [void][NexusPrivateDesktop]::ShowWindow($handle,0)
            if ((Save-NexusLayout $Directory @($binding)) -ne 0 -or (Restore-NexusLayout $Directory @($binding)) -ne 0) { throw 'Modified hidden window' }
            if (-not [IO.File]::Exists($layout)) { throw 'Discarded saved layout when window was hidden' }
        } finally {
            if ($handle -ne [IntPtr]::Zero) { [void][NexusPrivateDesktop]::DestroyWindow($handle) }
            if ($previous -ne [IntPtr]::Zero) { [void][NexusLayoutNative]::Dpi($previous) }
            [NexusPrivateDesktop]::Exit($pair)
        }
    }).AddArgument($moduleFile).AddArgument($temp)
    [void]$worker.Invoke()
    if ($worker.HadErrors) { throw ($worker.Streams.Error | Out-String) }
    'PASS isolated window save/move/restore, maximized state, atomic replacement, hidden window and wrong PID'
} finally {
    $worker.Dispose()
    if ((Split-Path -Parent ([IO.Path]::GetFullPath($temp))).TrimEnd('\') -eq ([IO.Path]::GetTempPath()).TrimEnd('\') -and
        (Split-Path -Leaf $temp) -match '^nexus-layout-[a-f0-9]{32}$' -and [IO.Directory]::Exists($temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
