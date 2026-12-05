"""Independent token utility policies inspired by observed profile concepts.

Not a recovered Revolution algorithm. Unknown buff duration is never treated
as a percentage, and first-seen age is never treated as token lifetime.
"""
import math
import re


def canonical(name):return re.sub('[^a-z0-9]','',str(name).lower())


WEIGHTS={'ticket':18,'starjelly':45,'mythic':60,'mythicegg':60,'diamond':30,
         'tokenlink':30,'focus':12,'melody':18,'inspire':14,'babylove':20,'rage':8,
         'redboost':10,'blueboost':10,'honey':1,'oil':16,'enzymes':16,'glue':16,'glitter':18,
         'bearmorph':24,'haste':12,'bomb':9,'bluebomb':9,'redbomb':9,
         'inflateballoons':16,'frogs':16,'fuzzbombs':12,'targetpractice':16}
PROFILES={'mixed':{},'blue':{'blueboost':1.4,'inflateballoons':1.4,'frogs':1.3},
          'red':{'redboost':1.4,'rage':1.3,'targetpractice':1.5},
          'blue-eco':{'blueboost':1.3,'inflateballoons':1.2}}


def number(value):
    return value if type(value) in (int,float) and math.isfinite(value) else None


def remaining_ratio(buff):
    value=number(buff.get('remaining_ratio'))
    if value is not None and 0<=value<=1:return value
    value=number(buff.get('remaining_percent'))
    if value is not None and 0<=value<=100:return value/100
    left,total=number(buff.get('remaining_seconds')),number(buff.get('duration_seconds'))
    if left is not None and total is not None and total>0 and 0<=left<=total:return left/total
    match=re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s*%',buff.get('text',''))
    return float(match[1])/100 if match and float(match[1])<=100 else None


def token_policy(token,buffs,quests=(),profile='mixed'):
    name=token.get('type','Unknown');key=canonical(name)
    weight=WEIGHTS.get(key,0)*PROFILES.get(profile,{}).get(key,1)
    required=any(not task.done and key and key!='unknown' and 'token' in task.text.casefold()
                 and key in canonical(task.text) for q in quests for task in q.tasks)
    values=(buffs or {}).get('values',{}) if (buffs or {}).get('verified',True) else {}
    buff=next((v for k,v in values.items() if canonical(k)==key),None)
    collect=True;reason='base'
    if buff is not None:
        ratio=remaining_ratio(buff)
        if key in ('melody','babylove','inspire'):
            if ratio is not None:
                if key in ('melody','babylove') and ratio>.3:
                    collect=False;weight*=.15;reason='buff_sufficient'
                else:weight*=1+max(0,.3-ratio)*3;reason='buff_expiring'
            else:weight*=.4;reason='buff_duration_unknown'
        if key=='focus':
            stacks=number(buff.get('stacks'))
            match=re.search(r'(?:^|[x×\s])(\d+)(?:\D|$)',buff.get('text',''))
            if stacks is None and match:stacks=int(match[1])
            if stacks is not None and stacks>=10:
                weight*=.25 if ratio is None else .25+max(0,.5-ratio)*3
                reason='focus_max_stacks'
    if required:collect=True;weight+=12;reason='quest_token'
    return {'priority':min(60,max(0,weight)),'collect':collect,'quest_required':required,
            'policy_reason':reason,'hive_profile':profile if profile in PROFILES else 'mixed'}


def token_cost(token,position,neighbors,density=0):
    """Lower is better. All spatial/safety filtering happens before scoring."""
    p=token['position'];distance=math.hypot(p[0]-position[0],p[2]-position[2])
    weight=number(token.get('priority')) or 0
    cluster=sum(1 for other in neighbors if other['id']!=token['id']
                and math.hypot(p[0]-other['position'][0],p[2]-other['position'][2])<=8)
    # Bound cluster utility so a distant pile cannot outweigh any travel cost.
    cost=distance/(1+min(60,max(0,weight))/8)-min(4,cluster)*.7-density*12
    remaining=number(token.get('remaining_seconds'))
    if remaining is not None:
        if remaining<=distance/16+.25:return math.inf
        cost-=min(2,2/max(.5,remaining-distance/16))
    return cost
