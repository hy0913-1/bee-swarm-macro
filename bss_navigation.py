"""Conservative walking checks. Bounding boxes are obstacles, never floor proof."""
import math
import time
from bss_gathering import contains,flat_distance


def walk_segment(field,target,*,observe,move,wait,check,allowed=None,on_tick=None,
                 clock=None,duration=.8,retarget=None,target_valid=None):
    """Walk with fresh feedback, retaining unchanged keys inside a bounded segment.

    No process/input dependency: callbacks supply observations and key changes.
    Slow planners run only after finally releases movement. Never hold a key
    across an unbounded snapshot, target change, UI action or missing sensor.
    """
    from bss_input import movement_keys
    clock=clock or time.monotonic
    deadline=clock()+min(2,max(0,duration));previous=set();root=None
    try:
        for _ in range(80):
            if clock()>=deadline:return 'budget'
            check()
            started=clock();sample=observe()
            if clock()-started>.15 or clock()>=deadline:return 'slow_read'
            if sample['health']<=0:return 'dead'
            if sample.get('blocked'):return 'ui'
            if root is None:root=sample['root']
            elif sample['root']!=root:return 'respawn'
            position=sample['position']
            if not contains(field,position,margin=-12):return 'outside'
            arrived=flat_distance(position,target)<=1.6
            valid=target_valid is None or target_valid()
            if arrived or not valid:
                if retarget is None:return 'arrived' if arrived else 'missing'
                planned=clock();next_point=retarget(sample)
                if clock()-planned>.15 or clock()>=deadline:return 'slow_plan'
                check()
                if next_point is None:return 'arrived' if arrived else 'missing'
                target=tuple(next_point)
                if flat_distance(position,target)<=1.6:return 'arrived'
            if not contains(field,target,margin=0):return 'unsafe'
            if allowed is not None and not allowed(sample,target):return 'unsafe'
            distance=flat_distance(position,target)
            if distance<=1.6:return 'arrived'
            keys=movement_keys(position,target,sample['camera']['rotation'],previous)
            if keys!=previous:
                check();move(keys);previous=keys
            if on_tick is not None and distance>=5:on_tick(sample)
            wait(min(.04,max(.001,deadline-clock()),max(.005,(distance-1.6)/70)))
        return 'budget'
    finally:
        move(set())


class WalkingRoutes:
    def __init__(self,field,obstacles,padding=1.5):
        self.field,self.obstacles,self.padding=field,obstacles,padding

    def __call__(self,start,end):
        if not contains(self.field,end,margin=3):return False
        for box in self.obstacles:
            x,_,z=box['position'];sx,_,sz=box['size']
            hx,hz=sx/2+self.padding,sz/2+self.padding
            dx,dz=start[0]-x,start[2]-z
            px,pz=hx-abs(dx),hz-abs(dz)
            touching=px>0 and pz>0
            if touching:
                # Escape toward the nearest face. Mesh/wedge bounds can also
                # enclose empty space, so allow outward escape from those
                # bounds without ever permitting a route into/through them.
                if min(px,pz)>2 and not box.get('bounds_only'):return False
                if px<=pz:
                    if dx*(end[0]-start[0])<=0 or abs(end[0]-x)<hx:return False
                else:
                    if dz*(end[2]-start[2])<=0 or abs(end[2]-z)<hz:return False
                continue
            # Segment/open-box intersection: constant work per obstacle, even
            # for long routes. Touching a boundary alone is not entering it.
            enter,leave=0.,1.
            for origin,delta,half in ((dx,end[0]-start[0],hx),(dz,end[2]-start[2],hz)):
                if abs(delta)<1e-12:
                    if abs(origin)>=half:break
                else:
                    a,b=sorted(((-half-origin)/delta,(half-origin)/delta))
                    enter,leave=max(enter,a),min(leave,b)
                    if enter>=leave:break
            else:
                if enter<leave:return False
        return True
