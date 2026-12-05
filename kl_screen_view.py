"""On-demand Roblox-window JPEG capture. Never captures the whole desktop."""
import ctypes as C
from ctypes import wintypes as W
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import threading
import time

import kl_coordinates as coord


class CaptureUnavailable(RuntimeError):
    pass


def capture_window(pid=None):
    from PIL import ImageGrab, ImageStat

    pid = coord.find_pid() if pid is None else pid
    if type(pid) is not int or pid<=0:raise CaptureUnavailable('게임 창 선택이 올바르지 않습니다.')
    with coord.Process(pid) as process:
        if process.path().name.casefold()!='robloxplayerbeta.exe':raise CaptureUnavailable('Roblox 게임 창만 볼 수 있습니다.')
    user = C.WinDLL('user32', use_last_error=True)
    user.SetProcessDPIAware()
    user.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
    user.IsWindowVisible.argtypes = [W.HWND]
    user.IsIconic.argtypes = [W.HWND]
    user.GetClientRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
    callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    user.EnumWindows.argtypes = [callback_type, W.LPARAM]
    windows = []

    @callback_type
    def visit(handle, _):
        owner, rect = W.DWORD(), W.RECT()
        user.GetWindowThreadProcessId(handle, C.byref(owner))
        if (owner.value == pid and user.IsWindowVisible(handle)
                and user.GetClientRect(handle, C.byref(rect))
                and rect.right >= 320 and rect.bottom >= 200):
            windows.append(handle)
        return True

    user.EnumWindows(visit, 0)
    if len(windows) != 1:
        raise CaptureUnavailable('Roblox 창을 하나로 확인할 수 없습니다.')
    handle = windows[0]
    if user.IsIconic(handle):
        raise CaptureUnavailable('Roblox 창이 최소화되어 있습니다.')
    # HWND capture is essential: no desktop/bounding-box fallback is permitted.
    image = ImageGrab.grab(window=int(handle))
    owner = W.DWORD()
    user.GetWindowThreadProcessId(handle, C.byref(owner))
    if owner.value != pid or user.IsIconic(handle):
        raise CaptureUnavailable('캡처 중 Roblox 창 상태가 바뀌었습니다.')
    if image.width < 320 or image.height < 200:
        raise CaptureUnavailable('Roblox 화면 크기를 확인할 수 없습니다.')
    image.thumbnail((1280, 720))
    image = image.convert('RGB')
    stats = ImageStat.Stat(image.resize((64, 36)))
    if max(stats.mean) < 3 and max(stats.var) < 2:
        raise CaptureUnavailable('화면이 검게 캡처됩니다. PC 잠금·게임 창 상태를 확인하세요.')
    output = BytesIO()
    image.save(output, format='JPEG', quality=70, optimize=True)
    return output.getvalue()


class ScreenCache:
    def __init__(self, interval=1.0, runner=subprocess.run, pid=None):
        self.interval, self.runner = interval, runner
        self.pid=pid
        self.lock = threading.Lock()
        self.data = None
        self.sampled = self.finished = 0.
        self.error = None

    def get(self):
        with self.lock:
            if time.monotonic()-self.finished < self.interval:
                if self.error:
                    raise CaptureUnavailable(self.error)
                if self.data is not None:
                    return self.data, self.sampled
            try:
                command=[sys.executable,'-X','utf8',str(Path(__file__).resolve()),'--capture']
                if self.pid is not None:command.extend(['--pid',str(self.pid)])
                result = self.runner(
                    command,
                    capture_output=True, timeout=4,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
                if result.returncode:
                    message = result.stderr.decode('utf-8', errors='replace').strip()
                    if not message.startswith('KL_SCREEN_ERROR:'):
                        message = 'Roblox 화면을 캡처하지 못했습니다.'
                    else:
                        message = message.removeprefix('KL_SCREEN_ERROR:')[:150]
                    raise CaptureUnavailable(message)
                if not result.stdout.startswith(b'\xff\xd8') or len(result.stdout) > 2_000_000:
                    raise CaptureUnavailable('화면 데이터가 올바르지 않습니다.')
                self.data, self.sampled, self.error = result.stdout, time.time(), None
                return self.data, self.sampled
            except subprocess.TimeoutExpired:
                self.data, self.error = None, '화면 캡처가 지연됩니다. 잠시 후 다시 시도합니다.'
                raise CaptureUnavailable(self.error) from None
            except CaptureUnavailable as exc:
                self.data, self.error = None, str(exc)
                raise
            except OSError:
                self.data, self.error = None, '화면 캡처 프로그램을 시작하지 못했습니다.'
                raise CaptureUnavailable(self.error) from None
            finally:
                self.finished = time.monotonic()


def viewer_html():
    return r'''<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>King Legacy 화면 보기</title><style>
*{box-sizing:border-box}body{margin:0;background:#101b20;color:#edf6f1;font:16px/1.5 system-ui,sans-serif}
header,footer{padding:14px 18px}header{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
h1{font-size:19px;margin:0 auto 0 0}a{color:#9fe8cd}button{background:#23443e;color:#effff7;border:1px solid #46756a;border-radius:8px;padding:9px 12px;font:inherit}
#stage{background:#050b0d;display:flex;align-items:center;justify-content:center;min-height:42vh;position:relative}
#screen{display:block;width:100%;height:auto;max-height:85vh;object-fit:contain}#screen[hidden]{display:none}
#stage:fullscreen{height:100vh}#message{padding:24px;text-align:center;color:#ffcf99}footer{color:#b9cdc6;font-size:14px}#state{color:#a5ead2}
</style><header><h1>King Legacy 화면 보기</h1><a id="back">사냥 현황</a><button id="pause">화면 일시정지</button><button id="full">크게 보기</button></header>
<div id="stage"><img id="screen" hidden alt="현재 Roblox 게임 화면"><div id="message">게임 화면을 불러오는 중…</div></div>
<footer><div id="state">연결 중</div>약 1~2초 간격으로 갱신되는 보기 전용 화면입니다. PC 조작 입력은 보내지 않습니다.<br>페이지를 닫거나 다른 탭으로 이동하면 갱신을 멈춥니다. 게임 창 최소화·PC 잠금 시에는 화면이 나오지 않을 수 있습니다.</footer>
<script>
const image=document.getElementById('screen'),message=document.getElementById('message'),state=document.getElementById('state'),button=document.getElementById('pause');
const base=location.pathname.replace(/\/view$/,'');document.getElementById('back').href=base;
let paused=false,busy=false,timer=null,objectURL=null;
function schedule(){clearTimeout(timer);if(!paused&&!document.hidden)timer=setTimeout(tick,1000);}
async function tick(){
 if(paused||document.hidden||busy)return;busy=true;
 const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),6500);
 try{
  const response=await fetch(base+'/frame.jpg?t='+Date.now(),{cache:'no-store',signal:controller.signal});
  if(!response.ok)throw new Error((await response.text()).slice(0,150));
  const blob=await response.blob();if(paused||document.hidden)return;
  const previous=objectURL;objectURL=URL.createObjectURL(blob);image.src=objectURL;
  if(previous)URL.revokeObjectURL(previous);image.hidden=false;message.hidden=true;
  const captured=Number(response.headers.get('X-Captured-At'))*1000;
  state.textContent='화면 갱신 '+new Date(captured||Date.now()).toLocaleTimeString();
 }catch(error){
  if(!paused&&!document.hidden){image.hidden=true;message.hidden=false;message.textContent=error.name==='AbortError'?'연결이 지연됩니다. 다시 시도하는 중…':error.message;state.textContent='새 화면 확인 대기';}
 }finally{clearTimeout(timeout);busy=false;schedule();}
}
button.onclick=()=>{paused=!paused;button.textContent=paused?'화면 다시 보기':'화면 일시정지';if(paused){clearTimeout(timer);state.textContent='화면 갱신 일시정지';}else tick();};
document.addEventListener('visibilitychange',()=>{clearTimeout(timer);if(!document.hidden&&!paused)tick();});
document.getElementById('full').onclick=()=>{const stage=document.getElementById('stage');if(stage.requestFullscreen)stage.requestFullscreen().catch(()=>{});};
tick();</script></html>'''.encode('utf-8')


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--capture',action='store_true');parser.add_argument('--pid',type=int)
    args=parser.parse_args()
    if not args.capture:
        raise SystemExit('Run kl_mobile_status.py to use the phone viewer.')
    try:
        sys.stdout.buffer.write(capture_window(args.pid))
    except Exception as exc:
        message = str(exc) if isinstance(exc, (CaptureUnavailable, coord.CoordinateError)) else 'Roblox 화면을 캡처하지 못했습니다.'
        print('KL_SCREEN_ERROR:'+message, file=sys.stderr)
        raise SystemExit(1)
