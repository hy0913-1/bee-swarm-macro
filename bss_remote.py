"""Fixed start/stop/reconnect operations; no shell commands or remote configuration."""
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from kl_atomic import write_text
from bss_connection import ConnectionHistory,probe_connection,connection_event

ROOT=Path(__file__).resolve().parent


class RemoteUnavailable(RuntimeError):
    pass


def macro_running():
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenMutexW.argtypes=[ctypes.c_ulong,ctypes.c_int,ctypes.c_wchar_p]
    kernel.OpenMutexW.restype=ctypes.c_void_p
    kernel.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=kernel.OpenMutexW(0x100000,False,'Local\\BssProgressionMacro')
    if not handle:return False
    kernel.CloseHandle(handle)
    return True


class RemoteControl:
    def __init__(self,selection,root=ROOT,running=macro_running,spawn=subprocess.Popen,session=None,stored_selection=None,connection_probe=None):
        self.selection,self.root,self.running,self.spawn=selection,Path(root),running,spawn
        if session is None:
            from bss_session import read_session
            session=read_session
        self.session=session
        self.stored_selection=stored_selection or selection
        self.connection_probe=connection_probe or probe_connection
        self.lock=threading.RLock()
        self.process=None
        self.desired=None
        self.reconnect_requested_at=0
        self.message='PC에서 등록한 계정·브섭으로 시작할 수 있습니다.'

    @property
    def stop_file(self):return self.root/'artifacts'/'bss'/'STOP'

    def checked_selection(self):
        selected=self.selection()
        config=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
        current=self.session(selected['pid'])
        if self.selection()!=selected:
            raise RemoteUnavailable('확인 중 계정이나 게임이 바뀌었습니다. PC에서 폰 연결을 다시 켜주세요.')
        if selected['account']!=config.get('account') or current['account']!=selected['account']:
            raise RemoteUnavailable('등록 계정과 현재 계정이 다릅니다. PC에서 계정과 브섭을 확인해주세요.')
        if current['pid']!=selected['pid'] or not config.get('private_server_job_id') or current['job_id']!=config['private_server_job_id']:
            raise RemoteUnavailable('현재 서버가 등록된 브섭과 다릅니다. PC에서 브섭을 등록해주세요.')
        return selected

    def pending(self):return self.process is not None and self.process.poll() is None

    @property
    def request_file(self):return self.stop_file.with_name('RECONNECT_REQUEST.json')

    def connection_info(self,error=''):
        cfg=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
        history=ConnectionHistory(self.stop_file.parent,cfg.get('account',''))
        reconnect_error='';valid=False
        try:
            from bss_reconnect import join_uri
            join_uri(cfg)
            stored=self.stored_selection()
            if stored['account']!=cfg.get('account'):raise RemoteUnavailable('등록 계정과 폰 연결 계정이 다릅니다.')
            observed=self.connection_probe(stored['pid'])
            valid=bool((observed.get('retryable') or observed.get('manual_retryable')) and (observed.get('state')!='connected' or not error))
            if ((observed.get('account') and observed['account']!=cfg.get('account')) or
                    (observed.get('job_id') and observed['job_id']!=cfg.get('private_server_job_id'))):
                valid=False;reconnect_error='현재 게임의 계정·서버가 등록 정보와 달라 재접속을 차단했습니다.'
            if not valid and not reconnect_error:reconnect_error=error or observed.get('reason','현재 연결을 확인해주세요.')
        except Exception as exc:
            observed={'state':'unknown','reason':str(exc)};reconnect_error=str(exc)
        try:
            state=observed.get('state')
            if state in ('disconnected','closed'):
                history.add('disconnected',observed['reason'],source='connection',state='disconnected')
            elif state=='connected' and not error:
                history.add('connected','등록 계정·브섭 연결 확인',source='connection',state='connected')
            events=history.recent(100)
        except Exception:events=[]
        latest=lambda kind:next((e['at'] for e in events if e['kind']==kind),None)
        stop=next((e for e in events if e['kind'] in ('macro_stopped','macro_error')),None)
        try:
            recovery=json.loads((self.stop_file.parent/'reconnect.json').read_text(encoding='utf-8'))
            if recovery.get('account')!=cfg.get('account'):recovery={}
        except (OSError,ValueError):recovery={}
        return dict(account=cfg.get('account',''),state=observed.get('state','unknown'),reason=observed.get('reason',''),
                    account_conflict=observed.get('account_conflict',False),hint=observed.get('hint',''),
                    can_reconnect=valid,reconnect_error=reconnect_error,history=events[:12],
                    recovery=recovery,last_stop_at=stop['at'] if stop else None,last_stop_reason=stop['reason'] if stop else '',
                    last_disconnect_at=latest('disconnected'),last_reconnected_at=latest('reconnected'))

    def status(self):
        with self.lock:
            active=self.running()
            running=active or self.pending()
            account='';error=''
            try:account=self.checked_selection()['account']
            except Exception as exc:error=str(exc)
            if self.process is not None and self.process.poll() not in (None,0) and not running:
                self.message='매크로 실행이 종료됐습니다. PC의 실행 기록을 확인해주세요.'
            stopping=running and (self.desired=='stopped' or self.stop_file.exists())
            if not running and self.desired=='stopped':self.message='매크로가 정지했습니다.'
            elif active and not stopping:self.message='매크로 실행 중입니다.'
            connection=self.connection_info(error)
            connection['can_reconnect']=connection['can_reconnect'] and not stopping
            recovery=connection.get('recovery',{})
            if running and recovery.get('phase') in ('waiting','joining') and time.time()-recovery.get('updated',0)<600:
                connection['can_reconnect']=False
                self.message=recovery.get('message','등록 브섭 재접속 중');error=''
            try:
                saved=json.loads((self.stop_file.parent/'status.json').read_text(encoding='utf-8'))
                if (saved.get('account')==json.loads((self.root/'bss_config.json').read_text(encoding='utf-8')).get('account') and saved.get('running') is False
                        and saved.get('observed_at',0)>=(connection.get('last_stop_at') or 0)):
                    connection.update(last_stop_at=saved.get('observed_at'),last_stop_reason=saved.get('stop_reason','실행 종료'))
            except (OSError,ValueError):pass
            return {'running':running,'stopping':stopping,'can_start':not error and not running and connection['state']=='connected',
                    'account':account or connection.get('account',''),'error':error,'message':self.message,'connection':connection}

    def action(self,name):
        if name not in ('start','stop','reconnect'):raise ValueError('지원하지 않는 명령입니다.')
        with self.lock:
            if name=='stop':
                self.stop_file.parent.mkdir(parents=True,exist_ok=True)
                self.stop_file.touch()
                self.request_file.unlink(missing_ok=True)
                from bss_manual_gear import read_request,save_request
                request=read_request(self.stop_file.parent)
                if request.get('phase')=='queued':
                    request.update(phase='cancelled',message='사용자 중지로 제작 요청 취소');save_request(self.stop_file.parent,request)
                self.desired='stopped';self.message='중지를 요청했습니다. 입력이 해제될 때까지 잠시 기다려주세요.'
                cfg=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
                from bss_item_actions import load as load_items,save as save_items
                items=load_items(self.stop_file.parent);manual=items.get(cfg.get('account',''),{}).get('manual',{})
                if manual.get('phase')=='queued':
                    manual.update(phase='cancelled',message='사용자 중지로 아이템 요청 취소');save_items(self.stop_file.parent,items)
                connection_event(self.stop_file.parent,cfg,'manual_stop','폰 리모콘에서 중지 요청')
                return {'ok':True,'message':self.message}
            if name=='reconnect':
                return self.reconnect()
            selected=self.checked_selection()
            if self.running() or self.pending():
                if self.desired=='stopped' or self.stop_file.exists():
                    raise RemoteUnavailable('중지 처리 중입니다. 정지 상태가 된 뒤 시작해주세요.')
                return {'ok':True,'message':'이미 실행 중입니다.'}
            # The worker must not clear a newer Stop request during startup.
            self.stop_file.parent.mkdir(parents=True,exist_ok=True)
            self.stop_file.unlink(missing_ok=True)
            self.desired='running'
            command=[sys.executable,'-u','-X','utf8',str(self.root/'bss_macro.py'),
                     '--run','--respect-stop-file','--pid',str(selected['pid'])]
            with (self.root/'artifacts'/'bss'/'console.log').open('a',encoding='utf-8') as log:
                self.process=self.spawn(command,cwd=self.root,stdout=log,stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.message='시작을 요청했습니다. 실행 상태를 확인하는 중입니다.'
            return {'ok':True,'message':self.message}

    def equipment(self,item,quote):
        from bss_manual_gear import queue
        from bss_activity import read_activity
        with self.lock:
            selected=self.checked_selection()
            from bss_item_actions import load as item_records
            actions=item_records(self.stop_file.parent).get(selected['account'],{})
            if any(actions.get(k,{}).get('phase') in ('executing','submitting','uncertain') for k in ('manual','expansion')):
                raise RemoteUnavailable('아이템 작업의 결과 확인을 먼저 마쳐주세요.')
            if not self.running() or self.stop_file.exists():raise RemoteUnavailable('매크로 실행 중에 요청해주세요.')
            cfg=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
            try:s=json.loads((self.stop_file.parent/'status.json').read_text(encoding='utf-8'))
            except (OSError,ValueError):raise RemoteUnavailable('실행 상태 갱신을 기다려주세요.')
            if s.get('account')!=selected['account'] or s.get('game_pid')!=selected['pid']:
                raise RemoteUnavailable('현재 계정·게임 상태가 요청과 다릅니다.')
            record=read_activity(self.stop_file.parent,selected['account'])
            s['inventory']=record.get('inventory');s['honey_reserve']=cfg.get('honey_reserve',100000)
            s['equipment_goals']=dict(s.get('equipment_goals') or {});s['equipment_goals']['completed']=record.get('owned_equipment',[])
            try:req=queue(self.stop_file.parent,cfg,s,item,quote)
            except ValueError as exc:raise RemoteUnavailable(str(exc)) from exc
            return {'ok':True,'message':req['message'],'request_id':req['id']}

    def items(self,operation,item,target):
        from bss_item_actions import queue,arm_expansion,load,save
        from bss_activity import read_activity
        with self.lock:
            if operation=='cancel_expansion':
                if item or target is not None:raise RemoteUnavailable('확장 취소 요청 형식 오류')
                cfg=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
                if self.stored_selection().get('account')!=cfg.get('account'):raise RemoteUnavailable('폰 연결 계정 확인 필요')
                records=load(self.stop_file.parent);req=records.get(cfg['account'],{}).get('expansion',{})
                if req.get('phase')!='waiting':raise RemoteUnavailable('대기 중인 확장 예약만 취소할 수 있습니다.')
                req.update(phase='cancelled',message='이번 확장 예약 취소 · 자동으로 다시 예약하지 않습니다.');save(self.stop_file.parent,records)
                return {'ok':True,'message':req['message'],'request_id':req.get('id')}
            selected=self.checked_selection()
            if not self.running() or self.stop_file.exists():raise RemoteUnavailable('매크로 실행 중에 요청해주세요.')
            cfg=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
            state=json.loads((self.stop_file.parent/'status.json').read_text(encoding='utf-8'))
            if state.get('account')!=selected['account'] or state.get('game_pid')!=selected['pid']:raise RemoteUnavailable('게임 계정 상태가 달라졌습니다.')
            observed=read_activity(self.stop_file.parent,selected['account'])
            state.update(inventory=observed.get('inventory'),item_hive=observed.get('item_hive',{}))
            try:
                if operation=='expansion':
                    if item or target is not None:raise ValueError('확장 요청 형식 오류')
                    if not 0<=time.time()-state['item_hive'].get('observed_at',0)<60:raise ValueError('벌집 칸 확인 대기')
                    req=arm_expansion(self.stop_file.parent,selected['account'],state['item_hive']['cells'])
                elif operation=='cancel_expansion':
                    records=load(self.stop_file.parent);req=records.get(selected['account'],{}).get('expansion',{})
                    if req.get('phase')!='waiting':raise ValueError('대기 중인 확장 예약만 취소할 수 있습니다.')
                    req.update(phase='cancelled',message='이번 확장 예약 취소 · 자동으로 다시 예약하지 않습니다.');save(self.stop_file.parent,records)
                else:req=queue(self.stop_file.parent,cfg,state,operation,item,target)
            except ValueError as exc:raise RemoteUnavailable(str(exc)) from exc
            return {'ok':True,'message':req['message'],'request_id':req.get('id')}

    def reconnect(self):
        active=self.running() or self.pending()
        if active and self.stop_file.exists():raise RemoteUnavailable('중지 처리 중입니다. 정지 완료 후 재접속을 눌러주세요.')
        if active and time.time()-self.reconnect_requested_at<3:
            return {'ok':True,'message':'재접속을 이미 요청했습니다. 진행 상태를 기다려주세요.'}
        error=''
        try:self.checked_selection()
        except Exception as exc:error=str(exc)
        info=self.connection_info(error)
        recovery=info.get('recovery',{})
        if active and recovery.get('phase') in ('waiting','joining') and time.time()-recovery.get('updated',0)<600:
            return {'ok':True,'message':'등록 브섭 재접속을 진행 중입니다.'}
        if not info['can_reconnect']:raise RemoteUnavailable(info['reconnect_error'] or '등록 계정·브섭을 확인해주세요.')
        cfg=json.loads((self.root/'bss_config.json').read_text(encoding='utf-8'))
        if active and self.request_file.exists():return {'ok':True,'message':'재접속 요청을 이미 전달했습니다.'}
        self.reconnect_requested_at=time.time()
        connection_event(self.stop_file.parent,cfg,'reconnect_requested','폰 리모콘에서 등록 브섭 재접속 요청')
        self.stop_file.parent.mkdir(parents=True,exist_ok=True)
        if active:
            write_text(self.request_file,json.dumps({'account':cfg['account'],'job_id':cfg['private_server_job_id'],'at':time.time()}))
        else:
            self.stop_file.unlink(missing_ok=True);self.request_file.unlink(missing_ok=True)
            command=[sys.executable,'-u','-X','utf8',str(self.root/'bss_macro.py'),'--reconnect','--respect-stop-file']
            with (self.stop_file.parent/'console.log').open('a',encoding='utf-8') as log:
                self.process=self.spawn(command,cwd=self.root,stdout=log,stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.desired='running';self.message='등록 브섭 재접속 요청 · 연결·벌집 확인 후 매크로 재개'
        return {'ok':True,'message':self.message}
