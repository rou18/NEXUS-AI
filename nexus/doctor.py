"""Read-only environment report. No keys, account names or user documents."""
import ctypes
import os
import platform
import shutil
import subprocess
from pathlib import Path


def inspect():
    result = {'os': platform.platform(), 'python': platform.python_version(),
              'nvidia_key_in_environment': bool(os.environ.get('NVIDIA_API_KEY')),
              'inference': 'local Ollama default; NVIDIA explicit; no CUDA', 'codex_runtime': 'optional advice only',
              'tools': {}, 'ruflo_starter_directory_present': (Path.home() / 'ruflo-starter').is_dir()}
    for name in ('git', 'node', 'ruflo', 'n8n', 'antigravity'):
        exe = shutil.which(name)
        result['tools'][name] = {'available': bool(exe), 'version': None}
        if exe and name in ('git', 'node'):
            try:
                p = subprocess.run([exe, '--version'], capture_output=True, text=True, timeout=5, shell=False)
                result['tools'][name]['version'] = p.stdout.strip() if p.returncode == 0 else None
            except OSError:
                pass
    if os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key:
                result['cpu'] = winreg.QueryValueEx(key, 'ProcessorNameString')[0].strip()
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Video') as key:
                gpus = []
                for i in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        with winreg.OpenKey(key, winreg.EnumKey(key, i) + r'\0000') as sub:
                            gpus.append(winreg.QueryValueEx(sub, 'DriverDesc')[0])
                    except OSError:
                        pass
                result['gpu'] = sorted(set(gpus))
        except OSError:
            result['hardware_registry'] = 'unavailable'
        class Memory(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ('total_phys','avail_phys','total_page','avail_page','total_virtual','avail_virtual','extended')]
        memory = Memory()
        memory.length = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            result['ram_gib'] = round(memory.total_phys / 2**30, 1)
        result['monitor_count'] = ctypes.windll.user32.GetSystemMetrics(80)
        result['virtual_desktop'] = {name: ctypes.windll.user32.GetSystemMetrics(index)
                                     for name, index in (('x',76),('y',77),('width',78),('height',79))}
    return result
