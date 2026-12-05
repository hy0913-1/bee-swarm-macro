"""Bee Swarm input isolated from KL farming; copied guarded Win32 input logic.

Points use the observed game viewport, then map to the current client rectangle
inside a per-monitor DPI-aware context. No game is opened at import time.
"""
import ctypes as C
from ctypes import wintypes as W
import math
import time
from kl_ui import physical_pixels, client_to_screen, normalized_mouse

class Retryable(RuntimeError):
    pass


class DesktopUnavailable(Retryable):
    def __init__(self,message,point=None,viewport=None):
        super().__init__(message);self.point,self.viewport=point,viewport


def movement_keys(own, target, rotation, previous=None):
    dx, dz = target[0] - own[0], target[2] - own[2]
    length = math.hypot(dx, dz)
    if length < 0.01:
        return set()
    forward = (-rotation[2], -rotation[8])
    right = (rotation[0], rotation[6])
    fl, rl = math.hypot(*forward), math.hypot(*right)
    if fl < 0.01 or rl < 0.01:
        raise Retryable("카메라가 수직을 향합니다. 수평에 가깝게 돌린 뒤 재시작해 주세요.")
    f = (dx * forward[0] + dz * forward[1]) / length / fl
    r = (dx * right[0] + dz * right[1]) / length / rl
    if not all(math.isfinite(v) for v in (f,r)):
        raise Retryable('이동 방향을 확인하지 못했습니다.')
    if previous is None:
        return ({"w"} if f > 0.35 else {"s"} if f < -0.35 else set()) | ({"d"} if r > 0.35 else {"a"} if r < -0.35 else set())
    # Different engage/release thresholds stop W/D chatter at diagonal edges.
    def axis(value,positive,negative):
        if positive in previous and value>.25:return {positive}
        if negative in previous and value<-.25:return {negative}
        return {positive} if value>.45 else {negative} if value<-.45 else set()
    return axis(f,'w','s') | axis(r,'d','a')


class KEYINPUT(C.Structure):
    _fields_ = [("vk", W.WORD), ("scan", W.WORD), ("flags", W.DWORD), ("time", W.DWORD), ("extra", C.c_size_t)]


class MOUSEINPUT(C.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("data", W.DWORD), ("flags", W.DWORD), ("time", W.DWORD), ("extra", C.c_size_t)]


class INPUTUNION(C.Union):
    _fields_ = [("key", KEYINPUT), ("mouse", MOUSEINPUT)]


class INPUT(C.Structure):
    _fields_ = [("kind", W.DWORD), ("data", INPUTUNION)]


class Controls:
    def __init__(self, pid, click_delay_ms=40):
        self.pid = pid
        if not 10 <= click_delay_ms <= 500:
            raise ValueError('클릭 대기 시간은 10~500ms 범위로 설정하세요.')
        self.click_delay_seconds = click_delay_ms/1000
        self.u = C.WinDLL("user32", use_last_error=True)
        self.u.GetForegroundWindow.restype = W.HWND
        self.u.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
        self.u.GetClientRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
        self.u.ClientToScreen.argtypes = [W.HWND, C.POINTER(W.POINT)]
        self.u.SetForegroundWindow.argtypes = [W.HWND]
        self.u.IsIconic.argtypes = [W.HWND]
        self.u.ShowWindow.argtypes = [W.HWND, C.c_int]
        self.u.SendInput.argtypes = [W.UINT, C.POINTER(INPUT), C.c_int]
        self.held = set()

    def foreground(self):
        handle = self.u.GetForegroundWindow()
        pid = W.DWORD()
        self.u.GetWindowThreadProcessId(handle, C.byref(pid))
        return handle if pid.value == self.pid and not self.u.IsIconic(handle) else None

    def interactive_desktop(self):
        from bss_runtime import interactive_desktop
        now=time.monotonic()
        if now>=getattr(self,'desktop_check_at',0):
            self.desktop_available=interactive_desktop(self.u);self.desktop_check_at=now+.25
        return self.desktop_available

    def mapping_ready(self,point,viewport):
        try:
            info=self.input_point_snapshot(point,viewport)
            if not info:return False
            desktop=tuple(self.u.GetSystemMetrics(i) for i in (76,77,78,79))
            normalized_mouse(info['mapped_point'],desktop)
            return True
        except ValueError:return False

    def desktop_idle_seconds(self):
        class LastInput(C.Structure):
            _fields_ = [("size", W.UINT), ("tick", W.DWORD)]
        info = LastInput()
        info.size = C.sizeof(info)
        if not self.u.GetLastInputInfo(C.byref(info)):
            return 0
        return ((C.windll.kernel32.GetTickCount() - info.tick) & 0xffffffff) / 1000

    def focus(self):
        if not self.interactive_desktop():raise DesktopUnavailable('화면 잠금/입력 데스크톱 대기')
        callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        self.u.EnumWindows.argtypes = [callback_type, W.LPARAM]
        self.u.IsWindowVisible.argtypes = [W.HWND]
        matches = []
        def visit(handle, _):
            pid = W.DWORD()
            self.u.GetWindowThreadProcessId(handle, C.byref(pid))
            if pid.value == self.pid and self.u.IsWindowVisible(handle):
                rect = W.RECT()
                self.u.GetClientRect(handle, C.byref(rect))
                if rect.right > 300 and rect.bottom > 200:
                    matches.append(handle)
            return True
        self.u.EnumWindows(callback_type(visit), 0)
        if len(matches) != 1:
            raise Retryable("Roblox 게임 창을 하나로 확인하지 못했습니다.")
        if self.u.IsIconic(matches[0]):
            self.u.ShowWindow(matches[0], 9)  # SW_RESTORE
        self.u.SetForegroundWindow(matches[0])
        time.sleep(.05)
        if not self.foreground():
            # Windows can reject SetForegroundWindow even after an explicit
            # macro start. Release Alt in all cases before checking the result.
            scan=self.u.MapVirtualKeyW(0x12,0)
            down=INPUT(1,INPUTUNION(key=KEYINPUT(0,scan,8,0,0)))
            up=INPUT(1,INPUTUNION(key=KEYINPUT(0,scan,10,0,0)))
            self.u.SendInput(1,C.byref(down),C.sizeof(INPUT))
            try:self.u.SetForegroundWindow(matches[0])
            finally:self.u.SendInput(1,C.byref(up),C.sizeof(INPUT))
            time.sleep(.1)
        if not self.foreground():raise Retryable('Roblox 창을 전면으로 전환하지 못했습니다.')

    def guard(self):
        if not self.interactive_desktop():raise DesktopUnavailable('화면 잠금/입력 데스크톱 대기')
        if getattr(self, "server_guard", None):
            self.server_guard()
        if not self.foreground():
            raise Retryable("게임이 전면에 없어 입력을 보류합니다.")

    def key(self, key, down):
        vk = {"left": 0x25, "right": 0x27, "space": 0x20, 'ctrl':0x11, 'enter':0x0D, 'escape':0x1B}.get(key, ord(key.upper()) if len(key) == 1 else 0)
        if not vk:
            raise ValueError("Unknown key")
        if down:
            self.guard()
        scan = self.u.MapVirtualKeyW(vk, 0)
        flags = 8 | (0 if down else 2) | (1 if key in ("left", "right") else 0)
        event = INPUT(1, INPUTUNION(key=KEYINPUT(0, scan, flags, 0, 0)))
        sent = self.u.SendInput(1, C.byref(event), C.sizeof(INPUT))
        if down and sent != 1:
            raise Retryable(f"키 입력이 전달되지 않았습니다: WinError {C.get_last_error()}")
        self.held.add(key) if down else self.held.discard(key)

    def movement(self, keys):
        for key in set(self.held) - keys:
            self.key(key, False)
        for key in keys - self.held:
            self.key(key, True)

    def release(self):
        for key in list(self.held):
            self.key(key, False)

    def aim(self, point, viewport):
        with physical_pixels(self.u):
            return self._aim_physical(point,viewport)

    def _aim_physical(self, point, viewport):
        self.guard()
        handle = self.foreground()
        rect, origin = W.RECT(), W.POINT(0, 0)
        if not self.u.GetClientRect(handle, C.byref(rect)) or not self.u.ClientToScreen(handle, C.byref(origin)):
            raise Retryable("게임 창 위치를 읽을 수 없습니다.")
        if rect.right<=0 or rect.bottom<=0:raise DesktopUnavailable('게임 창 크기 복구 대기',point,viewport)
        try:screen=client_to_screen(point,viewport,(origin.x,origin.y),(rect.right,rect.bottom))
        except ValueError as exc:raise DesktopUnavailable(str(exc),point,viewport) from exc
        left, top, width, height = (self.u.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        if width<=0 or height<=0:raise DesktopUnavailable('모니터 화면 크기 복구 대기',point,viewport)
        try:mx,my=normalized_mouse(screen,(left,top,width,height))
        except ValueError as exc:raise DesktopUnavailable(str(exc),point,viewport) from exc
        move = MOUSEINPUT(mx,my,
                          0, 0x8000 | 0x4000 | 0x0001, 0, 0)
        event = INPUT(0, INPUTUNION(mouse=move))
        if self.u.SendInput(1, C.byref(event), C.sizeof(INPUT)) != 1:
            raise Retryable("게임 창에 마우스 이동을 전달하지 못했습니다.")

    def click(self, point, viewport, valid=None, *, combat=False):
        with physical_pixels(self.u):
            return self._click_physical(point,viewport,valid,combat=combat)

    def scroll(self,point,viewport,steps):
        if type(steps) is not int or not -5<=steps<=5:raise ValueError('스크롤 범위 오류')
        self.aim(point,viewport);self.guard()
        event=INPUT(0,INPUTUNION(mouse=MOUSEINPUT(0,0,(steps*120)&0xffffffff,0x0800,0,0)))
        if self.u.SendInput(1,C.byref(event),C.sizeof(INPUT))!=1:raise Retryable('아이템 목록 스크롤 전달 실패')

    def drag(self,start,end,viewport,valid=lambda:True,check=lambda:None,button='left'):
        if button not in ('left','right'):raise ValueError('드래그 버튼 오류')
        down,up=(0x0002,0x0004) if button=='left' else (0x0008,0x0010)
        def send(flag):
            event=INPUT(0,INPUTUNION(mouse=MOUSEINPUT(0,0,0,flag,0,0)))
            if self.u.SendInput(1,C.byref(event),C.sizeof(INPUT))!=1:raise Retryable('드래그 입력 전달 실패')
        self.aim(start,viewport);check();self.guard()
        if not valid():raise Retryable('드래그 직전 대상이 바뀌었습니다.')
        holding=False;finished=False
        try:
            send(down);holding=True
            time.sleep(.06)
            previous=(0,0)
            mapping=self.input_point_snapshot(start,viewport) if button=='right' else None
            for i in range(1,17):
                check()
                if button=='right':
                    # Roblox locks/warps the pointer during camera orbit.
                    # Absolute screen points then fight that warp each frame.
                    self.guard()
                    if not mapping:raise Retryable('카메라 입력 화면 크기 미확인')
                    size=mapping['client_size']
                    offset=tuple(round((end[j]-start[j])*size[j]/viewport[j]*i/16) for j in range(2))
                    event=INPUT(0,INPUTUNION(mouse=MOUSEINPUT(offset[0]-previous[0],offset[1]-previous[1],0,1,0,0)))
                    if self.u.SendInput(1,C.byref(event),C.sizeof(INPUT))!=1:raise Retryable('카메라 상대 이동 전달 실패')
                    previous=offset
                else:
                    self.aim((start[0]+(end[0]-start[0])*i/16,start[1]+(end[1]-start[1])*i/16),viewport)
                time.sleep(.02)
            if button=='left':
                # Let the game update its 3D hover target at the final point.
                # Releasing immediately can select the previously crossed cell.
                for _ in range(10):check();time.sleep(.04)
            check()
            if not valid():raise Retryable('드래그 도중 대상이 바뀌었습니다.')
            finished=True
        finally:
            if holding:
                if not finished:
                    try:self.aim(start,viewport)
                    except Exception:pass
                send(up)

    def input_point_snapshot(self,point,viewport):
        """Read click mapping for diagnostics without sending an input."""
        if point is None:return {}
        with physical_pixels(self.u):
            handle=self.foreground();origin,rect,cursor=W.POINT(),W.RECT(),W.POINT()
            if not (handle and self.u.ClientToScreen(handle,C.byref(origin))
                    and self.u.GetClientRect(handle,C.byref(rect)) and self.u.GetCursorPos(C.byref(cursor))):return {}
            return dict(origin=(origin.x,origin.y),client_size=(rect.right,rect.bottom),
                        cursor=(cursor.x,cursor.y),mapped_point=client_to_screen(point,viewport,(origin.x,origin.y),(rect.right,rect.bottom)))

    def _click_physical(self, point, viewport, valid=None, *, combat=False):
        self.aim(point, viewport)
        time.sleep(0.016 if combat else self.click_delay_seconds)
        self.guard()
        if valid and not valid():
            return False
        handle = self.foreground()
        cursor, origin, rect = W.POINT(), W.POINT(), W.RECT()
        self.u.WindowFromPoint.argtypes = [W.POINT]
        self.u.WindowFromPoint.restype = W.HWND
        if not (handle and self.u.GetCursorPos(C.byref(cursor)) and
                self.u.ClientToScreen(handle, C.byref(origin)) and self.u.GetClientRect(handle, C.byref(rect))):
            return False
        owner = W.DWORD()
        self.u.GetWindowThreadProcessId(self.u.WindowFromPoint(cursor), C.byref(owner))
        if (owner.value != self.pid or abs(cursor.x-origin.x-point[0]*rect.right/viewport[0]) > 4
                or abs(cursor.y-origin.y-point[1]*rect.bottom/viewport[1]) > 4):
            return False
        return self._send_click(combat=combat)

    def _send_click(self,*,combat=False):
        def send(flags):
            event = INPUT(0, INPUTUNION(mouse=MOUSEINPUT(0, 0, 0, flags, 0, 0)))
            if self.u.SendInput(1, C.byref(event), C.sizeof(INPUT)) != 1:
                raise Retryable("마우스 입력을 전달하지 못했습니다.")
        if combat:
            send(2)
            try:time.sleep(.035)
            finally:send(4)
        else:
            # Queue a complete UI click together. A 70ms held button can span a
            # menu replacement and release on a newly displayed Back control.
            events=(INPUT*2)(INPUT(0,INPUTUNION(mouse=MOUSEINPUT(0,0,0,2,0,0))),
                             INPUT(0,INPUTUNION(mouse=MOUSEINPUT(0,0,0,4,0,0))))
            try:sent=self.u.SendInput(2,C.cast(events,C.POINTER(INPUT)),C.sizeof(INPUT))
            except Exception:
                send(4);raise
            if sent!=2:
                try:send(4)
                finally:raise Retryable('UI 클릭 입력이 완전히 전달되지 않아 중지했습니다.')
        return True
