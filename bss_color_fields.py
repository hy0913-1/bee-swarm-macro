"""Color destinations chosen independently of material/reward scoring."""
import math
from bss_gathering import contains

COLORS=('Red','Blue','White')
DEFAULT_POOLS={'Red':['Rose Field','Mountain Top Field'],
               'Blue':['Pine Tree Forest','Bamboo Field','Mountain Top Field'],
               'White':['Pumpkin Patch','Pineapple Patch','Spider Field','Mountain Top Field']}


def fraction(field,color):
    colors=field.get('colors',{})
    value=colors.get(color,0)
    return min(1,max(0,value/100 if any(v>1 for v in colors.values()) else value))


def adaptive(settings):return settings.get('color_routing_mode')=='adaptive'


def unavailable_reason(name,state,settings,blocked,now):
    if name not in state['fields']:return '꽃밭 정보 미확인'
    if name in settings.get('excluded_fields',()):return '사용자가 제외한 꽃밭'
    if state.get('hive',{}).get('bees',0)<settings.get('minimum_bees',{}).get(name,0):return '입장 벌 수 부족'
    if now<blocked.get(name,0):return '피격/이동 후 재진입 대기'
    if name=='Coconut Field' and any('coconut crab' in m.get('name','').casefold() and m.get('health')!=0 for m in state.get('monsters',[])):
        return '코코넛 크랩 생존 · 안전 채집 비교 보류'
    if name=='Coconut Field' and state.get('coconut_crab_ready') is False:
        return '코코넛 크랩 처치 후 대기시간 미확인 · 채집 비교 보류'
    if name=='Mountain Top Field' and (state.get('mondo') or {}).get('alive') and not (settings.get('mondo_fight_enabled') or settings.get('mondo_gather_enabled')):
        return '몬도 병아리 생존 · 직접 사냥 꺼짐'
    return None


def available_fields(state,settings,blocked,now):
    return [name for name in state['fields'] if unavailable_reason(name,state,settings,blocked,now) is None]


def options(color,state,settings,available):
    pool=settings.get('color_field_candidates',{}).get(color,DEFAULT_POOLS.get(color,[]))
    preferred=settings.get('preferred_color_fields',{}).get(color)
    ordered=([preferred] if preferred in pool else [])+list(pool)
    result=[]
    for name in ordered:
        if name in result or name not in available or name in settings.get('excluded_fields',()):continue
        if state.get('hive',{}).get('bees',0)<settings.get('minimum_bees',{}).get(name,0):continue
        if name=='Mountain Top Field' and (state.get('mondo') or {}).get('alive') and not (settings.get('mondo_fight_enabled') or settings.get('mondo_gather_enabled')):continue
        if name not in state['fields'] or fraction(state['fields'][name],color)<=0:continue
        result.append(name)
    return result


class ColorRouter:
    def __init__(self):
        self.rates={};self.previous=None;self.profile=None
        self.probes={};self.probe_cooldowns={};self.chosen={};self.reports={}

    def observe(self,state,field,now):
        profile=(state.get('build'),tuple(sorted(state.get('equipment',()))))
        if self.profile!=profile:
            self.rates={};self.previous=None;self.profile=profile
            self.probes={};self.probe_cooldowns={};self.chosen={};self.reports={}
        data=state.get('fields',{}).get(field,{})
        if not data.get('position') or not contains(data,state['position'],margin=2) or state.get('health',0)<=0:
            self.previous=None;return
        for probe in self.probes.values():
            if probe['field']==field and probe['started'] is None:probe['started']=now
        current={'field':field,'at':now,'pollen':state['pollen'],
                 'tasks':{(q.title,t.target):t.current for q in state['quests'] for t in q.tasks
                          if t.kind=='pollen' and not t.done and t.total>0}}
        previous=self.previous;self.previous=current
        if not previous or previous['field']!=field:return
        dt=now-previous['at']
        if not .2<=dt<=8:return
        observations={'*':current['pollen']-previous['pollen']}
        for key,value in current['tasks'].items():
            if key in previous['tasks']:
                observations[key[1]]=max(observations.get(key[1],0),value-previous['tasks'][key])
        for target,delta in observations.items():
            if delta<0 or not math.isfinite(delta/dt):continue
            old=self.rates.setdefault(field,{}).get(target)
            if delta==0 and old is None and target=='*':continue
            # A rolling field-time window includes zero-gain fighting/walking,
            # rather than counting only the moments a token was collected.
            window=[r for r in (old or {}).get('window',[]) if now-r[0]<=180]+[(now,delta,dt)]
            self.rates[field][target]={'rate':delta/dt if old is None else old['rate']*.8+delta/dt*.2,
                'seconds':dt+(old['seconds'] if old else 0),'samples':1+(old['samples'] if old else 0),
                'at':now,'window':window}

    def rate(self,field,target,now):
        row=self.rates.get(field,{}).get(target)
        if not row or row['samples']<3 or row['seconds']<5 or now-row['at']>1800:return None
        window=[r for r in row.get('window',[]) if now-r[0]<=180]
        if target!='*' and window:
            seconds=sum(r[2] for r in window)
            return sum(r[1] for r in window)/seconds if seconds else None
        return row['rate']

    def effective_rate(self,field,color,now):
        row=self.rates.get(field,{}).get(color)
        if not row or now-row['at']>900:return None
        window=[r for r in row.get('window',[]) if now-r[0]<=180]
        seconds=sum(r[2] for r in window) if window else row['seconds']
        samples=len(window) if window else row['samples']
        if seconds<30 or samples<8:return None
        return sum(r[1] for r in window)/seconds if window else row['rate']

    def pick(self,color,state,settings,available,now):
        fields=options(color,state,settings,available)
        if not fields:
            self.probes.pop(color,None)
            self.reports[color]={'field':None,'phase':'waiting','reason':'해당 색 우선 꽃밭의 진입/안전 대기','candidates':[]}
            return None
        signature=tuple(sorted((q.title,t.total) for q in state.get('quests',()) for t in q.tasks
                               if not t.done and t.kind=='pollen' and t.target==color))
        for _ in range(len(fields)+1):
            probe=self.probes.get(color)
            if probe and (probe['field'] not in fields or probe['signature']!=signature):
                self.probes.pop(color);probe=None
            if probe:
                row=self.rates.get(probe['field'],{}).get(color,{})
                seconds=row.get('seconds',0)-probe['seconds']
                if seconds<45 and (probe['started'] is None or now-probe['started']<120):
                    field=probe['field'];phase='sampling';break
                if seconds<45:self.probe_cooldowns[(color,probe['field'])]=now+300
                self.probes.pop(color)
            unknown=[f for f in fields if self.effective_rate(f,color,now) is None
                     and self.probe_cooldowns.get((color,f),0)<=now]
            if len(fields)>1 and unknown:
                field=unknown[0]
                self.probes[color]={'field':field,'started':None,'signature':signature,
                    'seconds':self.rates.get(field,{}).get(color,{}).get('seconds',0)}
                phase='sampling';break
            measured={f:self.effective_rate(f,color,now) for f in fields}
            known={f:v for f,v in measured.items() if v is not None}
            field=max(known,key=lambda f:(known[f],-fields.index(f))) if known else fields[0]
            old=self.chosen.get(color)
            if old and old['field'] in known and field!=old['field'] and known[field]<known[old['field']]*1.15:
                field=old['field']
            phase='measured' if len(known)>=2 else 'preferred';break
        else:field=fields[0];phase='preferred'
        self.chosen[color]={'field':field,'at':now}
        name={'Red':'빨간','Blue':'파란','White':'하얀'}[color]
        reason=(f'{name} 꽃가루 후보 비교 채집' if phase=='sampling' else
                f'{name} 꽃가루 실측 속도 비교' if phase=='measured' else f'{name} 꽃가루 우선 꽃밭 · 비교 자료 수집 중')
        self.reports[color]={'field':field,'phase':phase,'reason':reason,
            'candidates':[{'field':f,'pollen_per_second':self.effective_rate(f,color,now)} for f in fields]}
        return field
