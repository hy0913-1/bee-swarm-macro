"""Pure conditional hover lifecycle. A missing enemy is not claimed as a kill."""
from bss_gathering import contains
import re


def field_monsters(state,name):
    field=state['fields'][name]
    return [m for m in state.get('monsters',[]) if m.get('health')!=0
            and contains(field,m['position'],margin=-8,height=22)]


class MobHover:
    def __init__(self,field,position,now,height=9):
        x,_,z=position if contains(field,position,margin=4) else field['position']
        self.landing=(x,field['position'][1]-field['size'][1]/2+3,z)
        self.target=(x,self.landing[1]+height,z)
        self.started=self.progress_at=now
        self.health={}
        self.empty_since=None
        self.monster_types=set()
        self.activation_until=0
        self.activation_after=now+2
        self.activation_attempts=0
        self.seen_ids=set()
        self.confirmed_dead=set()

    def pose(self,monsters,timers,now):
        """At most two brief ground activations, only before any enemy is seen."""
        if monsters or self.monster_types:
            self.activation_until=0
            return self.target
        ready=any(t.get('remaining') is None or t['remaining']<=5 for t in timers)
        if ready and now>=self.activation_after and self.activation_attempts<2:
            self.activation_attempts+=1
            self.activation_until=now+.9
            self.activation_after=now+5
        return self.landing if now<self.activation_until else self.target

    def observe(self,monsters,now,spawn_timers=None,dead_ids=()):
        self.confirmed_dead.update(dead_ids)
        self.seen_ids.update(m['id'] for m in monsters)
        if now-self.started>=180:
            return 'timeout'
        if not monsters:
            known_types={t.get('monster_type') for t in spawn_timers or []}
            cooling=(bool(spawn_timers) and self.monster_types<=known_types
                     and all(t.get('remaining') is not None and t['remaining']>5 for t in spawn_timers))
            cooling=cooling or bool(self.seen_ids and self.seen_ids<=self.confirmed_dead)
            if cooling:
                if self.empty_since is None:self.empty_since=now
                return 'land' if now-self.empty_since>=1.5 else 'holding'
            self.empty_since=None
            return 'no_damage' if now-self.progress_at>=60 else 'holding'
        self.empty_since=None
        for m in monsters:
            if m.get('name'):self.monster_types.add(re.sub(r'\s*[\(\[].*','',m['name']).strip())
            hp=m.get('health')
            if hp is not None and (m['id'] not in self.health or hp<self.health[m['id']]):
                self.health[m['id']]=hp;self.progress_at=now
        if now-self.progress_at>=60:
            return 'no_damage'
        return 'holding'
