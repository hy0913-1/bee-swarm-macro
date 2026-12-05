"""Separate viewing/control capabilities; guarded start/stop/reconnect and connection events."""
import argparse
import ctypes
from ctypes import wintypes
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import msvcrt
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

import kl_coordinates as coord
from kl_atomic import write_text
from kl_screen_view import ScreenCache, CaptureUnavailable, viewer_html
from bss_remote import RemoteControl,RemoteUnavailable
from bss_phone_ui import control_html
from bss_activity import read_activity

ROOT = Path(__file__).resolve().parent
LOCAL = Path(os.environ['LOCALAPPDATA'])/'BeeSwarmStatus'
SESSION = LOCAL/'phone-session.json'
STATE = LOCAL/'phone-state.json'
STOP = LOCAL/'phone.stop'
CLOUDFLARED = Path(os.environ.get('BSS_CLOUDFLARED',str(ROOT/'tools'/'cloudflared.exe')))
if not CLOUDFLARED.is_file() and not os.environ.get('BSS_CLOUDFLARED'):
    CLOUDFLARED = Path(os.environ['LOCALAPPDATA'])/'KingLegacyStatus'/'cloudflared.exe'


def identity(pid):
    with coord.Process(pid,writable=False) as proc:
        tree = coord.Character(proc)
        extra = coord.load_build_offsets(tree.build,leveling=True)
        import struct
        place = struct.unpack('<q',proc.read(tree.model+extra['DataModel']['PlaceId'],8))[0]
        if place != 1537690962:
            raise CaptureUnavailable('선택한 창이 벌떼 게임이 아닙니다.')
        players = tree.child_class(tree.model,'Players')
        player = proc.ptr(players+tree.off('Player','LocalPlayer'))
        created,exited,kernel,user = (wintypes.FILETIME() for _ in range(4))
        api = ctypes.WinDLL('kernel32',use_last_error=True)
        api.GetProcessTimes.argtypes = [wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
        if not api.GetProcessTimes(proc.handle,*[ctypes.byref(x) for x in (created,exited,kernel,user)]):
            raise CaptureUnavailable('게임 프로세스 식별을 확인하지 못했습니다.')
        return {'pid':pid,'account':tree.name(player),'created':(created.dwHighDateTime<<32)|created.dwLowDateTime}


def selection():
    data = json.loads(SESSION.read_text(encoding='utf-8'))
    actual = identity(data['pid'])
    if actual != data:
        raise CaptureUnavailable('등록한 계정 또는 게임 프로세스가 바뀌었습니다. PC에서 폰 보기를 다시 켜세요.')
    return data


def phone_info():
    try:
        data = json.loads(STATE.read_text(encoding='utf-8'))
        if time.time()-data['updated'] > 8:
            return None
        return data
    except (OSError,ValueError,KeyError):
        return None


def status_data():
    current = selection()
    data = {'account':current['account'],'running':False,'decision':{'reason':'매크로 정지 / 실행 대기'},'stale':True}
    try:
        saved = json.loads((ROOT/'artifacts/bss/status.json').read_text(encoding='utf-8'))
        if saved.get('account') == current['account'] and 0 <= time.time()-saved.get('observed_at',0) < 10:
            data.update(saved,stale=False)
    except (OSError,ValueError):
        pass
    attach_activity(data,current['account'])
    return data


def attach_activity(data,account):
    record=read_activity(ROOT/'artifacts/bss',account)
    data.update(inventory=record.get('inventory'),boss_stats=record.get('bosses',{}),
                boss_tracking_since=record.get('tracking_since'),commando=record.get('commando',{}),
                inventory_error=record.get('inventory_error',''))
    from bss_gear_catalog import catalog_view
    from bss_manual_gear import read_request
    owned=set(record.get('owned_equipment',[]))
    try:
        progress=json.loads((ROOT/'artifacts/bss/equipment_progress.json').read_text(encoding='utf-8'))
        owned.update(progress.get(account,{}).get('completed',{}))
        cfg=json.loads((ROOT/'bss_config.json').read_text(encoding='utf-8'))
        data['honey_reserve']=cfg.get('honey_reserve',100000)
    except (OSError,ValueError):pass
    data['gear_catalog']=catalog_view(data,data.get('inventory'),owned)
    rate=(data.get('efficiency') or {}).get('net_honey_per_hour')
    for item in data['gear_catalog']:
        item['honey_eta_seconds']=round(item['honey_missing']*3600/rate) if rate and rate>0 and item['honey_missing'] is not None else None
    request=read_request(ROOT/'artifacts/bss')
    data['equipment_request']=request if request.get('account')==account else {}
    from bss_item_actions import load as item_records,BUY,USE_SELF,USE_CELL
    data['item_actions']=item_records(ROOT/'artifacts/bss').get(account,{})
    data['item_hive']=record.get('item_hive',{})
    data['item_buy_catalog']=BUY;data['item_self_use']=USE_SELF;data['item_cell_use']=USE_CELL


def dashboard(data,base):
    title = escape(str(data.get('account','')))
    mode = '실행 중' if data.get('running') and not data.get('stale') else '정지 / 최근 실행 기록 없음'
    reason = escape(str(data.get('decision',{}).get('reason','')))
    stock = ''
    if not data.get('stale'):
        stock = f'<p>꿀 {data.get("honey",0):,.0f} · 꽃가루 {data.get("pollen",0):,.0f}/{data.get("capacity",0):,.0f}</p>'
    return f'''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="3"><title>벌떼 현황</title><style>body{{max-width:760px;margin:auto;padding:20px;background:#14211d;color:#f2f7df;font:17px/1.6 system-ui}}a{{display:inline-block;color:#d4f786;padding:12px;background:#294537;border-radius:8px}}</style><h1>벌떼 · {title}</h1><p>{mode}<br>{reason}</p>{stock}<a href="{escape(base)}/view">게임 화면 보기</a><p>보기 전용 · 게임 창 최소화/PC 잠금 시 캡처 제한</p></html>'''.encode('utf-8')


class Handler(BaseHTTPRequestHandler):
    def respond(self,body,code=200,kind='application/json; charset=utf-8',sampled=None):
        self.send_response(code)
        for name,value in {'Content-Type':kind,'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
                           'X-Robots-Tag':'noindex, nofollow','X-Content-Type-Options':'nosniff',
                           'Content-Security-Policy':"default-src 'none'; img-src 'self' blob:; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"}.items():
            self.send_header(name,value)
        if sampled is not None:self.send_header('X-Captured-At',str(sampled))
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass

    def json_response(self,data,code=200):
        self.respond(json.dumps(data,ensure_ascii=False).encode('utf-8'),code)

    def do_POST(self):
        expected=self.server.control_path+'/action'
        if not secrets.compare_digest(urlsplit(self.path).path.encode(),expected.encode()):
            self.send_error(404);return
        origins={self.server.local_origin}
        if self.server.public_origin:origins.add(self.server.public_origin)
        hosts={urlsplit(origin).netloc for origin in origins}
        if self.headers.get('Origin') not in origins or self.headers.get('Host') not in hosts:
            self.json_response({'ok':False,'error':'이 조작 화면에서만 요청할 수 있습니다.'},403);return
        token=self.headers.get('X-BSS-CSRF','')
        if not secrets.compare_digest(token.encode(),self.server.csrf.encode()):
            self.json_response({'ok':False,'error':'조작 화면을 새로 열어주세요.'},403);return
        if self.headers.get_content_type()!='application/json':
            self.json_response({'ok':False,'error':'요청 형식이 올바르지 않습니다.'},415);return
        try:length=int(self.headers.get('Content-Length','0'))
        except ValueError:length=0
        if not 1<=length<=1024:
            self.json_response({'ok':False,'error':'요청 크기가 올바르지 않습니다.'},413);return
        try:
            data=json.loads(self.rfile.read(length))
            standard=isinstance(data,dict) and set(data)=={'action'} and data['action'] in ('start','stop','reconnect')
            equipment=(isinstance(data,dict) and set(data)=={'action','item','quote'} and data['action']=='equipment'
                       and isinstance(data['item'],str) and isinstance(data['quote'],str))
            items=(isinstance(data,dict) and set(data)=={'action','operation','item','target'} and data['action']=='items'
                   and data['operation'] in ('buy','use','expansion','cancel_expansion') and isinstance(data['item'],str)
                   and (data['target'] is None or isinstance(data['target'],dict) and set(data['target'])=={'key','id','type','locked','gifted'}
                        and all(isinstance(data['target'][k],str) for k in ('key','type')) and type(data['target']['id']) is int
                        and all(type(data['target'][k]) is bool for k in ('locked','gifted'))))
            if not standard and not equipment and not items:raise ValueError('지원하지 않는 요청 형식입니다.')
        except (ValueError,TypeError,UnicodeError) as exc:
            self.json_response({'ok':False,'error':str(exc)},400);return
        try:
            result=(self.server.control.items(data['operation'],data['item'],data['target']) if items else
                    self.server.control.equipment(data['item'],data['quote']) if equipment else self.server.control.action(data['action']))
            self.json_response(result)
        except RemoteUnavailable as exc:self.json_response({'ok':False,'error':str(exc)},409)
        except Exception as exc:self.json_response({'ok':False,'error':str(exc)},503)

    def do_GET(self):
        path = urlsplit(self.path).path
        base = self.server.access_path
        routes = {base:'status',base+'/view':'view',base+'/frame.jpg':'frame',base+'/health':'health',
                  self.server.control_path:'control',self.server.control_path+'/status':'control_status',
                  self.server.control_path+'/diagnostic.json':'diagnostic',
                  self.server.control_path+'/diagnostic.jpg':'diagnostic_image'}
        route = next((v for k,v in routes.items() if secrets.compare_digest(path.encode(),k.encode())),None)
        if route is None:
            self.send_error(404)
            return
        code,kind,sampled = 200,'text/html; charset=utf-8',None
        try:
            if route == 'health':
                body,kind = b'bss-view-ok','text/plain'
            elif route in ('diagnostic','diagnostic_image'):
                current=selection();saved=json.loads((ROOT/'artifacts/bss/status.json').read_text(encoding='utf8'))
                name=(saved.get('last_diagnostic') or {}).get('file','')
                if saved.get('account')!=current['account'] or Path(name).name!=name or not name.endswith('.json'):
                    self.send_error(404);return
                payload=json.loads((ROOT/'artifacts/bss/diagnostics'/name).read_text(encoding='utf8'))
                if payload.get('account')!=current['account']:self.send_error(404);return
                if route=='diagnostic_image':
                    image_name=payload.get('screenshot','')
                    if image_name!=Path(name).with_suffix('.jpg').name:self.send_error(404);return
                    body=(ROOT/'artifacts/bss/diagnostics'/image_name).read_bytes();kind='image/jpeg'
                else:body=json.dumps(payload,ensure_ascii=False,indent=2).encode('utf8');kind='application/json; charset=utf-8'
            elif route=='control':
                body=control_html(self.server.control_path,base,self.server.csrf)
            elif route=='control_status':
                control=self.server.control.status()
                try:data=status_data()
                except Exception:
                    data={'account':control.get('account',''),'stale':True,'running':False}
                    attach_activity(data,data['account'])
                data['control']=control
                try:
                    records=json.loads((ROOT/'artifacts/bss/repeat_quests.json').read_text(encoding='utf-8'))
                    data['brown']=records.get(control.get('account',''),{}).get('Brown Bear',{})
                except (OSError,ValueError):data['brown']={}
                body=json.dumps(data,ensure_ascii=False).encode('utf-8');kind='application/json; charset=utf-8'
            elif route == 'view':
                body = viewer_html().replace(b'King Legacy','벌떼'.encode()).replace('사냥 현황'.encode(),'벌떼 현황'.encode())
            elif route == 'status':
                body = dashboard(status_data(),base)
            else:
                selected = selection()
                key = selected['pid'],selected['created'],selected['account']
                with self.server.capture_lock:
                    if self.server.capture_key != key:
                        self.server.capture = ScreenCache(pid=selected['pid'])
                        self.server.capture_key = key
                    body,sampled = self.server.capture.get()
                    if selection() != selected:
                        raise CaptureUnavailable('캡처 중 계정이 바뀌었습니다.')
                kind = 'image/jpeg'
        except Exception as exc:
            body,code,kind = ('화면 확인 대기 · '+str(exc)).encode('utf-8'),503,'text/plain; charset=utf-8'
        self.respond(body,code,kind,sampled)

    def log_message(self,*args):
        pass


def make_server():
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.access_path = '/'+secrets.token_urlsafe(32)
    server.control_path='/control/'+secrets.token_urlsafe(32)
    server.csrf=secrets.token_urlsafe(32)
    server.local_origin=f'http://127.0.0.1:{server.server_port}'
    server.public_origin=None
    server.control=RemoteControl(lambda:selection(),stored_selection=lambda:json.loads(SESSION.read_text(encoding='utf-8')))
    server.capture_lock = threading.Lock()
    server.capture_key,server.capture = None,None
    return server


def monitor_connection(control,stop,interval=5):
    """Read-only observation also runs when the phone page is closed."""
    while not stop.is_set():
        try:control.status()
        except Exception:pass
        stop.wait(interval)


def serve():
    LOCAL.mkdir(parents=True,exist_ok=True)
    with (LOCAL/'phone.lock').open('a+b') as lock:
        if lock.tell() == 0:
            lock.write(b'0');lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            return
        if not CLOUDFLARED.is_file():
            raise RuntimeError('폰 보기 도구가 없습니다. tools/cloudflared.exe를 준비하세요. 자동 다운로드하지 않습니다.')
        STOP.unlink(missing_ok=True)
        server = make_server()
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        monitor_stop=threading.Event()
        monitor=threading.Thread(target=monitor_connection,args=(server.control,monitor_stop),daemon=True)
        monitor.start()
        tunnel,stream = None,None
        public_url,ready = None,False
        public_origin=None
        next_start = next_probe = 0
        try:
            while not STOP.exists():
                now = time.monotonic()
                if (tunnel is None or tunnel.poll() is not None) and now >= next_start:
                    public_url,ready = None,False
                    public_origin=None
                    server.public_origin=None
                    if stream:
                        stream.close()
                    stream = (LOCAL/'phone-tunnel.log').open('wb')
                    tunnel = subprocess.Popen([str(CLOUDFLARED),'tunnel','--url',f'http://127.0.0.1:{server.server_port}',
                                               '--no-autoupdate','--protocol','http2'],cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT,
                                               creationflags=subprocess.CREATE_NO_WINDOW)
                    next_start = now+5
                if tunnel and tunnel.poll() is None:
                    text = (LOCAL/'phone-tunnel.log').read_text(encoding='utf-8',errors='replace')
                    hosts = re.findall(r'https://([a-z0-9-]+)\.trycloudflare\.com',text)
                    hosts = [x for x in hosts if x != 'api']
                    if hosts:
                        url = f'https://{hosts[-1]}.trycloudflare.com{server.access_path}'
                        if url != public_url:
                            public_url,ready,next_probe = url,False,0
                            public_origin=f'https://{hosts[-1]}.trycloudflare.com'
                            server.public_origin=public_origin
                    if public_url and now >= next_probe:
                        try:
                            with urlopen(public_url+'/health',timeout=4) as response:
                                ready = response.status == 200 and response.read(32) == b'bss-view-ok'
                        except OSError:
                            ready = False
                        next_probe = now+(20 if ready else 3)
                write_text(STATE,json.dumps({'updated':time.time(),'ready':ready,'url':public_url+'/view' if public_url else None,
                                            'control_url':public_origin+server.control_path if public_origin else None,
                                            'origin':f'http://127.0.0.1:{server.server_port}{server.access_path}',
                                            'supervisor':os.getpid(),'tunnel_pid':tunnel.pid if tunnel else None}))
                if public_url and ready:
                    write_text(LOCAL/'phone-url.txt',public_url+'/view',encoding='ascii')
                    write_text(LOCAL/'phone-control-url.txt',public_origin+server.control_path,encoding='ascii')
                time.sleep(.5)
        finally:
            monitor_stop.set();monitor.join(timeout=3.5)
            if tunnel and tunnel.poll() is None:
                tunnel.terminate()
                try:tunnel.wait(timeout=5)
                except subprocess.TimeoutExpired:tunnel.kill();tunnel.wait()
            if stream:stream.close()
            server.shutdown();server.server_close()
            write_text(STATE,json.dumps({'updated':time.time(),'ready':False,'url':None}))


def start(pid=None):
    if not CLOUDFLARED.is_file():
        raise RuntimeError('폰 보기 도구가 없습니다. tools/cloudflared.exe를 준비하세요. 게임 매크로는 별도로 사용할 수 있습니다.')
    LOCAL.mkdir(parents=True,exist_ok=True)
    write_text(SESSION,json.dumps(identity(pid or coord.find_pid()),ensure_ascii=False))
    with (LOCAL/'phone-supervisor.log').open('ab') as output:
        subprocess.Popen([sys.executable,'-u','-X','utf8',str(Path(__file__).resolve())],cwd=ROOT,
                         stdout=output,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--start',action='store_true')
    parser.add_argument('--stop',action='store_true')
    parser.add_argument('--show-url',action='store_true')
    parser.add_argument('--show-control-url',action='store_true')
    parser.add_argument('--pid',type=int)
    args = parser.parse_args()
    LOCAL.mkdir(parents=True,exist_ok=True)
    if args.start:
        start(args.pid)
        print('폰 보기 연결 중 · 게임 입력이나 매크로 시작 없이 화면만 공유합니다.')
    elif args.stop:
        STOP.touch()
        print('폰 보기 종료 요청 · 게임 매크로는 그대로 유지됩니다.')
    elif args.show_url or args.show_control_url:
        for _ in range(60):
            info = phone_info()
            key='control_url' if args.show_control_url else 'url'
            if info and info.get('ready') and info.get(key):
                print(info[key])
                break
            time.sleep(.5)
        else:
            print('연결 준비 중 · 실행창에서 최신 주소를 확인하세요.')
    else:
        from bss_install_lock import InstallationLock
        with InstallationLock(ROOT):serve()
