"""Account-scoped connection events; SQLite transactions protect concurrent writers."""
import json
from pathlib import Path
import sqlite3
import time
from contextlib import contextmanager


class ConnectionHistory:
    def __init__(self,data,account,clock=time.time):
        self.path=Path(data)/'connection_history.sqlite3';self.account,self.clock=account,clock

    @contextmanager
    def db(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(self.path,timeout=3)
        try:
            db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY,account TEXT,at REAL,kind TEXT,reason TEXT,details TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS transitions (account TEXT,source TEXT,state TEXT,PRIMARY KEY(account,source))')
            yield db
            db.commit()
        except BaseException:
            db.rollback();raise
        finally:db.close()

    def add(self,kind,reason,*,source=None,state=None,**details):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if source:
                previous=db.execute('SELECT state FROM transitions WHERE account=? AND source=?',(self.account,source)).fetchone()
                if previous and previous[0]==state:return
                db.execute('INSERT OR REPLACE INTO transitions VALUES (?,?,?)',(self.account,source,state))
            safe={k:v for k,v in details.items() if k in ('attempt','max_attempts','source')}
            db.execute('INSERT INTO events(account,at,kind,reason,details) VALUES (?,?,?,?,?)',
                       (self.account,self.clock(),kind,str(reason)[:1000],json.dumps(safe,ensure_ascii=False)))
            db.execute('DELETE FROM events WHERE account=? AND id NOT IN (SELECT id FROM events WHERE account=? ORDER BY id DESC LIMIT 100)',(self.account,self.account))

    def recent(self,limit=12):
        with self.db() as db:
            rows=db.execute('SELECT id,at,kind,reason,details FROM events WHERE account=? ORDER BY id DESC LIMIT ?',
                            (self.account,min(100,max(1,limit)))).fetchall()
        return [dict(id=row[0],at=row[1],kind=row[2],reason=row[3],details=json.loads(row[4])) for row in rows]


def connection_event(data,settings,kind,reason,**details):
    if not settings.get('account'):return
    try:ConnectionHistory(data,settings['account']).add(kind,reason,**details)
    except (OSError,sqlite3.Error):pass # A logging failure must not replay or stop gameplay.


def probe_connection(pid):
    from bss_reconnect import process_alive,disconnect_kind,manual_account_conflict
    from bss_reader import Reader
    if not process_alive(pid):return {'state':'closed','reason':'Roblox 게임 프로세스 종료를 감지했습니다.','retryable':True}
    reader=None
    try:
        reader=Reader(pid)
        identity={'account':reader.tree.name(reader.player()),
                  'job_id':reader.proc.string(reader.tree.model+reader.off('DataModel','JobId'))}
        notice=reader.disconnection()
        if notice:
            conflict=manual_account_conflict(notice)
            return dict(state='disconnected',reason=notice,retryable=disconnect_kind(notice)=='retry',
                        manual_retryable=conflict,account_conflict=conflict,
                        hint='다른 기기에서 같은 계정을 실행해 종료됐습니다. 직접 재접속하면 이 PC로 돌아오며 다른 기기의 접속이 끊길 수 있습니다.' if conflict else '',**identity)
        return dict(state='connected',reason='게임 연결 확인',retryable=True,**identity)
    except Exception as exc:return {'state':'unknown','reason':'현재 연결 상태 판독 대기: '+str(exc),'retryable':False}
    finally:
        if reader:reader.close()
