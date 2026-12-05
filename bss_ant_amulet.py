"""Ant reward observation and configurable gathering scores; no input here.

Scores are heuristic stat points, not predicted percentage improvements.
Pareto improvements win; ties and unreadable stats preserve the old amulet.
"""
import hashlib
import json
import math
import re


class RewardNeedsAttention(RuntimeError):
    pass


WEIGHTS={'Convert Rate':.35,'Pollen':1.,'White Pollen':1/3,'Blue Pollen':1/3,
         'Red Pollen':1/3,'Critical Chance':2.,'Critical Power':.25,
         'Player Movespeed':.5,'Bee Attack':2.}
PERCENT=set(WEIGHTS)-{'Player Movespeed','Bee Attack'}
EMPTY={'','none','no amulet','no old amulet','없음','아뮬렛 없음'}


def clean(text):return re.sub(r'<[^>]*>','',text or '').strip()


def parse_stats(text):
    text=clean(text)
    if text.casefold() in EMPTY:return {'valid':bool(text),'empty':True,'stats':{},'unknown':[]}
    stats={};unknown=[]
    for line in text.splitlines():
        line=line.strip()
        if not line:continue
        m=re.fullmatch(r'\+\s*(\d+(?:\.\d+)?)\s*(%)?\s+(.+?)\s*',line)
        label=next((k for k in WEIGHTS if m and k.casefold()==m[3].casefold()),None)
        if not m or label is None or bool(m[2])!=(label in PERCENT) or label in stats:
            unknown.append(line);continue
        value=float(m[1])
        if not math.isfinite(value) or value>10000:unknown.append(line);continue
        stats[label]=value
    return {'valid':bool(stats) and not unknown,'empty':False,'stats':stats,'unknown':unknown}


def compare_amulets(old_text,new_text,settings=None):
    old=parse_stats(old_text);new=parse_stats(new_text);weights=dict(WEIGHTS)
    custom=(settings or {}).get('ant_amulet_stat_weights',{})
    for key,value in (custom.items() if isinstance(custom,dict) else ()):
        if key in weights and type(value) in (int,float) and math.isfinite(value) and 0<=value<=100:
            weights[key]=float(value)
    old_score=sum(weights[k]*v for k,v in old['stats'].items())
    new_score=sum(weights[k]*v for k,v in new['stats'].items())
    report={'policy':'mixed_gathering_v1','weights':weights,'old':old,'new':new,
            'old_score':round(old_score,4),'new_score':round(new_score,4),'choice':'keep'}
    if not old['valid'] or not new['valid'] or new['empty']:
        report['reason']='수치 해석 불확실 · 기존 아뮬렛 유지'
    elif old['empty']:
        report.update(choice='replace',reason='기존 아뮬렛 없음 · 새 아뮬렛 선택')
    else:
        delta=[new['stats'].get(k,0)-old['stats'].get(k,0) for k in set(old['stats'])|set(new['stats'])]
        if all(x>=0 for x in delta) and any(x>0 for x in delta):
            report.update(choice='replace',reason='모든 수치가 같거나 개선 · 새 아뮬렛 선택')
        elif all(x<=0 for x in delta):report['reason']='기존 수치가 같거나 우수 · 기존 아뮬렛 유지'
        elif new_score>old_score+1e-7:report.update(choice='replace',reason='채집용 가중 점수 우세 · 새 아뮬렛 선택')
        else:report['reason']='채집용 가중 점수 동률/기존 우세 · 기존 아뮬렛 유지'
    return report


def reward_modal_visible(r):
    root=r.child(r.sg,'RewardsPopUp',True)
    return root is not None and r.visible(root)


def read_ant_reward(r):
    """Bind Old/New and exact buttons to one visible Ant-specific reward modal."""
    root=r.child(r.sg,'RewardsPopUp',True)
    if root is None or not r.visible(root):return None
    title=r.path(root,'AmuletFrame','Title',optional=True)
    if title is None or not r.visible(title):return None
    title_text=clean(r.text(title))
    if not re.fullmatch(r'(?:Bronze|Silver|Gold|Diamond|Supreme) Ant Amulet',title_text,re.I):return None
    result={'title':title_text,'old_text':'','new_text':'','buttons':{},'error':''}
    for key,name in (('old_text','InfoOld'),('new_text','InfoNew')):
        obj=r.path(root,'AmuletFrame',name,optional=True)
        if obj is None or not r.visible(obj):result['error']='아뮬렛 비교 수치 영역 미확인'
        else:result[key]=r.text(obj)
    header=r.path(root,'Title',optional=True)
    result['header']=r.text(header) if header and r.visible(header) else ''
    for choice,name,expected in (('keep','NoButton','keep old'),('replace','YesButton','replace')):
        obj=r.child(root,name,True)
        if obj and r.visible(obj) and clean(r.text(obj)).casefold()==expected:
            button=r.button('RewardsPopUp',name)
            if button:result['buttons'][choice]=button
    if set(result['buttons'])!={'keep','replace'}:result['error']='아뮬렛 선택 버튼 미확인'
    raw=json.dumps([result[k] for k in ('title','header','old_text','new_text')],ensure_ascii=False)
    result['signature']=hashlib.sha256(raw.encode()).hexdigest()
    return result
