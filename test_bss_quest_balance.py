"""Fair quest work across long repeatables, using snapshots and fake time."""
import unittest
from bss_progression import Planner,Quest,Task,Decision
from bss_quest_balance import QuestBalance
from bss_strategy import GrowthPlanner
from bss_equipment import FIELDS,RECIPES
from test_bss_progression import settings,state


def scenario():
    fields={n:{'position':(x,3,0),'size':(60,2,60),'colors':{'Blue':1}} for n,x in (
        ('Bamboo Field',0),('Blue Flower Field',100))}
    s=state(fields=fields,position=(100,6,0),capacity=1e9,hive={'bees':25},equipment=[],max_health=100,
            quests=(Quest('Brown Bear: Huge',(Task('bamboo',False,'pollen','Bamboo Field',0,1e8),)),
                    Quest('Blue Mushrooms 2',(Task('blue flower',False,'pollen','Blue Flower Field',0,6e6),))))
    cfg=dict(settings(),quest_balance_enabled=True,priority_quest_npc='Brown Bear')
    return s,cfg


class QuestBalanceTests(unittest.TestCase):
    def test_starved_black_gets_first_slice_and_brown_still_exists(self):
        s,cfg=scenario();p=Planner();d=p.choose(s,0,cfg)
        self.assertEqual(d.target,'Blue Flower Field')
        self.assertEqual(len(s['quests']),2)
        self.assertEqual(cfg['priority_quest_npc'],'Brown Bear')

    def test_real_harvest_rotates_black_300_then_brown_600_seconds(self):
        s,cfg=scenario();p=Planner();d=p.choose(s,0,cfg)
        p.quest_balance.observe(s,d,d.target,0)
        for i in range(1,151):
            s['pollen']+=100;p.quest_balance.observe(s,d,d.target,i*2)
        self.assertTrue(p.quest_balance.slice_finished())
        d=p.choose(s,301,cfg);self.assertEqual(d.target,'Bamboo Field')
        s['position']=(0,6,0);p.quest_balance.observe(s,d,d.target,301)
        for i in range(1,301):
            s['pollen']+=100;p.quest_balance.observe(s,d,d.target,301+i*2)
        self.assertEqual(p.choose(s,902,cfg).target,'Blue Flower Field')

    def test_conversion_recovery_ui_and_long_stall_do_not_consume_slice(self):
        s,cfg=scenario();p=Planner();d=p.choose(s,0,cfg);b=p.quest_balance
        b.observe(s,d,d.target,0);s['pollen']+=100;b.observe(s,d,d.target,90)
        for at,kind in enumerate(('convert','recover','gear_inventory','npc','refresh_quests'),91):
            s['pollen']+=100;b.observe(s,Decision(kind,d.target),d.target,at)
        b.observe(s,d,d.target,96);b.observe(s,d,d.target,98)
        self.assertEqual(b.used['Black Bear'],0)
        s['pollen']+=100;b.observe(s,d,d.target,100)
        self.assertEqual(b.used['Black Bear'],2)

    def test_restart_preserves_work_and_does_not_count_offline_time(self):
        s,cfg=scenario();p=Planner();p.choose(s,0,cfg);p.quest_balance.used['Black Bear']=200
        b=QuestBalance(p.quest_balance.record());b.settings(s,cfg,10000,{})
        b.observe(s,Decision('gather','Blue Flower Field'),'Blue Flower Field',10000)
        self.assertEqual(b.used['Black Bear'],200)
        self.assertEqual(b.report['remaining_seconds'],100)

    def test_new_brown_quest_does_not_reset_its_slice(self):
        s,cfg=scenario();p=Planner();p.quest_balance.phase='Brown Bear';p.quest_balance.used['Brown Bear']=599
        p.choose(s,0,cfg)
        q=s['quests'][0];s['quests']=(Quest('Brown Bear: Even Bigger',q.tasks),s['quests'][1])
        p.quest_balance.used['Brown Bear']=600
        self.assertEqual(p.choose(s,1,cfg).target,'Blue Flower Field')

    def test_temporarily_blocked_brown_can_advance_black_and_resume_brown(self):
        s,cfg=scenario();p=Planner();p.quest_balance.phase='Brown Bear';p.blocked['Bamboo Field']=60
        self.assertEqual(p.choose(s,0,cfg).target,'Blue Flower Field')
        self.assertEqual(p.choose(s,61,cfg).target,'Bamboo Field')

    def test_finished_black_does_not_wait_for_slice_before_brown(self):
        s,cfg=scenario();s['quests']=s['quests'][:1]
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_unknown_quest_is_not_assumed_to_be_black_but_observed_acceptance_is_remembered(self):
        s,cfg=scenario();new=Quest('Newly observed title',s['quests'][1].tasks)
        s['quests']=(s['quests'][0],new);p=Planner()
        self.assertEqual(p.choose(s,0,cfg).target,'Bamboo Field')
        p.quest_balance.remember('Black Bear',s['quests'][:1],s['quests'])
        self.assertEqual(p.choose(s,1,cfg).target,'Blue Flower Field')

    def test_growth_material_scoring_cannot_reinstate_brown_during_black_slice(self):
        s,cfg=scenario();p=Planner();base=p.choose(s,0,cfg);growth=GrowthPlanner()
        d=growth.choose(s,p.work_settings,{'Glue':3},{'Royal Jelly':0},FIELDS,RECIPES,base,0,{})
        self.assertEqual(d.target,'Blue Flower Field')
        self.assertEqual(growth.report['selected']['quest'],'Blue Mushrooms 2')

    def test_shared_field_wins_between_valid_destinations_without_dropping_other_black_goal(self):
        s,cfg=scenario();black=s['quests'][1]
        s['quests']=(s['quests'][0],Quest(black.title,black.tasks+s['quests'][0].tasks))
        p=Planner();self.assertEqual(p.choose(s,0,cfg).target,'Bamboo Field')
        self.assertEqual(len(s['quests'][1].tasks),2)

    def test_rewards_and_survival_remain_higher_priority_than_rotation(self):
        s,cfg=scenario();p=Planner();s['alerts']=['Brown Bear','Black Bear']
        self.assertEqual(p.choose(s,0,cfg).kind,'npc')
        s.update(health=20,max_health=100)
        self.assertEqual(p.choose(s,1,cfg).kind,'recover')
        s.update(health=100,pollen=1e9)
        self.assertEqual(p.choose(s,2,cfg).kind,'convert')

    def test_boss_or_unrelated_field_gather_does_not_use_black_time(self):
        s,cfg=scenario();p=Planner();p.choose(s,0,cfg);b=p.quest_balance
        s['position']=(0,6,0);d=Decision('gather','Bamboo Field')
        b.observe(s,d,d.target,0);s['pollen']+=100;b.observe(s,d,d.target,2)
        self.assertEqual(b.used['Black Bear'],0)

    def test_black_primary_overrides_saved_brown_phase_and_never_rotates_on_quota(self):
        s,cfg=scenario();cfg['quest_balance_mode']='black_primary';p=Planner()
        p.quest_balance.phase='Brown Bear';p.quest_balance.used['Black Bear']=3600
        self.assertEqual(p.choose(s,0,cfg).target,'Blue Flower Field')
        self.assertFalse(p.quest_balance.slice_finished())
        self.assertIsNone(p.quest_balance.report['remaining_seconds'])
        self.assertEqual(p.choose(s,7200,cfg).target,'Blue Flower Field')

    def test_black_primary_falls_back_to_brown_only_while_black_is_blocked(self):
        s,cfg=scenario();cfg['quest_balance_mode']='black_primary';p=Planner()
        p.blocked['Blue Flower Field']=60
        self.assertEqual(p.choose(s,0,cfg).target,'Bamboo Field')
        self.assertEqual(p.choose(s,61,cfg).target,'Blue Flower Field')

    def test_black_primary_growth_scoring_does_not_switch_to_brown_reward(self):
        s,cfg=scenario();cfg['quest_balance_mode']='black_primary';p=Planner()
        p.quest_balance.used['Black Bear']=9999
        base=p.choose(s,0,cfg);growth=GrowthPlanner()
        d=growth.choose(s,p.work_settings,{'Glue':3},{'Royal Jelly':0},FIELDS,RECIPES,base,0,{})
        self.assertEqual(d.target,'Blue Flower Field')

    def test_black_primary_keeps_shared_brown_field_progress(self):
        s,cfg=scenario();cfg['quest_balance_mode']='black_primary'
        q=s['quests'][1];s['quests']=(s['quests'][0],Quest(q.title,q.tasks+s['quests'][0].tasks))
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_black_primary_checks_missing_main_quest_once_then_uses_brown(self):
        s,cfg=scenario();cfg.update(quest_balance_mode='black_primary',initial_quest_npc='Black Bear')
        s['quests']=s['quests'][:1];p=Planner()
        d=p.choose(s,0,cfg);self.assertEqual((d.kind,d.target),('npc','Black Bear'))
        p.initial_npc_checked=True
        self.assertEqual(p.choose(s,1,cfg).target,'Bamboo Field')

    def test_black_primary_conversion_and_recovery_still_preempt_quest(self):
        s,cfg=scenario();cfg['quest_balance_mode']='black_primary';p=Planner()
        s.update(health=20,max_health=100)
        self.assertEqual(p.choose(s,0,cfg).kind,'recover')
        s.update(health=100,pollen=1e9)
        self.assertEqual(p.choose(s,1,cfg).kind,'convert')


if __name__=='__main__':unittest.main()
