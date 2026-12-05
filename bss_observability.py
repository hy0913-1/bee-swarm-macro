"""Account-local efficiency, decisions, encounter budgets and bounded diagnostics."""
from collections import deque
from dataclasses import asdict
import json
import time
from pathlib import Path
from kl_atomic import write_text
from bss_gathering import contains
from bss_progression import Decision
from bss_mythic import report as mythic_report


def tasks(state,field,quest=''):
    data=state.get('fields',{}).get(field,{})
    return {(q.title,i,t.kind,t.target):(t.current,t.total,t.done)
            for q in state.get('quests',()) if not quest or q.title==quest
            for i,t in enumerate(q.tasks) if t.kind=='pollen' and
            (not t.target or t.target==field or data.get('colors',{}).get(t.target,0)>0)}


class QuestWatchdog:
    def __init__(self):
        self.key=None;self.values={};self.active=0;self.last=None;self.failures={};self.report={};self.pending=None

    def choose(self,state,decision,now,timeout=90):
        field=decision.target
        valid=decision.kind=='gather' and state.get('quest_panel_ready') and state.get('health',0)>0 and not any(state.get(k) for k in ('dialogue','shop','blender'))
        if not valid or field not in state.get('fields',{}) or not contains(state['fields'][field],state['position'],margin=0):
            self.last=None;return decision
        quest=next((q.title for q in state['quests'] if q.title in decision.reason),'')
        values=tasks(state,field,quest);key=(field,quest,tuple(values))
        if not values or all(v[2] for v in values.values()):self.last=None;self.active=0;return decision
        advanced=any(k in self.values and (v[0]>self.values[k][0] or v[2] and not self.values[k][2]) for k,v in values.items())
        if key!=self.key or advanced:
            self.active=0
            if advanced:self.failures.pop((field,quest),None)
        elif self.last is not None and 0<now-self.last<=10:self.active+=now-self.last
        self.key=key;self.values=values;self.last=now
        self.report={'field':field,'quest':quest,'no_progress_seconds':round(self.active),
                     'refresh_failures':self.failures.get((field,quest),0),'phase':'watching'}
        if self.active>=max(30,timeout):
            self.pending=(field,quest,dict(values));self.active=0;self.last=None
            self.report['phase']='refreshing'
            return Decision('refresh_quests',field,'실제 목표 수치 정체 · 목록 새로 읽고 목표·꽃밭 재확인')
        return decision

    def refreshed(self,state,field):
        if not self.pending or self.pending[0]!=field:return False
        _,quest,before=self.pending;self.pending=None;after=tasks(state,field,quest)
        advanced=before!=after
        key=(field,quest);n=0 if advanced else self.failures.get(key,0)+1;self.failures[key]=n
        self.values=after;self.active=0;self.last=None
        self.report.update(phase='progressed' if advanced else 'reroute' if n>=3 else 'retry',refresh_failures=n)
        return n>=3


class Efficiency:
    def __init__(self,data,account):
        self.path=Path(data)/'efficiency.json';self.account=account
        try:self.records=json.loads(self.path.read_text(encoding='utf8'))
        except (OSError,ValueError):self.records={}
        self.record=self.records.setdefault(account,{'rates':{},'encounters':{},'seconds':0,'gather_seconds':0})
        if self.record.get('rate_schema')!=2:
            self.record.update(rate_schema=2,rates={},seconds=0,gather_seconds=0)
        self.previous=None;self.window=deque();self.trace=deque(maxlen=100);self.last_save=0;self.encounter=None;self.view={}
        self.boss_counts={};self.inventory={};self.pending_reward=None

    def observe(self,state,decision,field,now):
        profile=[sorted(state.get('equipment',[])),state.get('hive',{}).get('bees')]
        if self.record.get('profile')!=profile:
            self.record.update(profile=profile,rates={},seconds=0,gather_seconds=0);self.previous=None
        data=state.get('fields',{}).get(field)
        active=bool((decision.kind=='gather' or decision.kind=='advanced' and decision.target=='ant') and data and contains(data,state['position'],margin=0)
                    and state.get('health',0)>0 and state.get('quest_panel_ready')
                    and not any(state.get(k) for k in ('dialogue','shop','blender')))
        vals={(q.title,i,t.target):(t.current,t.total,t.done,t.text) for q in state.get('quests',())
              for i,t in enumerate(q.tasks) if t.kind=='pollen'}
        current={'at':now,'honey':state.get('honey',0),'pollen':state.get('pollen',0),'tasks':vals,'field':field,'active':active}
        old=self.previous;self.previous=current
        if old and 0<now-old['at']<=10:
            dt=now-old['at'];delta=current['honey']-old['honey']
            self.record['seconds']+=dt
            self.window.append((now,dt,delta))
            if active and old['active'] and old['field']==field:
                self.record['gather_seconds']+=dt
                gains={'':max(0,current['pollen']-old['pollen']),field:max(0,current['pollen']-old['pollen'])}
                colors=data.get('colors',{});scale=100 if any(v>1 for v in colors.values()) else 1
                for color in ('Red','Blue','White'):
                    if colors.get(color,0)/scale>=.999:gains[color]=gains['']
                for key,v in vals.items():
                    if key not in old['tasks']:continue
                    prior=old['tasks'][key];target=key[2]
                    delta_task=(prior[1]-prior[0] if v[2] and not prior[2] else v[0]-prior[0])
                    if delta_task<0:continue
                    if target==field or not target or target in ('Red','Blue','White'):
                        gains[target]=max(gains.get(target,0),delta_task)
                    for color in ('Red','Blue','White'):
                        if target==field and color+' Pollen' in v[3]:gains[color+'@'+field]=max(0,delta_task)
                for target,gain in gains.items():
                    row=self.record['rates'].setdefault(target,{'gain':0,'seconds':0})
                    window=[p for p in row.get('window',[]) if 0<=time.time()-p[0]<1800]
                    window.append([time.time(),gain,dt]);row['window']=window[-1000:]
                    row['gain']=sum(p[1] for p in window);row['seconds']=sum(p[2] for p in window)
                    row['at']=time.time()
        while self.window and now-self.window[0][0]>1800:self.window.popleft()
        seconds=sum(x[1] for x in self.window);net=sum(x[2] for x in self.window)
        earned=sum(max(0,x[2]) for x in self.window);spent=-sum(min(0,x[2]) for x in self.window)
        duty=self.record['gather_seconds']/max(1,self.record['seconds'])
        self.view={'window_seconds':round(seconds),'net_honey_per_hour':round(net*3600/seconds) if seconds>=60 else None,
                   'earned_honey_per_hour':round(earned*3600/seconds) if seconds>=60 else None,'spent_honey':round(spent),
                   'gather_ratio':round(duty,3),'rates':{k:{n:v.get(n) for n in ('gain','seconds','at')} for k,v in self.record['rates'].items()},'updated_at':time.time()}
        self.trace.append({'at':time.time(),'decision':asdict(decision),'position':state.get('position'),
                           'pollen':state.get('pollen'),'honey':state.get('honey'),'health':state.get('health'),
                           'quest_values':[{'quest':k[0],'target':k[2],'current':v[0],'total':v[1],'done':v[2]} for k,v in vals.items()]})
        self.encounters(decision,time.time())
        if now-self.last_save>=30:self.save();self.last_save=now

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        write_text(self.path,json.dumps(self.records,ensure_ascii=False,indent=2))

    def quest_visit(self,npc,before,after,now):
        if npc!='Black Bear':return
        final='Myth In The Making'
        if any(q.title.casefold()==final.casefold() and q.done for q in before) and not any(q.title.casefold()==final.casefold() for q in after):
            self.record['mythic_completed']={'at':now,'source':'completed_final_quest_removed_after_black_bear_dialogue'}
            self.save()

    def encounters(self,decision,now):
        name='mondo' if decision.kind in ('mondo_fight','mondo_walk') else 'commando' if decision.kind=='commando' else None
        if self.encounter and self.encounter['name']!=name:self.finish_encounter('returned',now)
        if name and self.encounter is None:
            self.encounter={'name':name,'at':now,'kills':self.boss_counts.get(name,{}).get('confirmed',0),
                            'inventory':dict(self.inventory.get('items',{}))}

    def finish_encounter(self,outcome,now):
        if not self.encounter:return
        e=self.encounter;self.encounter=None
        rows=self.record.setdefault('encounters',{}).setdefault(e['name'],[])
        killed=self.boss_counts.get(e['name'],{}).get('confirmed',0)>e['kills']
        row={'at':now,'seconds':max(0,now-e['at']),'outcome':'killed' if killed else outcome,'kill_confirmed':killed}
        if killed:
            row['reward_status']='다음 아이템 수량 갱신 대기';self.pending_reward=(row,e['inventory'],now)
        rows.append(row)
        del rows[:-30];self.save()

    def stock(self,bosses,inventory):
        self.boss_counts=bosses or {};self.inventory=inventory or {}
        if self.pending_reward:
            row,before,at=self.pending_reward
            if inventory and inventory.get('observed_at',0)>at:
                row['observed_item_increases']={k:v-before[k] for k,v in inventory.get('items',{}).items() if k in before and v>before[k]}
                row['reward_status']='처치 후 관측 증가 · 다른 획득분이 포함될 수 있음'
                self.pending_reward=None;self.save()

    def boss_policy(self,settings,now):
        result=dict(settings);report={}
        if not settings.get('boss_efficiency_enabled',True):return result,report
        for name in ('mondo','commando'):
            if self.encounter and self.encounter['name']==name:continue
            rows=[e for e in self.record.get('encounters',{}).get(name,[]) if 0<=now-e['at']<7200]
            failed=[e for e in rows[-3:] if e['outcome'] in ('died','timeout','no_health_progress','low_health')]
            slow=[e for e in rows[-3:] if e.get('seconds',0)>settings.get('boss_slow_seconds',240)]
            costly=failed if len(failed)>=2 else slow if len(slow)>=2 else []
            if costly and now-costly[-1]['at']<900:
                result[name+'_enabled' if name=='commando' else 'mondo_fight_enabled']=False
                report[name]={'defer_until':costly[-1]['at']+900,'reason':'최근 3회 중 실패/장시간 방문 2회 · 15분 퀘스트 우선'}
        return result,report

    def dashboard(self,state,decision,blocked,now):
        field=decision.target if decision.target in state.get('fields',{}) else None
        goals=[{'quest':q.title,'target':t.target,'remaining':max(0,t.total-t.current),'task':t.text}
               for q in state.get('quests',()) for t in q.tasks if not t.done and t.kind=='pollen'
               and (not field or not t.target or t.target==field or state['fields'][field].get('colors',{}).get(t.target,0)>0)]
        duty=self.record['gather_seconds']/max(1,self.record['seconds'])
        rates={k:v for k,v in self.record['rates'].items() if 0<=time.time()-v.get('at',time.time())<7200}
        mythic=mythic_report(state,rates,max(.1,duty))
        if self.record.get('mythic_completed'):
            mythic={'phase':'complete','remaining_including_current':0,'message':'검은곰 신화알 마지막 퀘스트 보상 처리 확인 · 알은 자동 사용하지 않음',
                    'completed_at':self.record['mythic_completed']['at']}
        return {'efficiency':self.view,'explanation':{'field':field,'reason':decision.reason,'goals':goals,
                'blocked_fields':{k:round(v-now) for k,v in blocked.items() if v>now}},
                'mythic':mythic,
                'boss_efficiency':self.record.get('encounters',{})}


class Diagnostics:
    def __init__(self,data,account,pid):self.folder=Path(data)/'diagnostics';self.account=account;self.pid=pid;self.last=0

    def capture(self,reason,trace,now=None):
        now=time.time() if now is None else now
        if now-self.last<60:return None
        self.last=now;self.folder.mkdir(parents=True,exist_ok=True)
        stem=self.folder/(str(int(now))+'_'+self.account)
        payload={'account':self.account,'at':now,'reason':str(reason),'trace':list(trace)}
        try:
            import subprocess,sys
            with stem.with_suffix('.jpg').open('wb') as out:
                subprocess.run([sys.executable,'-X','utf8',str(Path(__file__).with_name('kl_screen_view.py')),
                                '--capture','--pid',str(self.pid)],stdout=out,stderr=subprocess.DEVNULL,timeout=5,check=True)
            payload['screenshot']=stem.with_suffix('.jpg').name
        except Exception:payload['screenshot_error']='게임 창 캡처 실패 · 판단 기록은 저장됨'
        write_text(stem.with_suffix('.json'),json.dumps(payload,ensure_ascii=False,indent=2))
        files=sorted(self.folder.glob('*.json'),key=lambda p:p.stat().st_mtime)
        for old in files[:-20]:old.unlink(missing_ok=True);old.with_suffix('.jpg').unlink(missing_ok=True)
        return {'at':now,'reason':str(reason),'file':stem.with_suffix('.json').name,'screenshot':payload.get('screenshot')}
