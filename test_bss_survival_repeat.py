import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace

from bss_gathering import contains
from bss_survival import supported_escape,MonsterAvoidance,FieldRisk
from bss_repeat import RepeatQuests,cooldown_seconds
from bss_progression import Quest,Task,Planner
from bss_macro import Runner
from test_bss_gathering import FIELD
from test_bss_survival import monster


class EscapeTests(unittest.TestCase):
    def ground(self):
        return {'position':(0,4.5,0),'size':(100,11,100)} # surface y=10

    def test_can_step_outside_field_when_floor_continues(self):
        self.assertFalse(contains(FIELD,(34,13,0),margin=0))
        self.assertTrue(supported_escape(FIELD,(25,13,0),(34,13,0),[self.ground()]))

    def test_unknown_ledge_or_wall_cannot_be_used_as_escape_route(self):
        self.assertFalse(supported_escape(FIELD,(25,13,0),(34,13,0),[]))
        wall={'position':(30,15,0),'size':(2,10,100)}
        self.assertFalse(supported_escape(FIELD,(25,13,0),(34,13,0),[self.ground(),wall]))
        low={'position':(0,-5,0),'size':(100,10,100)}
        self.assertFalse(supported_escape(FIELD,(25,13,0),(34,13,0),[low]))

    def test_escape_target_can_leave_field_without_being_forced_back_toward_mob(self):
        avoid=MonsterAvoidance();step=lambda start,end:supported_escape(FIELD,start,end,[self.ground()])
        target=avoid.target('Spider Field',FIELD,(25,13,0),[monster(x=18)],100,100,0,can_step=step)
        self.assertFalse(contains(FIELD,target.position,margin=0))
        self.assertTrue(step((25,13,0),target.position))

    def test_short_damage_burst_and_low_hp_trigger_field_cooldown(self):
        risk=FieldRisk();self.assertFalse(risk.observe('Pine',100,100,0))
        self.assertFalse(risk.observe('Pine',90,100,1))
        self.assertTrue(risk.observe('Pine',78,100,2))
        self.assertFalse(risk.observe('Bamboo',90,100,3))
        self.assertTrue(risk.observe('Bamboo',44,100,4))


class HealingConversionTests(unittest.TestCase):
    def runner(self):
        r=Runner.__new__(Runner);r.planner=Planner();r.recover_since=None
        r.wait=Mock();r.teleport=Mock();r.convert=Mock()
        return r

    def test_recovery_also_converts_partial_bag_and_keeps_conversion_until_empty(self):
        r=self.runner();s={'position':(0,3,0),'hive':{'position':(0,3,0)},'pollen':200}
        r.recover(s)
        r.convert.assert_called_once_with(s)
        self.assertTrue(r.planner.converting)

    def test_empty_bag_does_not_toggle_make_honey_during_healing(self):
        r=self.runner();r.recover({'position':(0,3,0),'hive':{'position':(0,3,0)},'pollen':0})
        r.convert.assert_not_called();r.wait.assert_called_once_with(.5)

    def test_recovery_refreshes_position_after_single_hive_trip(self):
        r=self.runner();s={'position':(100,3,0),'hive':{'position':(0,3,0)},'pollen':200}
        after=dict(s,position=(0,3,0));r.state=Mock(return_value=after)
        r.recover(s)
        r.teleport.assert_called_once_with((0,3,0));r.convert.assert_called_once_with(after)


class RepeatQuestTests(unittest.TestCase):
    def test_cooldown_dialogue_parses_remaining_timer_not_generic_hour_statement(self):
        self.assertEqual(cooldown_seconds(['Come back in 12:34.']),754)
        self.assertEqual(cooldown_seconds(['Next quest ready in 1 hour 2 minutes.']),None)
        self.assertEqual(cooldown_seconds(['Come back in 20 minutes and 5 seconds.']),1205)
        self.assertIsNone(cooldown_seconds(['Remember, I can only give one quest once an hour.']))

    def test_acceptance_survives_restart_and_does_not_visit_while_quest_is_active(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'records.json';r=RepeatQuests('A',path)
            q=Quest('Blue Bamboo',(Task('Collect Pollen',False,'pollen','Bamboo Field'),))
            r.after_visit('Brown Bear',(),(q,),100,[])
            r=RepeatQuests('A',path)
            state={'quests':(q,),'npcs':{'Brown Bear':{}}};cfg={'quest_npcs':['Brown Bear']}
            self.assertIsNone(r.due(state,4000,cfg))
            self.assertEqual(r.due(dict(state,quests=()),3700,cfg),'Brown Bear')
            self.assertIsNone(r.due(dict(state,quests=()),3699,cfg))

    def test_reward_does_not_restart_full_hour_and_actual_npc_timer_is_respected(self):
        with tempfile.TemporaryDirectory() as folder:
            r=RepeatQuests('A',Path(folder)/'records.json')
            q=Quest('Blue Bamboo',())
            r.after_visit('Brown Bear',(),(q,),100,[])
            record=r.after_visit('Brown Bear',(q,),(),1000,[])
            self.assertEqual(record['next_at'],3700)
            record=r.after_visit('Brown Bear',(),(),1200,['Come back in 20:00.'])
            self.assertEqual(record['next_at'],2405)

    def test_unknown_refusal_is_bounded_retry_and_accounts_are_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'records.json';r=RepeatQuests('A',path)
            r.after_visit('Brown Bear',(),(),100,[])
            s={'quests':(),'npcs':{'Brown Bear':{}}};cfg={'quest_npcs':['Brown Bear']}
            self.assertIsNone(r.due(s,399,cfg))
            self.assertEqual(r.due(s,400,cfg),'Brown Bear')
            self.assertEqual(RepeatQuests('B',path).due(s,100,cfg),'Brown Bear')


if __name__=='__main__':unittest.main()
