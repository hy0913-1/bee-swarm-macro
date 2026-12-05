"""Shared runtime/exclusive updater gate; imports perform no OS operations."""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path


class InstallationBusy(RuntimeError):pass


class InstallationLock:
    def __init__(self,root,exclusive=False):self.path=Path(root)/'.bss-runtime.lock';self.exclusive=exclusive;self.handle=None

    def __enter__(self):
        self.kernel=C.WinDLL('kernel32',use_last_error=True)
        self.kernel.CreateFileW.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE]
        self.kernel.CreateFileW.restype=W.HANDLE
        self.kernel.CloseHandle.argtypes=[W.HANDLE]
        handle=self.kernel.CreateFileW(str(self.path),0x40000000 if self.exclusive else 0x80000000,
                                       0 if self.exclusive else 1,None,4,0x80,None)
        if handle in (None,C.c_void_p(-1).value):
            raise InstallationBusy('매크로·실행창·폰 연결을 모두 종료한 뒤 업데이트하세요. 다른 업데이트가 실행 중일 수도 있습니다.')
        self.handle=handle;return self

    def __exit__(self,*_):
        if self.handle is not None:self.kernel.CloseHandle(self.handle);self.handle=None
