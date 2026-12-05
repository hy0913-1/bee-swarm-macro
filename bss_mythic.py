"""Factual Black Bear final quest sequence and explicitly conditional estimates.

Source: https://bee-swarm-simulator.fandom.com/wiki/Black_Bear
Checked 2026-11-27. Live task text overrides this reference for the active quest.
Amounts below are millions of pollen; no quest dialogue is reproduced.
"""
import statistics

LOW=('Strawberry Field','Spider Field','Bamboo Field','Clover Field','Blue Flower Field',
     'Mushroom Field','Dandelion Field','Sunflower Field')
ALL=LOW+('Pineapple Patch','Stump Field','Cactus Field','Pumpkin Patch','Pine Tree Forest',
         'Rose Field','Mountain Top Field','Pepper Patch','Coconut Field')
QUESTS=[
 ('Bamboo Boogie 2: Bamboo Boogaloo',{'Bamboo Field':30}),
 ('Rocky Red Mountain',{'Red':30,'Mountain Top Field':20,'Dandelion Field':10}),
 ("Can't Without Ants",{'':50,'Ant Field':2.5}),
 ('The 15 Bee Zone',dict.fromkeys(('Pine Tree Forest','Cactus Field','Pumpkin Patch','Rose Field'),15)),
 ('Bubble Trouble',{'Blue':80,'Stump Field':10,'Blue Flower Field':10}),
 ('Sweet And Sour',{'Pineapple Patch':60,'Mushroom Field':30}),('Rare Red Clover',{'Red':120,'Clover Field':40}),
 ('Low Tier Treck',dict.fromkeys(LOW,12)),
 ('Okey-Pokey',{'White':150,'Rose Field':50,'Cactus Field':50}),
 ('Pollen Fetcher 6',{'':250}),
 ('Capsaicin Collector',{'Pepper Patch':120,'Spider Field':50,'Dandelion Field':20}),
 ('Mountain Mix',{'Red':200,'Blue':200,'Mountain Top Field':200}),
 ('You Blue It',{'Blue':350,'Blue Flower Field':50,'Ant Field':10}),
 ('Variety Fetcher 2',dict.fromkeys(('Pepper Patch','Pineapple Patch','Strawberry Field','Pine Tree Forest'),100)),
 ('Getting Stumped',{'':500,'Stump Field':300}),
 ('Weed Wacker 3',{'Pepper Patch':400,'Bamboo Field':200,'Clover Field':100}),
 ('All-Whitey Then',{'White':600,'Spider Field':60,'Dandelion Field':40,'White@Cactus Field':10}),
 ('Red Delicacy',{'Red':700,'Red@Strawberry Field':150,'Red@Pumpkin Patch':50,'Red@Coconut Field':25}),
 ('Boss Battles',{'Coconut Field':600,'Stump Field':600,'Ant Field':25}),
 ('Myth In The Making',dict(dict.fromkeys(ALL,50),Red=1000,Blue=1000)),
]


def identify(title):
    return next((i for i,(name,_) in enumerate(QUESTS) if name.casefold()==title.casefold()),None)


def rate_for(target,rates):
    row=rates.get(target)
    if row and row.get('seconds',0)>=30 and row.get('gain',0)>0:
        return row['gain']/row['seconds'],False
    generic=[v['gain']/v['seconds'] for k,v in rates.items()
             if k not in ('Red','Blue','White') and '@' not in k and v.get('seconds',0)>=30 and v.get('gain',0)>0]
    # Mixed-colour harvest does not establish a red/white/blue rate.
    if generic and target not in ('Red','Blue','White') and '@' not in target:
        return statistics.median(generic),True
    return None,False


def estimate(tasks,rates,duty,ant_automated=False):
    field_times=[];colors=[];overall=[];unknown=[];manual=[];extrapolated=False
    for target,remaining,kind in tasks:
        if remaining<=0:continue
        if kind!='pollen' or target=='Ant Field' and not ant_automated:manual.append(target or kind);continue
        rate,extra=rate_for(target,rates)
        if not rate:unknown.append(target or '전체 꽃가루');continue
        extrapolated|=extra
        value=remaining/rate
        (colors if target in ('Red','Blue','White') else overall if not target else field_times).append(value)
    # Different field work is serial; general/colour goals overlap that work.
    # Bounds reflect unknown overlap, and include observed non-harvest time.
    low=max(sum(field_times),sum(colors),max(overall,default=0))
    high=sum(field_times)+sum(colors)+sum(overall)
    return {'low_seconds':round(low/max(.05,duty)*(.65 if extrapolated else 1)),
            'high_seconds':round(high/max(.05,duty)*(1.6 if extrapolated else 1)),
            'has_estimate':bool(field_times or colors or overall),
            'unknown_rates':sorted(set(unknown)),'manual':sorted(set(manual)),
            'extrapolated':extrapolated,'complete_estimate':not (unknown or manual)}


def report(state,rates,duty):
    matches=[(identify(q.title),q) for q in state.get('quests',()) if identify(q.title) is not None]
    if not matches or not state.get('quest_panel_ready'):
        return {'phase':'unverified','message':'검은곰 퀘스트 목록 확인 대기','source':'Black Bear wiki + live quest counters'}
    index,q=max(matches,key=lambda row:row[0]);rows=[];blockers=set();lo=hi=0;complete=True;has_estimate=False
    for i in range(index,len(QUESTS)):
        name,reference=QUESTS[i]
        if i==index:
            tasks=[(t.target,max(0,t.total-t.current) if t.total else 1,t.kind) for t in q.tasks if not t.done]
        elif reference is not None:tasks=[(k,v*1e6,'pollen') for k,v in reference.items()]
        else:tasks=[('요구량 참조 미확인',1,'manual')]
        eta=estimate(tasks,rates,duty,state.get('progression_capabilities',{}).get('ant',False));rows.append(dict(title=name,current=i==index,**eta))
        lo+=eta['low_seconds'];hi+=eta['high_seconds'];complete &= eta['complete_estimate']
        has_estimate |= eta['has_estimate']
        blockers.update(eta['manual'])
        if any('Coconut' in t[0] for t in tasks) and not state.get('coconut_crab_ready'):
            blockers.add('코코넛밭: 크랩 자동 전투/안전 확인 대기' if state.get('progression_capabilities',{}).get('field_bosses') else '코코넛밭: 코코넛 크랩 안전 확인/수동 처리 필요');complete=False
    return {'phase':'tracking','current':q.title,'quest_number':56+index,'remaining_including_current':20-index,
            'remaining_after_current':19-index,'quests':rows,'low_seconds':lo,'high_seconds':hi,
            'has_estimate':has_estimate,
            'complete_estimate':complete,'blockers':sorted(blockers),'duty_ratio':round(duty,3),
            'message':'실측 기반 조건부 범위 · 이동/회복/변환 포함 · 미확인 속도·수동 구간은 별도',
            'source':'https://bee-swarm-simulator.fandom.com/wiki/Black_Bear'}
