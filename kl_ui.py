"""Resolution-independent UI geometry; no input or process memory access."""
from contextlib import contextmanager
import ctypes as C
import math


@contextmanager
def physical_pixels(user32):
    """Use one physical coordinate space on this worker, then restore it."""
    setter=getattr(user32,'SetThreadDpiAwarenessContext',None)
    previous=None
    if setter is not None:
        setter.argtypes=[C.c_void_p];setter.restype=C.c_void_p
        previous=setter(C.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    try:yield
    finally:
        if previous:setter(previous)


def client_to_screen(point,viewport,origin,client_size):
    values=(*point,*viewport,*origin,*client_size)
    if len(values)!=8 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in values):
        raise ValueError('화면 좌표 값을 확인할 수 없습니다.')
    x,y=point;vw,vh=viewport;cw,ch=client_size
    if min(vw,vh,cw,ch)<=0 or not (0<=x<vw and 0<=y<vh):raise ValueError('클릭 지점이 게임 화면 밖입니다.')
    return origin[0]+x*cw/vw,origin[1]+y*ch/vh


def normalized_mouse(point,desktop):
    left,top,width,height=desktop
    if width<=1 or height<=1:raise ValueError('모니터 영역을 확인할 수 없습니다.')
    if not (left<=point[0]<left+width and top<=point[1]<top+height):raise ValueError('클릭 지점이 모니터 밖입니다.')
    return tuple(max(0,min(65535,round(value))) for value in
                 ((point[0]-left)*65535/(width-1),(point[1]-top)*65535/(height-1)))


def dialogue_advance_point(panel,preferred,buttons,viewport):
    """Advance text without ever hitting a visible choice/Abandon button."""
    x,y,w,h=panel;vw,vh=viewport
    left,top=max(0,x),max(0,y);right,bottom=min(vw,x+w),min(vh,y+h)
    if right-left<12 or bottom-top<12:return None
    def safe(point):
        px,py=point
        return (left+3<px<right-3 and top+3<py<bottom-3 and
                not any(bx-5<=px<=bx+bw+5 and by-5<=py<=by+bh+5 for bx,by,bw,bh in buttons))
    candidates=list(preferred)
    candidates.extend((left+(right-left)*fx,top+(bottom-top)*fy)
                      for fy in (.35,.5,.2,.65,.8) for fx in (.5,.3,.7))
    return next((point for point in candidates if safe(point)),None)


def dialogue_choice_point(target,preferred,other_buttons,viewport):
    """Choose inside the requested row while excluding overlapping Back rows."""
    return dialogue_advance_point(target,[preferred],other_buttons,viewport)
