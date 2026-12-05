import math
import time
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from bss_gathering import contains
from bss_mondo import MondoLootTracker
from bss_mondo_fight import MondoFight, live_mondo, mondo_decision, fight_waypoint
from bss_progression import Decision
from bss_macro import Runner, Stopped
from package_bss_friend import friend_config


def state(**changes):
    field={'position':(0,10,0),'size':(100,1,100)}
    boss={'id':7,'name':'Mondo Chick (Lvl 8)','health':1000,'position':(0,13,0),
          'velocity':(0,0,0),'radius':7}
    result=dict(health=100,max_health=100,hive={'bees':25},fields={'Mountain Top Field':field},
                position=(25,13,0),monsters=[boss],mondo={'id':7,'alive':True},dialogue=None,shop=None,
                camera={'rotation':(1,0,0,0,1,0,0,0,1),'viewport':(1920,1080)})
    result.update(changes)
    return result


class EncounterPolicyTests(unittest.TestCase):
    def test_friend_default_fights_but_owner_default_does_not(self):
        self.assertTrue(friend_config({})['mondo_fight_enabled'])
        self.assertIsNone(MondoFight().choose(state(),0,{}))
        self.assertEqual(MondoFight().choose(state(),0,{'mondo_fight_enabled':True}).kind,'mondo_fight')

    def test_dead_boss_wrong_field_and_insufficient_bees_cannot_start_fight(self):
        cfg={'mondo_fight_enabled':True}
        for change in ('dead','elsewhere','bees'):
            s=state()
            if change=='dead':s['monsters'][0]['health']=0
            elif change=='elsewhere':s['monsters'][0]['position']=(1000,13,0)
            else:s['hive']['bees']=24
            self.assertIsNone(MondoFight().choose(s,0,cfg))

    def test_conversion_is_deferred_but_recovery_and_blocking_ui_have_priority(self):
        cfg={'mondo_fight_enabled':True};f=MondoFight();s=state()
        self.assertEqual(mondo_decision(Decision('convert'),s,0,cfg,f,False).kind,'mondo_fight')
        f.entered=True
        self.assertEqual(mondo_decision(Decision('recover'),s,1,cfg,f,False).kind,'recover')
        self.assertFalse(f.entered)
        self.assertEqual(mondo_decision(Decision('dialogue'),s,2,cfg,f,False).kind,'dialogue')
        self.assertEqual(mondo_decision(Decision('gather'),dict(s,shop={'open':True}),3,cfg,f,False).kind,'gather')

    def test_damage_progress_resets_timer_and_stall_blocks_same_spawn(self):
        cfg={'mondo_fight_enabled':True};f=MondoFight();s=state()
        f.choose(s,0,cfg)
        f.entered=True
        for tick in range(1,85):f.choose(s,tick,cfg)
        s['monsters'][0]['health']=900
        self.assertIsNotNone(f.choose(s,85,cfg))
        for tick in range(86,175):f.choose(s,tick,cfg)
        self.assertIsNone(f.choose(s,175,cfg))
        self.assertEqual(f.phase,'retry_wait')
        s['monsters'][0]['health']=800
        self.assertIsNone(f.choose(s,176,cfg))
        f.choose(dict(s,monsters=[]),177,cfg)
        self.assertIsNone(f.choose(s,178,cfg),'one missing frame must not unblock a stalled boss')
        s['monsters'][0]['id']=8
        self.assertIsNotNone(f.choose(s,179,cfg))

    def test_unknown_health_has_total_timeout_instead_of_false_damage_claim(self):
        cfg={'mondo_fight_enabled':True};f=MondoFight();s=state();s['monsters'][0]['health']=None
        self.assertIsNotNone(f.choose(s,0,cfg))
        f.entered=True
        for tick in range(1,601):self.assertIsNotNone(f.choose(s,tick,cfg))
        self.assertIsNone(f.choose(s,601,cfg))
        self.assertEqual(f.phase,'retry_wait')

    def test_recovery_and_respawn_time_do_not_consume_combat_budget(self):
        cfg={'mondo_fight_enabled':True,'mondo_fight_timeout':30};f=MondoFight();s=state()
        f.choose(s,0,cfg);f.entered=True
        for t in range(1,12):f.choose(s,t,cfg)
        before=f.active_seconds
        for t in (12,100,300,601):mondo_decision(Decision('recover'),s,t,cfg,f,False)
        self.assertIsNotNone(f.choose(s,602,cfg));self.assertEqual(f.active_seconds,before)
        self.assertNotEqual(f.phase,'timeout')

    def test_retry_wait_is_bounded_and_does_not_permanently_skip_first_stall(self):
        cfg={'mondo_fight_enabled':True,'mondo_no_damage_seconds':3,'mondo_retry_delay':30,'mondo_retry_limit':2}
        f=MondoFight();s=state();f.choose(s,0,cfg)
        for attempt,start in enumerate((0,35,70)):
            if start:self.assertIsNotNone(f.choose(s,start,cfg))
            f.entered=True
            for t in range(start+1,start+5):f.choose(s,t,cfg)
            if attempt<2:
                self.assertEqual(f.phase,'retry_wait')
                self.assertIsNone(f.choose(s,start+10,cfg))
            else:self.assertEqual(f.phase,'no_health_progress')

    def test_travel_or_another_boss_does_not_trigger_false_no_damage_timeout(self):
        cfg={'mondo_fight_enabled':True};f=MondoFight();s=state(position=(1000,13,0))
        f.choose(s,0,cfg)
        self.assertIsNotNone(f.choose(s,200,cfg));self.assertEqual(f.no_damage_active,0)

    def test_fight_to_loot_then_original_quest_uses_existing_loot_lifecycle(self):
        cfg={'mondo_fight_enabled':True};f=MondoFight();loot=MondoLootTracker();s=state()
        loot.observe(s['mondo'],[],0)
        base=Decision('gather','Spider Field','quest')
        self.assertEqual(mondo_decision(base,s,0,cfg,f,False).kind,'mondo_fight')
        s.update(monsters=[],mondo={'id':7,'alive':False})
        tokens=[{'id':11,'position':(2,13,0)}]
        ready=loot.observe(s['mondo'],tokens,1)
        self.assertTrue(ready)
        self.assertEqual(mondo_decision(base,s,1,cfg,f,ready).kind,'mondo_walk')
        loot.begin(1);ready=loot.observe(None,tokens,42)
        self.assertEqual(mondo_decision(base,s,42,cfg,f,ready),base)


class GeometryTests(unittest.TestCase):
    def test_ring_stays_inside_field_and_does_not_select_boss_body(self):
        s=state();field=s['fields']['Mountain Top Field'];boss=s['monsters'][0]
        for pos in [(25,13,0),(-30,13,0),(0,13,1),(200,13,0)]:
            p=fight_waypoint(field,pos,boss,s['monsters'])
            self.assertTrue(contains(field,p,margin=4))
            self.assertAlmostEqual(math.hypot(p[0],p[2]),22)
            if pos==(25,13,0):self.assertGreater(p[0],0,'do not cross the boss to reach the opposite orbit')

    def test_no_room_for_attack_ring_returns_no_target(self):
        s=state();field=dict(s['fields']['Mountain Top Field'],size=(10,1,10))
        self.assertIsNone(fight_waypoint(field,s['position'],s['monsters'][0],s['monsters']))


class FightInputTests(unittest.TestCase):
    def runner(self):
        r=Runner.__new__(Runner);r.settings={};r.check=Mock();r.wait=Mock();r.notify=Mock()
        r.mondo_fighter=MondoFight();r.mondo_fighter.boss_id=7;r.last_click=0
        r.controls=SimpleNamespace(movement=Mock(),click=Mock(return_value=True))
        r.reader=SimpleNamespace(sg=0,child=lambda *args:0,visible=lambda *args:False)
        r.teleport=Mock();r.snapshot=state();r.state=lambda:r.snapshot
        return r

    def test_walking_fight_releases_keys_without_repeated_teleports(self):
        r=self.runner()
        for _ in range(3):r.fight_mondo(r.snapshot)
        r.teleport.assert_not_called();self.assertTrue(r.controls.click.called)
        self.assertEqual(r.controls.movement.call_args.args,(set(),))
        self.assertTrue(r.controls.click.call_args.kwargs['valid']())

    def test_travel_once_then_recover_allows_one_reentry(self):
        r=self.runner();s=state(position=(200,13,0))
        def arrive(point):r.snapshot['position']=point
        r.teleport.side_effect=arrive
        r.fight_mondo(s);r.fight_mondo(r.snapshot)
        self.assertEqual(r.teleport.call_count,1)
        r.mondo_fighter.entered=False # recovery branch in mondo_decision
        r.fight_mondo(s)
        self.assertEqual(r.teleport.call_count,2)

    def test_ui_low_health_and_lost_field_prevent_attack(self):
        for changes in ({'dialogue':{'open':True}},{'shop':{'open':True}},{'health':20}):
            r=self.runner();r.fight_mondo(state(**changes))
            r.controls.click.assert_not_called();r.teleport.assert_not_called()
        r=self.runner();r.mondo_fighter.entered=True
        r.fight_mondo(state(position=(0,-20,0)))
        self.assertEqual(r.mondo_fighter.phase,'left_field')
        r.teleport.assert_not_called();r.controls.click.assert_not_called()

    def test_stop_during_walking_always_releases_keys(self):
        r=self.runner();r.wait.side_effect=Stopped('F6')
        with self.assertRaises(Stopped):r.fight_mondo(r.snapshot)
        self.assertEqual(r.controls.movement.call_args.args,(set(),))
        r.controls.click.assert_not_called()


if __name__=='__main__':unittest.main()
