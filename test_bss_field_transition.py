"""Completed-field transitions and persisted avoidance waits; fake input only."""
import unittest
from unittest.mock import Mock,patch

from bss_macro import Runner
from bss_progression import Planner,Quest,Task,required_pollen_fields
from test_bss_progression import state,settings


def scenario():
    fields={'Pine Tree Forest':{'colors':{'Blue':1}},'Bamboo Field':{'colors':{'Blue':1}}}
    q=Quest('Walk Through The Woods',(
        Task('Pine complete',True,'pollen','Pine Tree Forest'),
        Task('Bamboo remaining',False,'pollen','Bamboo Field',553,5000000)))
    s=state(fields=fields,quests=(q,),hive={'position':(0,3,0),'bees':25},position=(100,68,100),max_health=100)
    cfg=dict(settings(),account='A',preferred_color_fields={'Blue':'Pine Tree Forest'})
    return s,cfg


class FieldTransitionTests(unittest.TestCase):
    def test_completed_pine_cannot_win_over_remaining_bamboo(self):
        s,cfg=scenario();d=Planner().choose(s,0,cfg)
        self.assertEqual((d.kind,d.target),('gather','Bamboo Field'))
        self.assertEqual(required_pollen_fields(s['quests'],cfg),{'Bamboo Field'})

    def test_temporary_exclusion_reports_retry_and_switches_when_expired(self):
        s,cfg=scenario();p=Planner();p.blocked['Bamboo Field']=60
        d=p.choose(s,0,cfg)
        self.assertEqual((d.kind,d.target),('wait','Bamboo Field'))
        self.assertIn('60초',d.reason);self.assertIn('벌집',d.reason)
        self.assertEqual(p.choose(s,61,cfg).target,'Bamboo Field')

    def test_explicit_user_exclusion_is_never_bypassed(self):
        s,cfg=scenario();cfg['excluded_fields']=['Bamboo Field']
        p=Planner();p.blocked['Bamboo Field']=60
        self.assertEqual(p.choose(s,100,cfg).kind,'wait')

    def test_only_active_priority_goals_get_shortened_retries(self):
        s,cfg=scenario();cfg['priority_quest_npc']='Brown Bear'
        s['quests']+=(Quest('Brown Bear: White', (Task('white',False,'pollen','White'),)),)
        cfg['preferred_color_fields']['White']='Pineapple Patch'
        self.assertEqual(required_pollen_fields(s['quests'],cfg),{'Pineapple Patch'})


class RetryRunnerTests(unittest.TestCase):
    def runner(self):
        s,cfg=scenario();r=Runner.__new__(Runner);r.settings=cfg;r.planner=Planner()
        r.stop_walking=Mock();r.teleport=Mock();r.notify=Mock();r.convert=Mock();r.wait=Mock()
        r.field_risk_records={'A':{'Bamboo Field':{'until':1900,'failures':3},
                                   'Pine Tree Forest':{'until':1200,'failures':2}}}
        return r,s

    def test_old_long_exclusion_is_capped_once_without_erasing_other_records(self):
        r,s=self.runner()
        with patch('bss_macro.time.time',return_value=100),patch('bss_macro.time.monotonic',return_value=10),patch('bss_macro.write_text') as write:
            r.refresh_required_field_retries(s)
            r.refresh_required_field_retries(s)
        self.assertEqual(r.field_risk_records['A']['Bamboo Field']['until'],160)
        self.assertEqual(r.field_risk_records['A']['Bamboo Field']['failures'],3)
        self.assertEqual(r.field_risk_records['A']['Pine Tree Forest']['until'],1200)
        self.assertEqual(r.planner.blocked['Bamboo Field'],70)
        write.assert_called_once()

    def test_new_non_brown_required_field_retreat_is_also_only_one_minute(self):
        r,s=self.runner()
        with patch('bss_macro.time.time',return_value=100),patch('bss_macro.time.monotonic',return_value=10),patch('bss_macro.write_text'):
            r.leave_danger_field(s,'Bamboo Field','unsafe path')
        self.assertEqual(r.field_risk_records['A']['Bamboo Field']['until'],160)
        self.assertEqual(r.planner.blocked['Bamboo Field'],70)
        r.teleport.assert_called_once_with((0,3,0))

    def test_wait_moves_to_hive_instead_of_remaining_in_completed_field(self):
        r,s=self.runner();r.planner.blocked['Bamboo Field']=100
        with patch('bss_macro.time.monotonic',return_value=10):r.wait_for_required_field(s)
        r.teleport.assert_called_once_with((0,3,0));r.convert.assert_not_called()

    def test_wait_at_hive_converts_leftover_pollen(self):
        r,s=self.runner();r.planner.blocked['Bamboo Field']=100
        s.update(position=(0,3,0),pollen=300)
        with patch('bss_macro.time.monotonic',return_value=10):r.wait_for_required_field(s)
        r.teleport.assert_not_called();r.convert.assert_called_once_with(s)
        self.assertTrue(r.planner.converting)

    def test_elapsed_wait_does_not_teleport_back_to_hive(self):
        r,s=self.runner();r.planner.blocked['Bamboo Field']=5
        with patch('bss_macro.time.monotonic',return_value=10):r.wait_for_required_field(s)
        r.teleport.assert_not_called();r.convert.assert_not_called()


if __name__=='__main__':unittest.main()
