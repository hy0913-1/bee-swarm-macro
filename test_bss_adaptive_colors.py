"""Color goals stay on their intended efficient candidates across both planners."""
from copy import deepcopy
import unittest

from bss_color_fields import ColorRouter,options,fraction
from bss_progression import Planner,Quest,Task,Decision
from bss_strategy import GrowthPlanner
from bss_equipment import FIELDS,RECIPES
from test_bss_equipment import inventory
from test_bss_progression import state,settings


def fixture(color='Red'):
    colors={'Rose Field':{'Red':.85,'White':.15},'Mountain Top Field':{'Red':.33,'Blue':.33,'White':.34},
            'Pine Tree Forest':{'Blue':.7,'White':.3},'Pineapple Patch':{'White':.9,'Red':.05,'Blue':.05},
            'Bamboo Field':{'Blue':.75,'White':.25},'Spider Field':{'White':1},
            'Dandelion Field':{'White':.85,'Red':.05},'Strawberry Field':{'Red':.75,'White':.25}}
    fields={name:{'colors':ratios,'position':(i*200,0,0),'size':(80,1,80)} for i,(name,ratios) in enumerate(colors.items())}
    q=Quest('Brown Bear: Color',(Task('collect',False,'pollen',color,0,10000000),))
    s=state(fields=fields,quests=(q,),hive={'bees':25},equipment=[],build='test',position=(0,3,0))
    cfg=dict(settings(),color_routing_mode='adaptive',priority_quest_npc='Brown Bear',
             preferred_color_fields={'Red':'Rose Field','Blue':'Pine Tree Forest','White':'Pineapple Patch'},
             color_field_candidates={'Red':['Rose Field','Mountain Top Field'],
                 'Blue':['Pine Tree Forest','Bamboo Field','Mountain Top Field'],
                 'White':['Pineapple Patch','Spider Field','Mountain Top Field']},
             minimum_bees={'Mountain Top Field':25},excluded_fields=[])
    return s,cfg


def measured(rate,now=0):return {'rate':rate,'samples':30,'seconds':60,'at':now}


class AdaptiveColorRoutingTests(unittest.TestCase):
    def test_percent_metadata_one_is_one_percent_when_other_colors_use_percent(self):
        self.assertEqual(fraction({'colors':{'Red':1,'White':99}},'Red'),.01)
        self.assertEqual(fraction({'colors':{'Red':1,'White':0}},'Red'),1)

    def growth(self,s,cfg,p=None,now=0,blocked=None,missing=None):
        p=p or GrowthPlanner()
        d=p.choose(s,cfg,missing or {'Royal Jelly':100,'Red Extract':100},inventory(),FIELDS,RECIPES,Decision('wait'),now,blocked or {})
        return d,p

    def test_primary_for_all_three_colors_agrees_between_planners(self):
        for color,expected in [('Red','Rose Field'),('Blue','Pine Tree Forest'),('White','Pineapple Patch')]:
            with self.subTest(color=color):
                s,cfg=fixture(color)
                self.assertEqual(Planner().choose(s,0,cfg).target,expected)
                self.assertEqual(self.growth(s,cfg)[0].target,expected)

    def test_arbitrary_material_bonus_and_old_strawberry_rate_cannot_override_red_route(self):
        s,cfg=fixture();p=GrowthPlanner()
        p.rates={'Strawberry Field':{'Red':measured(999999)}}
        p.selected=('quest','Brown Bear: Color','Strawberry Field')
        d,p=self.growth(s,cfg,p,missing={'Red Extract':99999,'Strawberry':99999})
        self.assertEqual(d.target,'Rose Field')
        self.assertTrue(all(c['field'] in ('Rose Field','Mountain Top Field') for c in p.report['alternatives']))

    def test_real_same_color_rate_can_select_mountain_over_rose(self):
        s,cfg=fixture();r=ColorRouter()
        r.rates={'Rose Field':{'Red':measured(1000)},'Mountain Top Field':{'Red':measured(3000)}}
        base=Planner(color_router=r);growth=GrowthPlanner();growth.color_router=r
        self.assertEqual(base.choose(s,0,cfg).target,'Mountain Top Field')
        self.assertEqual(self.growth(s,cfg,growth)[0].target,'Mountain Top Field')
        self.assertEqual(r.reports['Red']['phase'],'measured')

    def test_total_pollen_speed_cannot_replace_the_required_color_rate(self):
        s,cfg=fixture();r=ColorRouter()
        r.rates={'Rose Field':{'Red':measured(1000),'*':measured(2000)},
                 'Mountain Top Field':{'Red':measured(100),'*':measured(999999)}}
        self.assertEqual(r.pick('Red',s,cfg,list(s['fields']),0),'Rose Field')

    def test_mondo_gate_exclusions_and_cooldowns_are_enforced_in_both_paths(self):
        for condition in ('mondo','gate','excluded','blocked'):
            s,cfg=fixture();blocked={}
            if condition=='mondo':s['mondo']={'alive':True}
            if condition=='gate':s['hive']['bees']=20
            if condition=='excluded':cfg['excluded_fields']=['Mountain Top Field']
            if condition=='blocked':blocked={'Mountain Top Field':100}
            r=ColorRouter();r.rates={'Rose Field':{'Red':measured(1)},'Mountain Top Field':{'Red':measured(99999)}}
            base=Planner(color_router=r,blocked=blocked.copy());g=GrowthPlanner();g.color_router=r
            self.assertEqual(base.choose(s,0,cfg).target,'Rose Field')
            self.assertEqual(self.growth(s,cfg,g,blocked=blocked)[0].target,'Rose Field')

    def test_all_preferred_red_fields_blocked_wait_without_downgrading_to_strawberry(self):
        s,cfg=fixture();blocked={'Rose Field':100,'Mountain Top Field':100}
        self.assertEqual(Planner(blocked=blocked.copy()).choose(s,0,cfg).kind,'wait')
        d,p=self.growth(s,cfg,blocked=blocked)
        self.assertEqual(d.kind,'wait');self.assertIsNone(p.report['selected'])

    def test_mondo_wait_materials_explain_reason_then_immediately_resume_mountain_quest(self):
        for gone in (None,{'alive':False}):
            s,cfg=fixture();s['quests']=(Quest('One Stop On The Tip Top',(
                Task('mountain',False,'pollen','Mountain Top Field',5700000,15000000),)),)
            s['mondo']={'alive':True};p=GrowthPlanner()
            d,p=self.growth(s,cfg,p,now=100,missing={'Enzymes':2,'Glue':1})
            self.assertNotEqual(d.target,'Mountain Top Field')
            self.assertIn('몬도 병아리 생존',d.reason);self.assertIn('임시 재료',d.reason)
            self.assertEqual(p.report['suspended_quests'][0]['field'],'Mountain Top Field')
            s['mondo']=gone
            # The former material destination is still within its 60s hold,
            # but an accessible required quest must preempt it immediately.
            d,p=self.growth(s,cfg,p,now=101,missing={'Enzymes':2,'Glue':1})
            self.assertEqual(d.target,'Mountain Top Field')
            self.assertFalse(p.report['suspended_quests'])
            self.assertEqual(p.report['selected']['mode'],'quest')

    def test_explicit_mountain_quest_stays_safe_even_without_equipment_controller(self):
        s,cfg=fixture();s['quests']=(Quest('One Stop On The Tip Top',(
            Task('mountain',False,'pollen','Mountain Top Field',0,15000000),)),)
        s['mondo']={'alive':True};base=Planner()
        self.assertEqual(base.choose(s,100,cfg).kind,'wait')
        s['mondo']=None
        self.assertEqual(base.choose(s,101,cfg).target,'Mountain Top Field')

    def test_mondo_evasive_gather_allows_mountain_but_respects_real_retreat_cooldown(self):
        s,cfg=fixture();cfg['mondo_gather_enabled']=True
        s['quests']=(Quest('One Stop On The Tip Top',(
            Task('mountain',False,'pollen','Mountain Top Field',0,15000000),)),)
        s['mondo']={'alive':True}
        self.assertEqual(Planner().choose(s,0,cfg).target,'Mountain Top Field')
        self.assertEqual(self.growth(s,cfg)[0].target,'Mountain Top Field')
        self.assertEqual(Planner(blocked={'Mountain Top Field':100}).choose(s,0,cfg).kind,'wait')

    def test_recovery_cooldown_is_not_mislabeled_as_mondo_wait(self):
        s,cfg=fixture();s['quests']=(Quest('One Stop On The Tip Top',(
            Task('mountain',False,'pollen','Mountain Top Field',0,15000000),)),)
        d,p=self.growth(s,cfg,now=100,blocked={'Mountain Top Field':150},missing={'Enzymes':2})
        self.assertIn('재진입 대기',d.reason);self.assertNotIn('몬도 병아리 생존',d.reason)

    def test_explicit_field_still_wins_then_completion_moves_to_color_route(self):
        s,cfg=fixture();s['quests']=(Quest('Brown Bear: Color',s['quests'][0].tasks+(
            Task('field',False,'pollen','Dandelion Field',0,680000),)),)
        b=Planner();g=GrowthPlanner()
        self.assertEqual(b.choose(s,0,cfg).target,'Dandelion Field')
        self.assertEqual(self.growth(s,cfg,g)[0].target,'Dandelion Field')
        s['quests']=(Quest('Brown Bear: Color',s['quests'][0].tasks[:1]+(Task('done',True,'pollen','Dandelion Field'),)),)
        self.assertEqual(b.choose(s,1,cfg).target,'Rose Field')
        self.assertEqual(self.growth(s,cfg,g,now=1)[0].target,'Rose Field')

    def test_two_required_fields_do_not_bounce_on_mob_or_material_score_changes(self):
        s,cfg=fixture();s['quests']=(Quest('Brown Bear: Two',(
            Task('field1',False,'pollen','Pineapple Patch',0,1000000),
            Task('field2',False,'pollen','Dandelion Field',0,1000000))),)
        d,g=self.growth(s,cfg);chosen=d.target
        center=s['fields'][chosen]['position']
        s['monsters']=[{'health':100,'position':(center[0],3,center[2])}]
        self.assertEqual(self.growth(s,cfg,g,now=120)[0].target,chosen)
        other=next(t.target for t in s['quests'][0].tasks if t.target!=chosen)
        self.assertEqual(self.growth(s,cfg,g,now=121,blocked={chosen:200})[0].target,other)

    def test_unknown_fields_are_sampled_without_claiming_they_are_slow_or_fast(self):
        s,cfg=fixture();r=ColorRouter()
        r.rates={'Rose Field':{'Red':measured(2000)}}
        self.assertEqual(r.pick('Red',s,cfg,list(s['fields']),0),'Mountain Top Field')
        report=r.reports['Red'];self.assertEqual(report['phase'],'sampling')
        self.assertIsNone(next(c for c in report['candidates'] if c['field']=='Mountain Top Field')['pollen_per_second'])

    def test_polling_or_another_explicit_task_cannot_expire_an_unvisited_probe(self):
        s,cfg=fixture();r=ColorRouter()
        for now in range(0,3601,60):
            self.assertEqual(r.pick('Red',s,cfg,list(s['fields']),now),'Rose Field')
        self.assertFalse(r.probe_cooldowns)

    def test_zero_gain_during_fighting_is_included_in_field_efficiency(self):
        s,cfg=fixture();r=ColorRouter()
        for i in range(25):
            s['pollen']=1000 if i else 0
            s['quests']=(Quest('q',(Task('red',False,'pollen','Red',s['pollen'],100000),)),)
            r.observe(s,'Rose Field',i*2)
        self.assertAlmostEqual(r.effective_rate('Rose Field','Red',48),1000/48)

    def test_probe_completes_on_actual_field_time_and_chooses_next_candidate(self):
        s,cfg=fixture();r=ColorRouter();r.observe(s,None,0)
        self.assertEqual(r.pick('Red',s,cfg,list(s['fields']),0),'Rose Field')
        for i in range(25):
            s['pollen']=i*100;s['quests']=(Quest('q',(Task('red',False,'pollen','Red',i*100,10000000),)),)
            r.observe(s,'Rose Field',i*2)
        self.assertEqual(r.pick('Red',s,cfg,list(s['fields']),48),'Mountain Top Field')

    def test_equipment_or_build_change_invalidates_comparisons(self):
        s,cfg=fixture();r=ColorRouter();r.observe(s,None,0)
        r.rates={'Mountain Top Field':{'Red':measured(9999)}}
        s['equipment']=['Porcelain Dipper'];r.observe(s,None,2)
        self.assertFalse(r.rates);self.assertFalse(r.reports)
        self.assertEqual(r.pick('Red',s,cfg,list(s['fields']),2),'Rose Field')

    def test_long_run_quest_color_changes_never_reuse_other_color_or_completed_field(self):
        g=GrowthPlanner();b=Planner();g.color_router=b.color_router
        for step in range(480): # Eight simulated hours and 480 goal transitions.
            color,expected=[('Red','Rose Field'),('Blue','Pine Tree Forest'),('White','Pineapple Patch')][step%3]
            s,cfg=fixture(color);s['quests']=(Quest(f'Brown Bear: {step}',s['quests'][0].tasks+(
                Task('already done',True,'pollen','Dandelion Field'),)),)
            s['mondo']={'alive':True}
            self.assertEqual(b.choose(s,step*60,cfg).target,expected)
            self.assertEqual(self.growth(s,cfg,g,now=step*60)[0].target,expected)


if __name__=='__main__':unittest.main()
