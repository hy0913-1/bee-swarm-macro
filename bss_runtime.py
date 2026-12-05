"""Scoped system wake request and read-only interactive-desktop detection."""
import ctypes as C
from ctypes import wintypes as W


class SystemAwake:
    def __init__(self,enabled=True,notify=lambda _:None,api=None):
        self.enabled,self.notify,self.api=enabled,notify,api;self.previous=None

    def start(self):
        if not self.enabled:return
        try:
            if self.api is None:
                self.api=C.WinDLL('kernel32',use_last_error=True).SetThreadExecutionState
                self.api.argtypes=[W.DWORD];self.api.restype=W.DWORD
            previous=self.api(0x80000001) # CONTINUOUS | SYSTEM_REQUIRED; display may power off.
            if previous:self.previous=previous
            else:self.notify('실행 중 PC 자동 절전 보류 요청 실패 · 전원 설정 확인 필요')
        except OSError:self.notify('PC 자동 절전 보류 기능을 사용할 수 없습니다.')

    def close(self):
        if self.previous is not None:
            self.api(self.previous|0x80000000);self.previous=None


def interactive_desktop(user=None):
    """Never switch/unlock desktops or change security policy."""
    user=user or C.WinDLL('user32',use_last_error=True)
    user.OpenInputDesktop.argtypes=[W.DWORD,W.BOOL,W.DWORD];user.OpenInputDesktop.restype=W.HANDLE
    user.CloseDesktop.argtypes=[W.HANDLE]
    user.GetUserObjectInformationW.argtypes=[W.HANDLE,C.c_int,C.c_void_p,W.DWORD,C.POINTER(W.DWORD)]
    desktop=user.OpenInputDesktop(0,False,1) # DESKTOP_READOBJECTS
    if not desktop:return False
    try:
        name=C.create_unicode_buffer(256);needed=W.DWORD()
        return bool(user.GetUserObjectInformationW(desktop,2,name,C.sizeof(name),C.byref(needed))
                    and name.value.casefold()=='default')
    finally:user.CloseDesktop(desktop)
