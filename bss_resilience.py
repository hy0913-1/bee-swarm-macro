"""Bounded local recovery policy. Never turns unknown exceptions into retries."""
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class RecoveryPlan:
    category:str
    attempt:int
    delay:float
    field:str=''


class RecoveryBudget:
    def __init__(self):
        self.events=[];self.by_issue=defaultdict(list);self.last={};self.total=0

    def plan(self,exc,decision,now):
        from bss_reader import TransientObservation
        from bss_input import Retryable
        from bss_gathering import WalkingBlocked
        from kl_coordinates import MemoryReadError
        kind=getattr(decision,'kind','observe');target=getattr(decision,'target','')
        # A failed payment/craft must be reconciled by its durable journal,
        # not by replaying an action which might already have committed.
        if kind in ('shop','purchase_goal','gear_purchase','gear_blender','manual_equipment','item_action') and not (
                isinstance(exc,TransientObservation) and exc.category=='ui_close'):
            return None
        if isinstance(exc,MemoryReadError) and exc.transient:category='memory'
        elif isinstance(exc,TransientObservation):category=exc.category
        elif isinstance(exc,WalkingBlocked):category='walk'
        elif isinstance(exc,Retryable):
            category='focus' if '전면' in str(exc) else 'input'
        else:return None
        self.events=[t for t in self.events if now-t<900]
        key=(category,kind,target)
        recent=[t for t in self.by_issue[key] if now-t<(90 if category=='memory' else 1800)]
        if len(self.events)>=8 or len(recent)>=3:
            self.last={'phase':'exhausted','category':category,'message':str(exc),'total':self.total}
            return None
        attempt=len(recent)+1
        self.by_issue[key]=recent+[now];self.events.append(now);self.total+=1
        self.last={'phase':'recovering','category':category,'attempt':attempt,'message':str(exc),'total':self.total}
        return RecoveryPlan(category,attempt,(1,3,10)[attempt-1],target if kind=='gather' else '')

    def recovered(self):
        self.last=dict(self.last,phase='recovered')
