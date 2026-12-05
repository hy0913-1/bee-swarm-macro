"""Field-contained corner selection; this module never sends game inputs."""
import math
from bss_gathering import local_point,flat_distance
from bss_survival import clearance


class CornerKite:
    def __init__(self,field,margin=10,trigger=22,minimum_interval=1.2):
        rx,rz=field['size'][0]/2-margin,field['size'][2]/2-margin
        self.corners=[]
        if min(rx,rz)>2:
            for x,z in ((-rx,-rz),(rx,rz),(-rx,rz),(rx,-rz)):
                px,_,pz=local_point(field,x,z)
                self.corners.append((px,field['position'][1]-field['size'][1]/2+3,pz))
        self.trigger,self.minimum_interval=trigger,minimum_interval
        self.index=None
        self.last_switch=-math.inf
        self.switches=0

    def destination(self,own,monsters,now):
        if not monsters or not self.corners:return None
        danger=min(min(clearance(own,m),clearance(own,m,.5)) for m in monsters)
        if self.index is not None and danger>=self.trigger:return None
        if now-self.last_switch<self.minimum_interval:return None
        choices=[]
        for i,p in enumerate(self.corners):
            if i==self.index or flat_distance(own,p)<8:continue
            safety=min(min(clearance(p,m),clearance(p,m,.5)) for m in monsters)
            if safety>=self.trigger:
                choices.append((i,p,safety,flat_distance(own,p)))
        if not choices:return None
        i,p,_,_=max(choices,key=lambda c:(c[2],c[3]))
        self.index=i;self.last_switch=now;self.switches+=1
        return p

    def threatened(self,own,monsters):
        return bool(monsters) and min(min(clearance(own,m),clearance(own,m,.5)) for m in monsters)<self.trigger
