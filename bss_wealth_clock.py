"""Claim only the free Wealth Clock, with durable per-session scheduling."""
import json
import re
import time

from bss_progression import Decision
from bss_reader import ObservationError,Respawning,TransientObservation
from bss_input import Retryable
from kl_atomic import write_text


def clock_action(view):
    if not view or not view.get('target_matches'):return 'unknown',None
    text=view.get('activation','')
    if not re.search(r'wealth\s*clock|시계',text,re.I):return 'unknown',None
    if re.search(r'cost|spend|purchase|robux|가격|구매|지불',text,re.I):return 'unknown',None
    if re.search(r'discover|types?\s+of\s+bees|발견|종류',text,re.I):return 'locked',None
    times=re.findall(r'(?<!\d)(\d{1,2}:\d{2}(?::\d{2})?)(?!\d)',text)
    if times:
        seconds=0
        for part in times[-1].split(':'):seconds=seconds*60+int(part)
        return ('cooldown',seconds) if seconds>0 else ('ready',0)
    if re.search(r'use|activate|claim|사용|작동|받기|이용',text,re.I):return 'ready',0
    return 'unknown',None


class WealthClock:
    def __init__(self,runner,data,session_key=None):
        self.r,self.path=runner,data/'wealth_clock.json'
        self.account=runner.settings['account']
        if session_key is None:
            from bss_phone import identity
            actual=identity(runner.pid)
            if actual['account']!=self.account:raise ObservationError('Wealth Clock 등록 계정이 다릅니다.')
            session_key=f"{runner.pid}:{actual['created']}:{runner.reader.tree.model}"
        self.session_key=session_key
        try:self.records=json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError):self.records={}
        self.record=self.records.setdefault(self.account,{})
        if self.record.get('session_key')!=session_key:
            self.record.update(session_key=session_key,next_check=0,phase='session_check')
        self.next_check=self.record.get('next_check',0)

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        write_text(self.path,json.dumps(self.records,ensure_ascii=False,indent=2))

    def schedule(self,phase,seconds,message):
        self.next_check=time.time()+max(15,seconds)
        self.record.update(phase=phase,next_check=self.next_check,message=message)
        self.save();self.r.notify(message)

    def choose(self,state,decision,now):
        if (not self.r.settings.get('wealth_clock_enabled') or now<self.next_check
                or decision.kind not in ('gather','wait') or state.get('dialogue') or state.get('shop')
                or state.get('blender') or not state.get('quest_panel_ready')
                or state.get('health',0)<state.get('max_health',100)*.85):return decision
        return Decision('wealth_clock',reason='Wealth Clock 사용 가능 여부 확인 · 무료 티켓 수령')

    def tickets(self):
        r=self.r;counts=r.reader.inventory_counts()
        if counts is None:r.click(r.reader.button('Menus','ChildTabs','Eggs Tab'))
        result=None
        try:
            for _ in range(4):
                r.wait(.25);counts=r.reader.inventory_counts()
                values={counts[n] for n in ('Ticket','Tickets') if counts and n in counts}
                if len(values)==1:result=values.pop();break
        finally:r.open_quests()
        return result

    def collect(self):
        r=self.r
        try:
            self._collect()
        except Respawning:raise
        except (ObservationError,Retryable) as exc:
            # Optional rewards must not bring ordinary gathering down. Guards
            # are rechecked and manual/session stops are never swallowed.
            r.controls.release();r.check()
            self.schedule('unverified',300,'Wealth Clock 확인 보류 · 5분 뒤 재확인 · '+str(exc))

    def _collect(self):
        r=self.r;r.stop_walking();view=r.reader.wealth_clock()
        if not view:
            self.schedule('unavailable',600,'Wealth Clock 위치 미확인 · 채집 계속');return
        r.teleport(view['position']);r.wait(.6)
        view=r.reader.wealth_clock();action,remaining=clock_action(view)
        self.record['last_observation']=view
        if action=='cooldown':
            self.schedule('cooldown',remaining+3,f'Wealth Clock 대기 중 · 약 {int(remaining//60)}분 후 재확인');return
        if action!='ready':
            self.schedule(action,300,'Wealth Clock 사용 표시 미확인 · 채집 계속');return
        before=self.tickets()
        view=r.reader.wealth_clock();action,remaining=clock_action(view)
        if action!='ready':
            self.schedule('deferred',remaining+3 if remaining else 300,'Wealth Clock 사용 직전 상태 변경 · 입력 보류');return
        # Save intent BEFORE E so a restart cannot duplicate an uncertain use.
        self.record['intent']={'at':time.time(),'tickets_before':before,'session_key':self.session_key}
        self.schedule('claiming',180,'Wealth Clock 무료 보상 사용 · 결과 확인 중')
        r.tap('e');dialogue_evidence=False
        for _ in range(12):
            r.wait(.25);s=r.state();dialogue=s.get('dialogue')
            if dialogue:
                if not re.search(r'wealth\s*clock|시계',dialogue['name'],re.I):
                    raise TransientObservation('Wealth Clock과 다른 대화가 열렸습니다.','ui')
                if dialogue.get('yes') or dialogue.get('no') or dialogue.get('options'):
                    raise TransientObservation('Wealth Clock 특수 선택지는 직접 확인해야 합니다.','ui')
                if re.search(r'cost|spend|purchase|robux|가격|구매|지불',dialogue.get('text',''),re.I):
                    raise ObservationError('Wealth Clock 비용 대화라 자동 진행을 보류합니다.')
                dialogue_evidence=dialogue_evidence or bool(re.search(r'print|powered|티켓|출력',dialogue.get('text',''),re.I))
                r.click(dialogue.get('continue'));continue
            view=r.reader.wealth_clock();action,remaining=clock_action(view)
            if action=='cooldown':break
        else:
            self.schedule('unverified',300,'Wealth Clock 사용 결과 미확인 · 반복 입력 없이 채집 복귀');return
        after=self.tickets()
        increase=after-before if before is not None and after is not None else None
        confirmed=bool(increase is not None and increase>0 and (action=='cooldown' or dialogue_evidence))
        self.record['last_claim']={'at':time.time(),'tickets_before':before,'tickets_after':after,
            'ticket_increase':increase,'confirmed':confirmed,'clock_cooldown':remaining}
        self.record.pop('intent',None)
        self.schedule('claimed' if confirmed else 'reward_unverified',(remaining or view['cooldown'])+3,
            f'Wealth Clock 티켓 +{increase} 확인 · 채집 복귀' if confirmed else 'Wealth Clock 사용 확인 · 티켓 수량 증가는 미확인 · 채집 복귀')
        r.walker.reset()
