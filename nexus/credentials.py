"""Windows Credential Manager generic credential; never write plaintext keys."""
import ctypes
import os
from ctypes import wintypes

from .state import Blocked

TARGET = 'NEXUS-AI/NVIDIA'


class Credential(ctypes.Structure):
    _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD),
                ('TargetName', wintypes.LPWSTR), ('Comment', wintypes.LPWSTR),
                ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
                ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)), ('Persist', wintypes.DWORD),
                ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
                ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR)]


def read_key():
    if os.name != 'nt':
        return None
    api = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
    pointer = ctypes.POINTER(Credential)()
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
    api.CredReadW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    if not api.CredReadW(TARGET, 1, 0, ctypes.byref(pointer)):
        if ctypes.get_last_error() == 1168:
            return None
        raise Blocked('Windows 자격 증명 읽기 실패')
    try:
        item = pointer.contents
        return ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize).decode('utf-8')
    finally:
        api.CredFree(pointer)


def save_key(key):
    if os.name != 'nt' or not key.startswith('nvapi-') or not 10 < len(key) <= 2500:
        raise Blocked('Windows 및 유효한 NVIDIA 키 필요')
    api = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
    raw = key.encode('utf-8')
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    cred = Credential(Type=1, TargetName=TARGET, CredentialBlobSize=len(raw),
                      CredentialBlob=buf, Persist=2, UserName='NVIDIA')
    api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    try:
        if not api.CredWriteW(ctypes.byref(cred), 0):
            raise Blocked('Windows 자격 증명 저장 실패')
    finally:
        ctypes.memset(buf, 0, len(raw))
