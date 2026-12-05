"""Deterministic motion simulation; never connects to a game or sends input."""
import unittest
from unittest.mock import patch

from bss_input import movement_keys
from bss_navigation import walk_segment
from bss_macro import Stopped
from test_bss_gathering import FIELD,IDENTITY
import test_bss_gathering as gathering_tests


class World:
    def __init__(self):
        self.now=0.;self.position=[0.,13.,0.];self.keys=set();self.events=[]
        self.samples=0;self.ui_at=float('inf');self.dead_at=float('inf')
        self.respawn_at=float('inf');self.stop_at=float('inf');self.slow=False

    def clock(self):return self.now

    def move(self,keys):
        self.keys=set(keys);self.events.append((self.now,set(keys)))

    def wait(self,seconds):
        self.check()
        dx=('d' in self.keys)-('a' in self.keys)
        dz=('s' in self.keys)-('w' in self.keys)
        length=max(1,(dx*dx+dz*dz)**.5)
        self.position[0]+=dx/length*16*seconds
        self.position[2]+=dz/length*16*seconds
        self.now+=seconds;self.check()

    def check(self):
        if self.now>=self.stop_at:raise Stopped('F6')

    def observe(self):
        self.samples+=1
        if self.slow:self.now+=.2
        return {'health':0 if self.now>=self.dead_at else 100,
                'root':2 if self.now>=self.respawn_at else 1,
                'blocked':self.now>=self.ui_at,'position':tuple(self.position),
                'camera':{'rotation':IDENTITY,'viewport':(1920,1080)}}

    def walk(self,target=(24,13,0),**kwargs):
        return walk_segment(FIELD,target,observe=self.observe,move=self.move,
                            wait=self.wait,check=self.check,clock=self.clock,**kwargs)


class SmoothWalkTests(unittest.TestCase):
    def test_continuous_keys_with_fresh_feedback_instead_of_repeated_pulses(self):
        w=World();self.assertEqual(w.walk(),'budget')
        self.assertEqual([keys for _,keys in w.events],[{'d'},set()])
        self.assertGreater(w.samples,15)
        self.assertGreater(w.position[0],12)
        self.assertFalse(w.keys)

    def test_short_target_brakes_at_arrival_without_overshoot(self):
        w=World();self.assertEqual(w.walk((5,13,0)),'arrived')
        self.assertGreaterEqual(w.position[0],3.4)
        self.assertLess(w.position[0],5)
        self.assertFalse(w.keys)

    def test_ui_death_and_character_change_interrupt_within_one_feedback_tick(self):
        for attribute,result in [('ui_at','ui'),('dead_at','dead'),('respawn_at','respawn')]:
            with self.subTest(attribute=attribute):
                w=World();setattr(w,attribute,.16)
                self.assertEqual(w.walk(),result)
                self.assertLessEqual(w.now,.201)
                self.assertFalse(w.keys)

    def test_f6_and_reader_failure_always_release_keys(self):
        w=World();w.stop_at=.12
        with self.assertRaises(Stopped):w.walk()
        self.assertFalse(w.keys)
        w=World();base=w.observe
        def failing():
            if w.now>=.12:raise OSError('read failed')
            return base()
        w.observe=failing
        with self.assertRaises(OSError):w.walk()
        self.assertFalse(w.keys)

    def test_slow_observation_does_not_start_blind_walk(self):
        w=World();w.slow=True
        self.assertEqual(w.walk(),'slow_read')
        self.assertEqual(w.events,[(.2,set())])
        self.assertEqual(w.position[0],0)

    def test_new_hazard_or_field_exit_stops_motion(self):
        w=World()
        self.assertEqual(w.walk(allowed=lambda *_:w.now<.16),'unsafe')
        self.assertFalse(w.keys)
        w=World();w.position[0]=45
        self.assertEqual(w.walk(),'outside');self.assertFalse(w.keys)

    def test_steering_hysteresis_avoids_diagonal_key_chatter(self):
        previous={'d','w'}
        for forward in [.34,.36,.33,.37]:
            previous=movement_keys((0,13,0),(10,13,-forward*10),IDENTITY,previous)
            self.assertEqual(previous,{'d','w'})
        self.assertEqual(movement_keys((0,13,0),(10,13,-1),IDENTITY,previous),{'d'})
        self.assertEqual(movement_keys((0,13,0),(-10,13,0),IDENTITY,{'d'}),{'a'})

    def test_runner_uses_feedback_path_and_collects_while_moving(self):
        r=gathering_tests.GatherIntegrationTests().runner();w=World()
        r.reader.walking_observation=w.observe;r.reader.monsters=lambda:[]
        r.controls.movement=w.move;r.check=w.check;r.wait=w.wait;r.last_click=-1
        r.nearby_tokens=lambda *_:[{'id':1,'position':(24,13,0)}]
        with patch('time.monotonic',w.clock):r.gather(r.snapshot,'Spider Field')
        self.assertGreater(w.samples,15)
        self.assertEqual(w.events[1][1],{'d'})
        self.assertTrue(all(keys for _,keys in w.events[1:-1]),'No key release between chained targets')
        self.assertEqual(w.events[-1][1],set())
        self.assertGreater(r.walk_feedback['chained_targets'],0)
        self.assertGreater(r.controls.clicks,1)
        self.assertEqual(r.walk_feedback['mode'],'feedback')
        self.assertFalse(w.keys);self.assertFalse(r.teleports)


if __name__=='__main__':unittest.main()
