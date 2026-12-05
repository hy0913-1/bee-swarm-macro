"""Progression decisions, measured ETA and evidence boundaries; no game input."""
import unittest
from copy import deepcopy

from bss_strategy import GrowthPlanner
from bss_equipment import FIELDS,RECIPES,blender_delay
from bss_progression import Decision,Quest,Task
from test_bss_equipment import inventory
from test_bss_progression import state,settings


def scenario():
    fields={name:{'colors':colors} for name,colors in {
        'Mushroom Field':{'Red':1},'Mountain Top Field':{'Red':.33,'Blue':.33,'White':.34},
        'Pineapple Patch':{'White':.9,'Red':.05,'Blue':.05},'Pine Tree Forest':{'Blue':.7,'White':.3},
        'Spider Field':{'White':1},'Clover Field':{'Red':.33,'Blue':.33,'White':.34}}.items()}
    q=Quest('Brown Bear: Red-Mount-Mush',(
        Task('red',False,'pollen','Red',300000,1100000),
        Task('mountain',False,'pollen','Mountain Top Field',0,980000),
        Task('mushroom',False,'pollen','Mushroom Field',356000,560000)))
    s=state(fields=fields,quests=(q,),hive={'bees':25},equipment=[])
    cfg=dict(settings(),priority_quest_npc='Brown Bear',minimum_bees={'Mountain Top Field':25},
             preferred_color_fields={'Blue':'Pine Tree Forest','White':'Pineapple Patch'})
    stock=inventory(**{'Royal Jelly':6,'Magic Bean':0})
    missing={'Enzymes':3,'Glue':2,'Glitter':1,'Oil':5,'Red Extract':3,'Blue Extract':2}
    return s,cfg,stock,missing


class AdaptiveStrategyTests(unittest.TestCase):
    def choose(self,p,s,cfg,stock,missing,now=0,blocked=None):
        return p.choose(s,cfg,missing,stock,FIELDS,RECIPES,Decision('wait'),now,blocked or {})

    def test_jelly_bottleneck_favors_guaranteed_quest_reward(self):
        s,cfg,stock,missing=scenario();p=GrowthPlanner();d=self.choose(p,s,cfg,stock,missing)
        self.assertEqual(d.target,'Mushroom Field')
        self.assertIn('로열젤리 확정',d.reason)
        self.assertEqual(p.report['selected']['reward']['Royal Jelly'],1)
        self.assertTrue(p.report['selected']['reward_lower_bound'])

    def test_finished_field_switches_to_remaining_field_despite_recent_choice(self):
        s,cfg,stock,missing=scenario();p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        q=s['quests'][0]
        s['quests']=(Quest(q.title,q.tasks[:2]+(Task('mushroom done',True,'pollen','Mushroom Field'),)),)
        self.assertEqual(self.choose(p,s,cfg,stock,missing,1).target,'Mountain Top Field')

    def test_completed_dandelion_cannot_trap_remaining_red_in_five_percent_field(self):
        s,cfg,stock,missing=scenario()
        s['fields'].update({'Dandelion Field':{'colors':{'White':.85,'Blue':.1,'Red':.05}},
                            'Pumpkin Patch':{'colors':{'White':.6,'Red':.2,'Blue':.2}},
                            'Rose Field':{'colors':{'Red':.85,'White':.15}},
                            'Strawberry Field':{'colors':{'Red':.75,'White':.25}}})
        q=Quest('Brown Bear: Red-Pump-Dand',(
            Task('red',False,'pollen','Red',348840,1400000),
            Task('pumpkin done',True,'pollen','Pumpkin Patch'),
            Task('dandelion done',True,'pollen','Dandelion Field')))
        s['quests']=(q,);p=GrowthPlanner()
        p.selected=('quest',q.title,'Dandelion Field');p.since=100
        p.rates={'Dandelion Field':{'Red':{'rate':100,'samples':20,'seconds':40,'at':100}}}
        d=self.choose(p,s,cfg,stock,missing,101)
        self.assertIn(d.target,('Rose Field','Mushroom Field','Strawberry Field'))
        self.assertFalse(any(c['mode']=='quest' and c['field']=='Dandelion Field' for c in p.report['alternatives']))
        self.assertEqual(p.report['selected']['advancing_targets'],['Red'])

    def test_rich_color_filter_does_not_remove_unfinished_explicit_field_goal(self):
        s,cfg,stock,missing=scenario();s['fields']['Dandelion Field']={'colors':{'White':.85,'Red':.05}}
        s['quests']=(Quest('Brown Bear: Red and Dandelion',(
            Task('red',False,'pollen','Red',0,1000000),
            Task('field',False,'pollen','Dandelion Field',0,680000))),)
        p=GrowthPlanner();self.assertEqual(self.choose(p,s,cfg,stock,missing).target,'Dandelion Field')

    def test_color_filter_can_use_lower_fraction_when_richer_fields_are_blocked(self):
        s,cfg,stock,missing=scenario();s['fields']={'Dandelion Field':{'colors':{'Red':.05}},'Rose Field':{'colors':{'Red':.85}}}
        s['quests']=(Quest('Brown Bear: Red',(Task('red',False,'pollen','Red',0,1000),)),)
        p=GrowthPlanner();self.assertEqual(self.choose(p,s,cfg,stock,missing,0,{'Rose Field':100}).target,'Dandelion Field')

    def test_completed_pine_field_still_valid_for_remaining_pinned_blue(self):
        s,cfg,stock,missing=scenario()
        s['quests']=(Quest('Brown Bear: Blue and Pine',(
            Task('pine done',True,'pollen','Pine Tree Forest'),
            Task('blue',False,'pollen','Blue',0,1000000))),)
        p=GrowthPlanner();self.assertEqual(self.choose(p,s,cfg,stock,missing).target,'Pine Tree Forest')

    def test_single_measured_red_field_has_no_bonus_over_unknown_fields(self):
        s,cfg,stock,missing=scenario();s['fields']['Rose Field']={'colors':{'Red':.85}}
        s['quests']=(Quest('Brown Bear: Red',(Task('red',False,'pollen','Red',0,1000000),)),)
        p=GrowthPlanner();p.rates={'Mushroom Field':{'Red':{'rate':100,'samples':10,'seconds':20,'at':0}}}
        self.assertEqual(self.choose(p,s,cfg,stock,missing).target,'Rose Field')
        for c in p.report['alternatives']:
            if c['mode']=='quest':self.assertEqual(c['measured_speed_bonus'],0)

    def test_task_completion_invalidates_hold_window_even_with_remaining_color(self):
        s,cfg,stock,missing=scenario()
        s['fields']={'Dandelion Field':{'colors':{'Red':.5}},'Rose Field':{'colors':{'Red':1}}}
        def quest(done):return Quest('Brown Bear: Fields',(
            Task('red',False,'pollen','Red',0,1000000),Task('field',done,'pollen','Dandelion Field',0,680000)))
        s['quests']=(quest(False),);p=GrowthPlanner()
        self.assertEqual(self.choose(p,s,cfg,stock,missing).target,'Dandelion Field')
        s['quests']=(quest(True),)
        self.assertEqual(self.choose(p,s,cfg,stock,missing,1).target,'Rose Field')

    def test_unfinished_brown_priority_is_preserved_over_black(self):
        s,cfg,stock,missing=scenario();s['quests']+=(Quest('Get Red-y',(Task('red',False,'pollen','Red',0,10),)),)
        p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        self.assertTrue(p.report['selected']['quest'].startswith('Brown Bear:'))
        self.assertFalse(any(c.get('quest')=='Get Red-y' for c in p.report['alternatives']))

    def test_supply_recovery_changes_work_without_waiting_for_fixed_ratio(self):
        s,cfg,stock,missing=scenario();s['quests']=(Quest('Brown Bear: Any',(Task('any',False,'pollen','',0,1000000),)),)
        p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        self.assertEqual(p.report['selected']['mode'],'quest')
        stock['Royal Jelly']=35;self.choose(p,s,cfg,stock,missing,100)
        self.assertEqual(p.report['selected']['mode'],'materials')

    def test_saving_favors_quest_income_and_reduces_material_only_detours(self):
        s,cfg,stock,missing=scenario();cfg['priority_quest_npc']=None
        s['quests']=(Quest('Get Red-y',(Task('red',False,'pollen','Red',0,10000000),)),)
        normal=GrowthPlanner();self.choose(normal,s,cfg,stock,missing)
        saving=GrowthPlanner();goal={'item':'Porcelain Dipper','price':150000000,'pending':True,'remaining_honey':80000000}
        result=saving.choose(s,cfg,missing,stock,FIELDS,RECIPES,Decision('wait'),0,{},saving_goal=goal)
        self.assertEqual(saving.report['selected']['mode'],'quest');self.assertIn('저축',result.reason)
        self.assertEqual(saving.report['primary_goal'],goal)
        baseline={(c['mode'],c['field']):c for c in normal.report['alternatives']}
        for row in saving.report['alternatives']:
            if row['mode']=='quest':
                self.assertEqual(row['honey_reward'],2800000)
                self.assertGreater(row['score'],baseline[(row['mode'],row['field'])]['score'])
            else:
                self.assertGreater(row['savings_detour_penalty'],0)
                self.assertLess(row['score'],baseline[(row['mode'],row['field'])]['score'])

    def test_unknown_quest_rewards_are_not_invented(self):
        s,cfg,stock,missing=scenario();s['quests']=(Quest('Unknown quest',(Task('red',False,'pollen','Red',0,10),)),)
        p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        for row in p.report['alternatives']:
            if row['mode']=='quest':self.assertEqual(row['reward'],{})

    def test_unhandled_manual_goal_cannot_claim_quest_reward_as_feasible(self):
        s,cfg,stock,missing=scenario();cfg['priority_quest_npc']=None
        s['quests']=(Quest('Get Red-y',(Task('red',False,'pollen','Red',0,10),Task('feed',False,'manual'))),)
        p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        for row in p.report['alternatives']:
            if row['mode']=='quest':self.assertFalse(row['reward']);self.assertIsNone(row['eta_seconds'])

    def test_gate_exclusion_and_danger_cooldown_are_never_bypassed(self):
        s,cfg,stock,missing=scenario();s['hive']['bees']=20;cfg['excluded_fields']=['Mushroom Field']
        p=GrowthPlanner();d=self.choose(p,s,cfg,stock,missing,0,{'Pineapple Patch':100})
        self.assertNotIn(d.target,('Mushroom Field','Mountain Top Field','Pineapple Patch'))

    def test_color_preferences_are_respected_for_quest_candidates(self):
        s,cfg,stock,missing=scenario();s['quests']=(Quest('Brown Bear: Blue',(Task('blue',False,'pollen','Blue',0,100),)),)
        p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        self.assertEqual(p.report['selected']['field'],'Pine Tree Forest')

    def test_measured_field_speed_changes_choice_for_the_same_red_objective(self):
        s,cfg,stock,missing=scenario();s['fields']['Rose Field']={'colors':{'Red':1}}
        s['quests']=(Quest('Brown Bear: Red',(Task('red',False,'pollen','Red',0,1000000),)),)
        p=GrowthPlanner()
        p.rates={'Rose Field':{'Red':{'rate':3000,'samples':10,'seconds':20,'at':0}},
                 'Mushroom Field':{'Red':{'rate':1000,'samples':10,'seconds':20,'at':0}}}
        self.assertEqual(self.choose(p,s,cfg,stock,missing).target,'Rose Field')

    def test_raw_fruit_shortage_favors_its_field_instead_of_random_finished_drop(self):
        s,cfg,stock,missing=scenario();s['quests']=();stock['Royal Jelly']=20
        p=GrowthPlanner();d=self.choose(p,s,cfg,stock,{'Enzymes':3})
        self.assertEqual(d.target,'Pineapple Patch')
        self.assertEqual(p.report['raw_missing_for_next_craft']['Pineapple'],50)

    def test_unproductive_material_field_is_deprioritized(self):
        s,cfg,stock,missing=scenario();s['quests']=();stock['Royal Jelly']=20
        stock.update(Pineapple=100,**{'Moon Charm':50})
        p=GrowthPlanner();first=self.choose(p,s,cfg,stock,{'Enzymes':3,'Glue':2,'Glitter':1})
        second=self.choose(p,s,cfg,stock,{'Enzymes':3,'Glue':2,'Glitter':1},181)
        self.assertNotEqual(first.target,second.target)

    def test_all_blocked_fields_preserve_existing_wait(self):
        s,cfg,stock,missing=scenario();p=GrowthPlanner();d=self.choose(p,s,cfg,stock,missing,0,{n:100 for n in s['fields']})
        self.assertEqual(d.kind,'wait')

    def test_live_mondo_is_not_entered_when_direct_mondo_fight_is_disabled(self):
        s,cfg,stock,missing=scenario();s['mondo']={'alive':True};cfg['mondo_fight_enabled']=False
        p=GrowthPlanner();d=self.choose(p,s,cfg,stock,missing)
        self.assertNotEqual(d.target,'Mountain Top Field')

    def test_material_farming_never_reports_an_invented_drop_eta(self):
        s,cfg,stock,missing=scenario();p=GrowthPlanner();self.choose(p,s,cfg,stock,missing)
        for row in p.report['alternatives']:
            if row['mode']=='materials':self.assertIsNone(row['eta_seconds'])


class MeasurementTests(unittest.TestCase):
    def test_zero_gain_samples_reduce_existing_rate_instead_of_being_ignored(self):
        p=GrowthPlanner();s=state(fields={'Field':{'position':(0,0,0),'size':(60,1,60)}},
            position=(0,3,0),equipment=[],build='v',pollen=0,quests=())
        for i in range(5):s['pollen']=i*100;p.observe(s,'Field',i*2)
        before=p.rate('Field','*',8)
        for i in range(5,10):p.observe(s,'Field',i*2)
        self.assertLess(p.rate('Field','*',18),before)

    def test_only_observed_progress_yields_rate_and_equipment_change_resets_it(self):
        p=GrowthPlanner();s=state(fields={'Field':{'position':(0,0,0),'size':(60,1,60)}},
                                position=(0,3,0),equipment=['Golden Rake'],build='v',pollen=0,
                                quests=(Quest('q',(Task('collect',False,'pollen','Field',0,1000),)),))
        self.assertIsNone(p.rate('Field','Field',0))
        for i in range(5):
            s['pollen']=i*100;s['quests']=(Quest('q',(Task('collect',False,'pollen','Field',i*100,1000),)),)
            p.observe(s,'Field',i*2)
        self.assertAlmostEqual(p.rate('Field','Field',8),50)
        cfg=settings();eta=p.quest_eta(s['quests'][0],s,cfg,['Field'],8)
        self.assertEqual(eta,12)
        s['equipment']=["Beekeeper's Mask"]
        p.observe(s,'Field',10);self.assertIsNone(p.rate('Field','Field',10))

    def test_conversion_or_travel_does_not_count_as_negative_or_fake_collection(self):
        p=GrowthPlanner();s=state(fields={'Field':{'position':(0,0,0),'size':(60,1,60)}},position=(0,3,0),equipment=[])
        p.observe(s,'Field',0);s['pollen']=100;p.observe(s,None,2);p.observe(s,'Field',4)
        s['pollen']=0;p.observe(s,'Field',6)
        self.assertFalse(p.rates)

    def test_blender_revisit_uses_read_timer_and_does_not_assume_completion(self):
        self.assertEqual(blender_delay({'timer':'4:59'}),302)
        self.assertEqual(blender_delay({'timer':'39s'}),42)
        self.assertEqual(blender_delay({'timer':'unknown'}),45)
        self.assertEqual(blender_delay({'timer':'0s'}),15)


if __name__=='__main__':unittest.main()
