"""Bounded recovery from a confirmed connection loss, never random matchmaking.

The supervisor stays inside the macro's existing single-instance mutex. Ordinary
logic errors, manual stops, bans/kicks and unknown sessions are not retried.
"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlencode,urlsplit,parse_qs
import uuid

from kl_atomic import write_text
from bss_connection import connection_event


class Disconnected(RuntimeError):
    pass


class ReconnectRequested(Disconnected):
    pass


def disconnect_kind(text):
    """Only known network/idle failures are eligible, not every ErrorPrompt."""
    codes=re.findall(r'(?:error\s*code|오류\s*코드)\s*[:：]?\s*(\d+)',text,re.I)
    if codes:return 'retry' if int(codes[-1]) in (17,256,260,266,277,278,279,529) else 'blocked'
    if re.search(r'kick|ban|same account|다른.*기기|추방|차단',text,re.I):return 'blocked'
    return 'retry' if re.search(r'connection.*lost|lost.*connection|internet connection|연결.*끊|인터넷.*연결',text,re.I) else 'blocked'


def manual_account_conflict(text):
    """273 permits an explicit device takeover; never make it an automatic retry."""
    codes=re.findall(r'(?:error\s*code|오류\s*코드)\s*[:：]?\s*(\d+)',text,re.I)
    return bool(codes and int(codes[-1])==273)


def join_uri(settings):
    if not settings.get('private_server_only') or not settings.get('account'):
        raise ValueError('계정과 브섭 전용 설정이 필요합니다.')
    job=settings.get('private_server_job_id','')
    if str(uuid.UUID(job))!=job.lower():raise ValueError('등록된 브섭 번호가 맞지 않습니다.')
    invite=settings.get('private_server_url','')
    if invite:
        link=urlsplit(invite);query=parse_qs(link.query)
        code=query.get('code',[''])[0]
        if (link.scheme!='https' or link.netloc not in ('www.roblox.com','roblox.com') or
                link.path not in ('/share','/share-links') or query.get('type')!=['Server'] or
                not re.fullmatch(r'[A-Fa-f0-9]{32}',code)):
            raise ValueError('저장된 Roblox 브섭 초대 링크를 확인해주세요.')
        # Use Roblox's own share-link route to obtain normal private-server
        # entry permission. The account and pinned job checks still follow.
        return 'roblox://navigation/share_links?'+urlencode({'code':code,'type':'Server'})
    # https://create.roblox.com/docs/production/promotion/deeplinks
    return 'roblox://'+urlencode({'placeId':1537690962,'gameInstanceId':job})


def process_alive(pid):
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    api.OpenProcess.restype=wintypes.HANDLE
    api.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
    api.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=api.OpenProcess(0x1000,False,pid)
    if not handle:return ctypes.get_last_error()!=87 # Access denial is NOT proof of exit.
    try:
        code=wintypes.DWORD()
        return not api.GetExitCodeProcess(handle,ctypes.byref(code)) or code.value==259
    finally:api.CloseHandle(handle)


def connection_lost(pid,exc):
    if isinstance(exc,Disconnected):return True
    if not process_alive(pid):return True
    from bss_reader import Reader
    try:
        reader=Reader(pid)
        try:notice=reader.disconnection()
        finally:reader.close()
        return bool(notice and disconnect_kind(notice)=='retry')
    except Exception:return False # An unreadable/unknown build is not a network failure.


class Reconnector:
    def __init__(self,settings,data,notify,check,sleep=time.sleep,clock=time.monotonic,
                 launch=None,probe=None,find=None,rebind=None):
        self.settings,self.data,self.notify,self.check=settings,Path(data),notify,check
        self.sleep,self.clock=sleep,clock
        self.launch=launch or os.startfile
        self.probe=probe or self.read_candidate
        if find is None:
            import kl_coordinates as coord
            find=coord.find_pid
        self.find=find
        self.rebind=rebind or self.bind_phone
        self.attempts=[]
        self.manual_requested=False

    def bind_phone(self,pid):
        from bss_phone import SESSION,identity
        try:selected=json.loads(SESSION.read_text(encoding='utf-8'))
        except (OSError,ValueError):return
        if selected.get('account')==self.settings['account']:
            current=identity(pid)
            if current['account']!=self.settings['account']:raise RecoveryBlocked('폰 화면 계정이 달라 연결을 중지했습니다.')
            write_text(SESSION,json.dumps(current,ensure_ascii=False))

    def publish(self,phase,message,attempt=0):
        self.data.mkdir(parents=True,exist_ok=True)
        write_text(self.data/'reconnect.json',json.dumps({'account':self.settings['account'],
            'updated':time.time(),'phase':phase,'message':message,'attempt':attempt,'max_attempts':5},ensure_ascii=False,indent=2))
        self.notify(message)
        if phase in ('joining','connected','blocked','failed'):
            kind={'joining':'reconnect_attempt','connected':'reconnected','blocked':'reconnect_blocked','failed':'reconnect_failed'}[phase]
            connection_event(self.data,self.settings,kind,message,attempt=attempt,max_attempts=5)
            if phase=='connected':connection_event(self.data,self.settings,'connected',message,source='connection',state='connected')

    def wait(self,seconds):
        until=self.clock()+seconds
        while self.clock()<until:
            self.check();self.sleep(min(.25,until-self.clock()))
        self.check()

    def read_candidate(self,pid):
        from bss_session import read_session
        from bss_reader import Reader
        current=read_session(pid)
        if current['account']!=self.settings['account'] or current['job_id']!=self.settings['private_server_job_id']:
            return current
        reader=Reader(pid)
        try:
            if notice:=reader.disconnection():
                if disconnect_kind(notice)=='blocked' and not (self.manual_requested and manual_account_conflict(notice)):
                    raise RecoveryBlocked('로그인·계정·게임 제한 확인이 필요합니다. '+notice)
                raise RuntimeError('접속 끊김 창이 남아 있습니다.')
            if reader.health()<=0:raise RuntimeError('캐릭터 로딩 중입니다.')
            reader.tree.resolve()
        finally:reader.close()
        return current

    def recover(self,manual=False):
        self.manual_requested=manual
        uri=join_uri(self.settings)
        for delay in (5,30,60,120,240):
            self.check()
            self.attempts=[t for t in self.attempts if self.clock()-t<1800]
            if len(self.attempts)>=5:break
            attempt=len(self.attempts)+1
            self.publish('waiting',f'접속 끊김 · {delay}초 후 등록 브섭 복귀 {attempt}/5',attempt)
            self.wait(delay);self.check()
            self.attempts.append(self.clock())
            try:self.launch(uri)
            except OSError:
                self.publish('waiting','Roblox 실행 실패 · 로그인/설치 상태 확인 필요',attempt)
                continue
            self.publish('joining',f'등록 브섭 접속 중 · 계정·서버 확인 {attempt}/5',attempt)
            deadline=self.clock()+90;previous=None;stable=0
            while self.clock()<deadline:
                self.check()
                try:
                    current=self.probe(self.find())
                    if current['account']!=self.settings['account']:
                        self.publish('blocked','계정이 달라 자동 복귀를 중지했습니다.',attempt)
                        raise RecoveryBlocked('현재 계정을 직접 확인해주세요.')
                    if current['job_id']!=self.settings['private_server_job_id']:
                        self.publish('blocked','등록 브섭과 다른 서버라 자동 입력을 차단했습니다.',attempt)
                        raise RecoveryBlocked('브섭 세션이 바뀌었습니다. 현재 서버를 직접 확인·등록해주세요.')
                    stable=stable+1 if current==previous else 1;previous=dict(current)
                    if stable>=3:
                        self.check()
                        self.rebind(current['pid'])
                        self.publish('connected','등록 계정·브섭 복귀 확인 · 벌집 확인 후 채집 재개',attempt)
                        return current['pid']
                except RecoveryBlocked as exc:
                    self.publish('blocked',str(exc),attempt);raise
                except Exception:stable=0;previous=None
                self.wait(1)
        self.publish('failed','자동 복귀 5회 실패 · 로그인·업데이트·브섭 상태를 직접 확인해주세요.',5)
        raise RecoveryBlocked('브섭 복귀를 확인하지 못해 자동 입력 없이 중지했습니다.')


class RecoveryBlocked(RuntimeError):
    pass


def run_supervised(pid,settings,data,notify,make_runner,check,*,lost=connection_lost,reconnector=None,stop_type=(),force_reconnect=False):
    from bss_resilience import RecoveryBudget
    from kl_coordinates import MemoryReadError
    reconnect=reconnector or Reconnector(settings,data,notify,check)
    resumed=False;startup_budget=RecoveryBudget()
    if force_reconnect:
        check()
        try:pid=reconnect.recover(manual=True);resumed=True
        except Exception as exc:
            connection_event(data,settings,'manual_stop' if isinstance(exc,stop_type) else 'reconnect_failed',str(exc))
            raise
    while True:
        check();runner=None
        try:
            runner=make_runner(pid,settings,notify)
            runner.run(reconnected=resumed)
            return
        except Exception as exc:
            if isinstance(exc,stop_type):
                connection_event(data,settings,'manual_stop',str(exc));raise
            check() # Manual stops win even when a connection failure races them.
            if runner is None and settings.get('auto_recover_enabled') and isinstance(exc,MemoryReadError) and exc.transient:
                plan=startup_budget.plan(exc,None,time.monotonic())
                if plan is not None:
                    notify(f'시작 중 일시적 메모리 읽기 실패 · 새 연결 재확인 {plan.attempt}/3')
                    reconnect.wait(plan.delay);continue
            requested=isinstance(exc,ReconnectRequested)
            if not requested and (not settings.get('auto_reconnect_enabled') or not lost(pid,exc)):
                connection_event(data,settings,'macro_error',str(exc));raise
            if not requested:connection_event(data,settings,'disconnected',str(exc),source='connection',state='disconnected')
            pid=reconnect.recover(manual=True) if requested else reconnect.recover();resumed=True
