"""Read-only Windows capabilities. No mouse, keyboard, UAC or account actions."""
import argparse
import ctypes as C
from ctypes import wintypes as W
import json
import hashlib
import os
from pathlib import Path
import subprocess
import time

from .state import Blocked


def _windows():
    if os.name != 'nt': raise Blocked('Windows 전용 기능')
    user, kernel = C.windll.user32, C.windll.kernel32
    user.GetForegroundWindow.restype = W.HWND
    kernel.OpenProcess.restype = W.HANDLE
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.CloseHandle.argtypes = [W.HANDLE]
    return user, kernel


def _input():
    class LAST(C.Structure):
        _fields_ = [('size', W.UINT), ('tick', W.DWORD)]
    value = LAST(C.sizeof(LAST), 0)
    if not C.windll.user32.GetLastInputInfo(C.byref(value)):
        raise Blocked('사용자 입력 상태 확인 실패')
    return value.tick


def _virtual_bounds(monitors):
    return [min(x['rect'][0] for x in monitors), min(x['rect'][1] for x in monitors),
            max(x['rect'][2] for x in monitors), max(x['rect'][3] for x in monitors)]


def desktop_status():
    user, kernel = _windows()
    monitors = []
    callback = C.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, C.POINTER(W.RECT), W.LPARAM)
    def collect(handle, dc, rect, data):
        value = rect.contents
        monitors.append({'id': len(monitors), 'rect': [value.left, value.top, value.right, value.bottom]})
        return True
    if not user.EnumDisplayMonitors(None, None, callback(collect), 0) or not monitors:
        raise Blocked('모니터 확인 실패')
    return {'available': True, 'read_only': True, 'monitors': monitors,
            'virtual_bounds': _virtual_bounds(monitors),
            'idle_ms': (kernel.GetTickCount() - _input()) & 0xffffffff}


def _window_snapshot(hwnd, pid):
    user, kernel = _windows()
    handle = W.HWND(hwnd)
    actual = W.DWORD()
    user.GetWindowThreadProcessId(handle, C.byref(actual))
    if actual.value != pid or user.IsIconic(handle):
        raise Blocked('승인한 창/프로세스가 아니거나 최소화되어 있습니다')
    rect = W.RECT()
    if not user.GetWindowRect(handle, C.byref(rect)) or rect.right <= rect.left or rect.bottom <= rect.top:
        raise Blocked('창 좌표 확인 실패')
    bounds = desktop_status()['virtual_bounds']
    if rect.right <= bounds[0] or rect.bottom <= bounds[1] or rect.left >= bounds[2] or rect.top >= bounds[3]:
        raise Blocked('창이 모니터 범위 밖입니다')
    process = kernel.OpenProcess(0x1000, False, pid)
    if not process: raise Blocked('프로세스 권한 확인 실패')
    token = W.HANDLE()
    try:
        advapi = C.windll.advapi32
        advapi.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, C.POINTER(W.HANDLE)]
        if not advapi.OpenProcessToken(process, 8, C.byref(token)):
            raise Blocked('프로세스 토큰 확인 실패')
        elevation, length = W.DWORD(), W.DWORD()
        advapi.GetTokenInformation.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
        if not advapi.GetTokenInformation(token, 20, C.byref(elevation), C.sizeof(elevation), C.byref(length)) or elevation.value:
            raise Blocked('관리자 창은 검사할 수 없습니다')
        created, exited, kerneltime, usertime = W.FILETIME(), W.FILETIME(), W.FILETIME(), W.FILETIME()
        kernel.GetProcessTimes.argtypes = [W.HANDLE, *([C.POINTER(W.FILETIME)] * 4)]
        if not kernel.GetProcessTimes(process, C.byref(created), C.byref(exited), C.byref(kerneltime), C.byref(usertime)):
            raise Blocked('프로세스 생성 시각 확인 실패')
        return {'hwnd': hwnd, 'pid': pid, 'created': created.dwHighDateTime << 32 | created.dwLowDateTime,
                'rect': [rect.left, rect.top, rect.right, rect.bottom],
                'visible': bool(user.IsWindowVisible(handle)),
                'foreground': user.GetForegroundWindow(), 'last_input': _input()}
    finally:
        if token: kernel.CloseHandle(token)
        kernel.CloseHandle(process)


def _uia(hwnd, check_stop):
    from .installation import defaults
    framework = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319'
    source = Path(__file__).with_name('devtools_assets') / 'DesktopInspect.cs'
    cache = Path(defaults()['state']) / 'tools'
    if cache.is_symlink() or cache.is_junction(): raise Blocked('도우미 경로 링크 금지')
    cache.mkdir(exist_ok=True, parents=True)
    helper = cache / ('uia-' + hashlib.sha256(source.read_bytes()).hexdigest()[:20] + '.exe')
    if helper.is_symlink() or (helper.exists() and helper.stat().st_nlink > 1): raise Blocked('도우미 파일 링크 금지')
    env = {k: v for k, v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')}
    if not helper.exists():
        check_stop()
        references = [framework / 'WPF/UIAutomationClient.dll', framework / 'WPF/UIAutomationTypes.dll',
                      framework / 'WPF/WindowsBase.dll', framework / 'System.Web.Extensions.dll']
        compiled = subprocess.run([str(framework / 'csc.exe'), '/nologo', '/target:exe', '/out:' + str(helper),
                                   *['/reference:' + str(p) for p in references], str(source)],
                                  env=env, capture_output=True, timeout=15,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if compiled.returncode: raise Blocked('Windows 접근성 도우미 컴파일 실패')
    check_stop()
    proc = subprocess.Popen([str(helper), str(hwnd)],
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        deadline = time.monotonic() + 8
        while True:
            check_stop()
            try:
                out, err = proc.communicate(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline: raise Blocked('창 검사 시간 초과')
        if proc.returncode or len(out) > 65536:
            raise Blocked('UI Automation 검사 실패')
        return json.loads(out.decode('utf-8-sig'))
    finally:
        if proc.poll() is None: proc.kill()
        proc.communicate()


def inspect_window(hwnd, pid, *, check_stop=None):
    if type(hwnd) is not int or type(pid) is not int or not 0 < hwnd < 2**63 or not 0 < pid < 2**32:
        raise Blocked('사용자가 지정한 창 핸들과 프로세스 ID가 필요합니다')
    stop = check_stop or (lambda: None)
    stop()
    before = _window_snapshot(hwnd, pid)
    tree = _uia(hwnd, stop)
    stop()
    if _window_snapshot(hwnd, pid) != before:
        raise Blocked('사용자 입력 또는 대상 창 변경: 검사 결과 폐기')
    if not isinstance(tree, dict) or set(tree) != {'controls', 'truncated'} or not isinstance(tree['controls'], list) or len(tree['controls']) > 128:
        raise Blocked('UI Automation 응답 크기/스키마 오류')
    for node in tree['controls']:
        if not isinstance(node, dict) or set(node) != {'depth', 'type', 'enabled', 'offscreen', 'password', 'rect'}:
            raise Blocked('민감한 창 내용 또는 미지원 필드 차단')
    return {'hwnd': hwnd, 'pid': pid, 'read_only': True, **tree}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['status', 'inspect'])
    parser.add_argument('--hwnd', type=int)
    parser.add_argument('--pid', type=int)
    args = parser.parse_args()
    result = desktop_status() if args.command == 'status' else inspect_window(args.hwnd, args.pid)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__': main()
