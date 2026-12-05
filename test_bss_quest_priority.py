import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from bss_progression import Planner,Quest,Task
from test_bss_color_routing import setup


class BrownPriorityTests(unittest.TestCase):
    def setup(self):
        s,cfg=setup();cfg.update(priority_quest_npc='Brown Bear',preferred_color_fields={'Blue':'Pine Tree Forest'})
        brown=Quest('Brown Bear: Blue-Clov-Spide',(
            Task('Collect 350,000 Blue Pollen. Complete!',True,'pollen','Blue'),
            Task('Collect field pollen',False,'pollen','Bamboo Field'),))
        s['quests']+=(brown,)
        return s,cfg

    def test_brown_field_goal_beats_black_bear_pinned_blue_goal(self):
        s,cfg=self.setup();d=Planner().choose(s,0,cfg)
        self.assertEqual(d.target,'Bamboo Field');self.assertIn('Brown Bear:',d.reason)

    def test_completed_brown_resumes_black_color_goal_during_hour_wait(self):
        s,cfg=self.setup();s['quests']=s['quests'][:-1]
        self.assertEqual(Planner().choose(s,0,cfg).target,'Pine Tree Forest')

    def test_brown_blocked_waits_without_switching_to_black_until_field_is_available(self):
        s,cfg=self.setup();p=Planner();p.blocked['Bamboo Field']=100
        d=p.choose(s,0,cfg)
        self.assertEqual(d.kind,'wait');self.assertEqual(d.target,'Brown Bear')
        self.assertIn('검정곰으로 전환하지 않음',d.reason)
        self.assertEqual(p.choose(s,101,cfg).target,'Bamboo Field')

    def test_brown_reward_has_priority_when_both_npcs_have_rewards(self):
        s,cfg=self.setup();cfg['quest_npcs']=['Black Bear','Brown Bear'];s['alerts']=['Black Bear','Brown Bear']
        self.assertEqual(Planner().choose(s,0,cfg).target,'Brown Bear')

    def test_startup_does_not_visit_black_when_brown_is_already_active(self):
        s,cfg=self.setup();cfg['initial_quest_npc']='Black Bear'
        self.assertEqual(Planner().choose(s,0,cfg).kind,'gather')

    def test_black_reward_does_not_interrupt_available_brown_goal(self):
        s,cfg=self.setup();cfg['quest_npcs']=['Black Bear','Brown Bear'];s['alerts']=['Black Bear']
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_known_brown_title_without_prefix_is_prioritized(self):
        s,cfg=self.setup();q=s['quests'][-1];s['quests']=s['quests'][:-1]+(Quest('Custom Brown Quest',q.tasks),)
        cfg['priority_quest_titles']=['Custom Brown Quest']
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_safety_and_conversion_still_preempt_brown_priority(self):
        s,cfg=self.setup();s['pollen']=1000
        self.assertEqual(Planner().choose(s,0,cfg).kind,'convert')
        s.update(health=20,max_health=100)
        self.assertEqual(Planner().choose(s,0,cfg).kind,'recover')

    def test_only_clover_left_cannot_switch_to_black_pine_even_with_black_reward_alert(self):
        s,cfg=self.setup()
        s['fields']['Clover Field']={'colors':{'Red':.333,'Blue':.333,'White':.333}}
        s['quests']=s['quests'][:-1]+(Quest('Brown Bear: Blue-Clov-Spide',(
            Task('Blue complete',True,'pollen','Blue'),Task('Spider complete',True,'pollen','Bamboo Field'),
            Task('Clover unfinished',False,'pollen','Clover Field',980,180000))),)
        cfg['quest_npcs']=['Black Bear','Brown Bear'];s['alerts']=['Black Bear']
        p=Planner();p.blocked['Clover Field']=100
        self.assertEqual(p.choose(s,0,cfg).kind,'wait')
        self.assertEqual(p.choose(s,101,cfg).target,'Clover Field')

    def test_priority_field_recovers_and_retries_in_one_minute_not_twenty(self):
        from bss_macro import Runner
        s,cfg=self.setup();s.update(health=60,max_health=100,hive={'position':(0,3,0)})
        r=Runner.__new__(Runner);r.settings=dict(cfg,account='A');r.field_risk_records={'A':{'Bamboo Field':{'failures':2}}}
        r.planner=Planner();r.stop_walking=Mock();r.teleport=Mock();r.notify=Mock()
        with patch('bss_macro.write_text'):
            r.leave_danger_field(s,'Bamboo Field','damage')
        record=r.field_risk_records['A']['Bamboo Field']
        import time
        self.assertLessEqual(record['until']-time.time(),60)
        self.assertTrue(r.planner.recovering)
        r.teleport.assert_called_once_with((0,3,0))


if __name__=='__main__':unittest.main()
