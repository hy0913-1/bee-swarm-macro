"""Real worker timing with fake sensors/keys only: never attaches to Roblox."""
from copy import deepcopy
import threading
import time
import unittest
from types import SimpleNamespace

from bss_continuous_walk import ContinuousWalk
from bss_reader import Respawning, TransientObservation
from bss_gathering import WalkingBlocked


IDENTITY=(1,0,0,0,1,0,0,0,1)
FIELD=dict(position=(0,10,0),size=(320,1,320),rotation=IDENTITY,address=1)


def plan():
    return dict(name='Test Field',field=FIELD,tokens=[dict(id=1,position=(120,13,0))],
                monsters=[],flowers=None,obstacles=[],token_radius=150,max_health=100,
                retreat_ratio=.25,safe_distance=12,evade_trigger=25,avoid_monsters=True)


class Sensor:
    def __init__(self):
        self.keys=set();self.events=[];self.closed=False;self.samples=0
        self.sample=dict(root=1,health=100,blocked=False,position=(0,13,0),
                         camera=dict(rotation=IDENTITY,viewport=(1920,1080)))
        self.failure=None;self.block=False;self.entered=threading.Event();self.resume=threading.Event()
        self.t0=time.monotonic();self.owner=None

    def observe(self):
        self.owner=threading.get_ident();self.samples+=1
        if self.failure:raise self.failure
        if self.block:
            self.entered.set();self.resume.wait(3)
        # Simulated constant-speed player. Main planner never updates this.
        sample=deepcopy(self.sample)
        if sample['position']==(0,13,0):
            sample['position']=(min(90,(time.monotonic()-self.t0)*16),13,0)
        return sample

    def tokens(self,tokens):return tokens
    def monsters(self,monsters):return monsters
    def move(self,keys):
        self.keys=set(keys);self.events.append((time.monotonic(),set(keys)))
    def close(self):self.closed=True


class ContinuousTests(unittest.TestCase):
    def until(self,predicate,timeout=1.):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if predicate():return
            time.sleep(.005)
        self.fail('worker condition timed out')

    def start(self,**kwargs):
        sensor=Sensor();motion=ContinuousWalk(lambda:sensor,**kwargs)
        self.addCleanup(motion.close);self.addCleanup(sensor.resume.set)
        motion.submit(plan());self.until(lambda:bool(sensor.keys))
        return motion,sensor

    def test_slow_main_snapshot_has_no_periodic_1_6_second_key_release(self):
        motion,sensor=self.start()
        # Reproduces the old boundary: no main-thread updates for 1.8 seconds.
        time.sleep(1.8)
        motion.raise_if_failed()
        self.assertEqual([keys for _,keys in sensor.events],[{'d'}])
        self.assertGreater(sensor.samples,30)
        self.assertNotEqual(sensor.owner,threading.get_ident())
        motion.close()
        self.assertFalse(sensor.keys);self.assertTrue(sensor.closed)

    def test_replacing_same_field_plan_keeps_key_held(self):
        motion,sensor=self.start()
        for _ in range(6):
            motion.submit(plan());time.sleep(.05)
        self.assertEqual([keys for _,keys in sensor.events],[{'d'}])

    def test_plan_expiry_pauses_and_fresh_plan_resumes(self):
        motion,sensor=self.start(lease=.15)
        self.until(lambda:not sensor.keys)
        self.assertEqual(motion.status()['reason'],'plan_expired')
        motion.submit(plan());self.until(lambda:bool(sensor.keys))
        motion.raise_if_failed()

    def test_stuck_read_is_stopped_by_independent_watchdog_and_cannot_repress(self):
        motion,sensor=self.start(sensor_timeout=.12)
        sensor.block=True;self.assertTrue(sensor.entered.wait(1))
        self.until(lambda:not sensor.keys,timeout=.5)
        with self.assertRaises(TransientObservation):motion.raise_if_failed()
        stopped=len(sensor.events)
        motion.close();sensor.resume.set();motion.worker.join(1)
        self.assertFalse(sensor.keys)
        self.assertFalse(any(keys for _,keys in sensor.events[stopped:]))
        self.assertTrue(sensor.closed)

    def test_stop_during_read_prevents_late_input(self):
        motion,sensor=self.start()
        sensor.block=True;self.assertTrue(sensor.entered.wait(1))
        motion.close();stopped=len(sensor.events)
        sensor.resume.set();motion.worker.join(1)
        self.assertFalse(sensor.keys)
        self.assertFalse(any(keys for _,keys in sensor.events[stopped:]))

    def test_ui_damage_and_nearby_monster_pause_for_new_plan(self):
        for mode in ('ui','damage','monster'):
            with self.subTest(mode=mode):
                motion,sensor=self.start()
                if mode=='ui':sensor.sample['blocked']=True
                elif mode=='damage':sensor.sample['health']=95
                else:
                    p=plan();p['monsters']=[dict(id=2,position=(3,13,0),health=100,radius=3)]
                    motion.submit(p)
                self.until(lambda:not sensor.keys)
                self.assertEqual(motion.status()['reason'],mode)
                motion.raise_if_failed();motion.close()

    def test_dead_respawn_outside_and_reader_failure_release(self):
        for changes,error in [({'health':0},Respawning),({'root':2},Respawning),
                              ({'position':(500,13,0)},WalkingBlocked),({},ValueError)]:
            with self.subTest(changes=changes):
                motion,sensor=self.start()
                if changes:sensor.sample.update(changes)
                else:sensor.failure=ValueError('read failed')
                self.until(lambda:motion.failure is not None)
                with self.assertRaises(error):motion.raise_if_failed()
                self.assertFalse(sensor.keys);motion.close()

    def test_partial_keydown_failure_still_releases(self):
        sensor=Sensor();base=sensor.move
        def fail(keys):
            base(keys)
            if keys:raise ValueError('partial SendInput')
        sensor.move=fail
        motion=ContinuousWalk(lambda:sensor);self.addCleanup(motion.close)
        motion.submit(plan());self.until(lambda:sensor.closed)
        self.assertFalse(sensor.keys)

    def test_main_actions_close_motion_before_input(self):
        from bss_macro import Runner
        r=Runner.__new__(Runner);events=[]
        class Motion:
            def close(self):events.append('close')
            def status(self):return {}
        r.continuous_walk=Motion()
        r.check=lambda:events.append('check')
        r.wait=lambda _:None
        class Controls:
            def key(self,key,down):events.append(('key',down))
        r.controls=Controls();r.tap('e')
        self.assertEqual(events[0],'close')
        self.assertIsNone(r.continuous_walk)

    def test_real_gather_branch_reuses_worker_instead_of_bounded_segments(self):
        from test_bss_gathering import GatherIntegrationTests
        r=GatherIntegrationTests().runner()
        sensor=Sensor();r.motion_factory=lambda:sensor
        self.addCleanup(r.stop_continuous_walk)
        r.snapshot['fields']['Spider Field']=FIELD
        r.settings['token_walk_radius']=150
        r.nearby_tokens=lambda *_:plan()['tokens']
        r.walker.next_target=lambda *a,**kw:self.fail('main thread should not steer')
        r.gather_click=lambda _:None
        r.gather(r.snapshot,'Spider Field')
        worker=r.continuous_walk
        self.until(lambda:bool(sensor.keys))
        r.gather(r.snapshot,'Spider Field')
        self.assertIs(r.continuous_walk,worker)
        self.assertEqual([keys for _,keys in sensor.events],[{'d'}])
        r.stop_walking();self.assertFalse(sensor.keys)


class MonsterSensorTests(unittest.TestCase):
    def reader(self,health=100,human=True):
        from bss_reader import Reader
        r=Reader.__new__(Reader)
        r.off=lambda group,key:dict(Parent=1,Primitive=3,Health=2,AssemblyLinearVelocity=4)[key]
        r.proc=SimpleNamespace(ptr=lambda addr:{101:10,103:200}[addr])
        r.tree=SimpleNamespace(children=lambda _:([11] if human else []),class_name=lambda _:'Humanoid')
        r.read=lambda addr,fmt:((health,) if addr==13 else (1.,0.,0.))
        r.part=lambda _:dict(position=(3,13,4))
        return r

    def test_refreshes_known_root_and_keeps_threat_without_humanoid(self):
        monster=dict(id=100,name='Mantis',health=None,position=(0,13,0),radius=3)
        for human in (True,False):
            r=self.reader(human=human)
            result=r.walking_monsters([monster])
            self.assertEqual(result[0]['position'],(3,13,4))
            self.assertEqual(result[0]['health'],100 if human else None)
            self.assertEqual(monster['position'],(0,13,0))

    def test_dead_roots_removed_and_invalid_reads_not_hidden(self):
        monster=dict(id=100,position=(0,13,0))
        self.assertEqual(self.reader(health=0).walking_monsters([monster]),[])
        with self.assertRaises(TransientObservation):
            self.reader(health=float('nan')).walking_monsters([monster])


if __name__=='__main__':unittest.main()
