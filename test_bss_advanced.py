"""Replay policies, consumption checkpoints and metadata without game input."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

from bss_advanced import AdvancedJobs,balloon_due,planter_choice,relevant_toy,token_priority
from bss_advanced_reader import AssetCatalog
from bss_progression import Decision,Quest,Task
from bss_gathering import FieldWalker
from bss_mondo import inventory_rows


def state(target='Spider Field'):
    fields={f:{'position':(i*150,0,0),'size':(100,1,100),'colors':{'White':1},'address':i+1}
            for i,f in enumerate(('Spider Field','Bamboo Field','Pumpkin Patch','Ant Field','Coconut Field','Stump Field'))}
    return {'account':'A','position':(0,3,0),'hive':{'bees':35,'position':(0,3,300)},'health':100,'max_health':100,
            'pollen':100,'capacity':1000,'honey':10000,'camera':{'viewport':(1000,800),'rotation':(1,0,0,0,1,0,0,0,1)},
            'quest_panel_ready':True,'fields':fields,'dialogue':None,'shop':None,'blender':None,'monsters':[],
            'quests':(Quest('Main',(Task('Collect Pollen',False,'pollen',target,0,1000),)),),
            'activation':'','advanced':{'balloons':{'verified':True,'pollen':0},'toys':{},
                                     'planters':{'verified':True,'rows':[],'unbound':[]},'buffs':{'verified':True,'values':{}},
                                     'ant':{'verified':True,'busy':False},'sprouts':[]}}


def settings():
    return {'account':'A','private_server_job_id':'job','honey_reserve':100,'excluded_fields':['Ant Field'],
            'minimum_bees':{},'passive_avoid_fields':['Stump Field'],
            **dict.fromkeys(('ant_automation_enabled','balloon_conversion_enabled','planter_automation_enabled',
                             'field_bosses_enabled','quest_boosters_enabled','free_dispenser_enabled','sprout_automation_enabled'),False)}


class PolicyTests(unittest.TestCase):
    def test_inventory_capacity_notation_returns_owned_count(self):
        self.assertEqual(inventory_rows([{'item':'Ant Pass','count':'3/10'},{'item':'Ticket Planter','count':'2/100'},
                                         {'item':'Plastic Planter','count':'0/1'},{'item':'bad','count':'12/10'}]),
                         {'Ant Pass':3,'Ticket Planter':2,'Plastic Planter':0})

    def test_balloon_small_does_not_interrupt_midfield_but_full_return_converts(self):
        s=state();s['advanced']['balloons']['pollen']=100;cfg={'balloon_conversion_enabled':True}
        self.assertFalse(balloon_due(s,{},1000,cfg))
        s['position']=s['hive']['position'];s['pollen']=0
        self.assertTrue(balloon_due(s,{},1000,cfg))
        self.assertFalse(balloon_due(s,{'retry_at':1100},1000,cfg))

    def test_booster_follows_colour_but_never_overrides_explicit_field(self):
        s=state('Blue');self.assertEqual(relevant_toy(s),'Blue Field Booster')
        s['quests']+=state()['quests'];self.assertEqual(relevant_toy(s),'Field Booster')
        s=state('Coconut Field');self.assertIsNone(relevant_toy(s))

    def test_planter_consumable_budget_and_permanent_reuse(self):
        s=state();cfg=settings();now=100000
        p=planter_choice(s,{'Ticket Planter':2},[],cfg,now,{})
        self.assertEqual(p['field'],'Spider Field');self.assertEqual(p['nectar'],'Motivating')
        self.assertIsNone(planter_choice(s,{'Ticket Planter':2},[],cfg,now,{'last_consumable_at':now-1}))
        self.assertEqual(planter_choice(s,{'Plastic Planter':1},[],cfg,now,{'last_consumable_at':now})['item'],'Plastic Planter')
        self.assertIsNone(planter_choice(s,{'Plastic Planter':1},[p,p,p],cfg,now,{}))

    def test_token_types_and_existing_buff_change_priority(self):
        self.assertGreater(token_priority({'type':'Star Jelly'},{},()),token_priority({'type':'Honey'},{},()))
        self.assertLess(token_priority({'type':'Focus'},{'values':{'Focus':{'text':'x10'}}}),token_priority({'type':'Focus'},{}))
        self.assertEqual(token_priority({'type':'Unknown'},{},()),0)

    def test_walker_prefers_valuable_token_inside_same_safety_radius(self):
        f=state()['fields']['Spider Field'];w=FieldWalker(25,4)
        tokens=[{'id':1,'position':(2,3,0),'priority':0},{'id':2,'position':(8,3,0),'priority':40}]
        self.assertEqual(w.next_target(f,(0,3,0),tokens,0).token_id,2)


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.r=SimpleNamespace(settings=settings(),reader=SimpleNamespace(),
            activity=SimpleNamespace(record={'inventory':{'observed_at':1000,'items':{'Ant Pass':3,'Ticket Planter':2}}},save=Mock(),kill=Mock()),
            planner=SimpleNamespace(converting=False,blocked={}),controls=SimpleNamespace(click=Mock(),movement=Mock()),
            teleport=Mock(),tap=Mock(),wait=Mock(),click=Mock(),inventory_scan_at=999,check=Mock(),open_quests=Mock())
        self.jobs=AdvancedJobs(self.r,self.temp.name)

    def test_transactions_and_blocking_dialogues_take_precedence(self):
        self.r.settings.update(planter_automation_enabled=True,balloon_conversion_enabled=True)
        s=state();s['advanced']['balloons']['pollen']=10000
        d=Decision('item_action','manual');self.assertEqual(self.jobs.choose(s,d,1000),d)
        s['dialogue']={'name':'NPC'};d=Decision('dialogue');self.assertEqual(self.jobs.choose(s,d,1000),d)

    def test_unknown_submission_does_not_repeat_after_restart(self):
        self.jobs.update('planter',phase='submitting',item='Ticket Planter')
        self.r.settings['planter_automation_enabled']=True
        other=AdvancedJobs(self.r,self.temp.name)
        self.assertEqual(other.record['planter']['phase'],'uncertain')
        self.assertEqual(other.choose(state(),Decision('gather','Spider Field'),1000).kind,'gather')
        self.r.tap.assert_not_called()

    def test_ant_only_scheduled_for_actual_ant_objective(self):
        self.r.settings['ant_automation_enabled']=True
        d=Decision('gather','Spider Field')
        self.assertEqual(self.jobs.choose(state(),d,1000),d)
        self.assertEqual(self.jobs.choose(state('Ant Field'),d,1000).target,'ant')
        self.jobs.update('ant',phase='uncertain')
        self.assertEqual(self.jobs.choose(state('Ant Field'),d,1000),d)

    def test_free_toy_cannot_purchase_with_tickets(self):
        s=state();s['advanced']['toys']['Field Booster']={'cost_type':'Ticket','cost_amount':1,'position':s['position']}
        self.assertFalse(self.jobs.use_toy(s,'Field Booster'))
        self.r.tap.assert_not_called()

    def test_free_toy_input_is_checkpointed_and_not_repeated_if_unconfirmed(self):
        s=state();s['activation']='Use the Field Booster E';s['advanced']['toys']['Field Booster']={
            'cost_type':None,'cost_amount':None,'position':s['position'],'cooldown':2700}
        self.r.state=lambda:s
        self.assertFalse(self.jobs.use_toy(s,'Field Booster'))
        self.r.tap.assert_called_once_with('e');self.assertEqual(self.jobs.record['toys']['Field Booster']['phase'],'unconfirmed')
        self.assertGreater(self.jobs.record['toys']['Field Booster']['next_at'],time.time())

    def test_ant_reward_close_is_verified_and_bounded(self):
        from bss_ant_amulet import RewardNeedsAttention
        s=state();prompt={'point':(20,20),'viewport':(1000,800)}
        s['ant_reward']={'signature':'reward','title':'Gold Ant Amulet','old_text':'+68% Convert Rate',
                         'new_text':'+70% Convert Rate','buttons':{'keep':prompt,'replace':prompt},'error':''}
        self.r.controls.aim=Mock();self.r.controls.release=Mock();self.r.notify=Mock();self.r.state=lambda:s
        self.jobs.update('ant',phase='timeout',started_at=time.time()-2000)
        with patch('bss_advanced.read_ant_reward',return_value=s['ant_reward']):
            for _ in range(3):self.jobs.ant_reward_step(s)
            with self.assertRaises(RewardNeedsAttention):self.jobs.ant_reward_step(s)
        self.assertEqual(self.r.click.call_count,3)
        self.assertEqual(self.jobs.record['ant']['reward']['phase'],'blocked')
        self.r.settings['advanced_progression_enabled']=False
        self.assertEqual(self.jobs.choose(s,Decision('gather','Spider Field'),time.time()).target,'ant_reward')

    def test_balloon_no_data_is_not_empty_and_no_inputs(self):
        s=state();s['advanced']['balloons']={'verified':False,'pollen':None}
        self.jobs.balloon_step(s);self.r.tap.assert_not_called()
        self.assertEqual(self.jobs.record['balloon']['phase'],'waiting')

    def test_balloon_completion_requires_observed_zero(self):
        s=state();self.jobs.update('balloon',phase='converting');self.jobs.balloon_step(s)
        self.assertEqual(self.jobs.record['balloon']['phase'],'done');self.assertFalse(self.r.planner.converting)

    def test_death_preserves_item_spend_records_and_backs_off_fights(self):
        self.jobs.update('planter',phase='uncertain',last_consumable_at=100)
        self.jobs.update('ant',phase='fighting');self.jobs.update('boss',phase='fighting')
        self.jobs.on_death()
        self.assertEqual(self.jobs.record['ant']['phase'],'died');self.assertEqual(self.jobs.record['boss']['phase'],'died')
        self.assertEqual(self.jobs.record['planter']['last_consumable_at'],100)

    def test_boss_missing_without_evidence_is_not_a_kill(self):
        s=state();self.r.reader.field_tokens=lambda _:[]
        self.jobs.update('boss',phase='fighting',field='Spider Field',id=44,name='stump snail',started_at=0,last_seen_at=0,damage=False)
        self.jobs.boss_step(s);self.r.activity.kill.assert_not_called()
        self.assertEqual(self.jobs.record['boss']['phase'],'missing')

    def test_planter_reconciliation_never_uses_another_item(self):
        s=state();row={'id':7,'type':'Ticket Planter','field':'Spider Field','position':(0,8,0),'growth':5}
        self.jobs.update('planter',phase='reconcile',target=row,item='Ticket Planter',field='Spider Field')
        self.r.state=lambda:dict(s,activation="Harvest the Ticket Planter (It's still growing) E")
        self.jobs.planter_step(s)
        self.assertEqual(self.jobs.record['planter']['phase'],'growing');self.r.tap.assert_not_called()
        self.assertEqual(self.jobs.record['planter']['placement_proofs']['7']['job_id'],'job')

    def test_growing_planter_is_never_harvested(self):
        s=state();row={'id':7,'type':'Ticket Planter','field':'Spider Field','position':(0,8,0),'growth':99.9}
        self.jobs.update('planter',phase='harvest_ready',target=row);s['advanced']['planters']['rows']=[row]
        self.jobs.planter_step(s);self.r.tap.assert_not_called()

    def test_natural_sprout_never_spends_a_magic_bean(self):
        self.r.settings['sprout_automation_enabled']=True;s=state();s['advanced']['sprouts']=[{'id':9,'field':'Spider Field'}]
        d=self.jobs.choose(s,Decision('gather','Spider Field'),1000)
        self.assertEqual(d.target,'sprout');self.r.tap.assert_not_called()

    def test_live_sprout_in_other_field_is_not_misreported_as_destroyed(self):
        self.r.settings['sprout_automation_enabled']=True;s=state();s['advanced']['sprouts']=[{'id':9,'field':'Spider Field'}]
        self.jobs.update('sprout',phase='growing',id=9,field='Spider Field')
        base=Decision('gather','Bamboo Field');self.assertEqual(self.jobs.choose(s,base,1000),base)
        self.assertEqual(self.jobs.record['sprout']['phase'],'deferred')

    def test_exact_new_planter_gets_proof_after_one_consumption(self):
        from bss_item_io import ItemIO
        s=state();row={'id':7,'type':'Ticket Planter','field':'Spider Field','position':(0,5,0),'growth':0}
        after=state();after['advanced']['planters']['unbound']=[row]
        self.r.controls.drag=Mock();self.r.reader.item_prompt=lambda:None;self.r.state=lambda:after
        self.jobs.observe=Mock(return_value=after)
        self.jobs.update('planter',phase='place_ready',target={'item':'Ticket Planter','field':'Spider Field','nectar':'Motivating'})
        with patch('bss_item_io.ItemIO') as io:
            io.return_value.inventory.return_value={'Ticket Planter':2}
            io.return_value.source.return_value={'point':(10,10),'viewport':(1000,800)}
            self.jobs.planter_step(s)
        self.r.controls.drag.assert_called_once()
        self.assertEqual(self.jobs.record['planter']['before_count'],2)
        self.assertEqual(self.jobs.record['planter']['world_id'],7)
        self.assertIn('7',self.jobs.record['planter']['placement_proofs'])

    def test_restarted_planter_uncertain_can_only_reconcile_existing_plant(self):
        self.r.settings['planter_automation_enabled']=True;s=state()
        row={'id':7,'type':'Ticket Planter','field':'Spider Field','position':(0,5,0),'growth':10}
        s['advanced']['planters']['unbound']=[row]
        self.jobs.update('planter',phase='uncertain',item='Ticket Planter',field='Spider Field')
        self.assertEqual(self.jobs.choose(s,Decision('gather','Spider Field'),1000).target,'planter')
        self.assertEqual(self.jobs.record['planter']['phase'],'reconcile');self.r.tap.assert_not_called()


class AssetTests(unittest.TestCase):
    def test_only_complete_asset_at_pointer_start_counts(self):
        proc=SimpleNamespace(ptr=lambda _:0x100000001,read=Mock(return_value=b'rbxassetid://1629649299\0rbxassetid://999999999\0'))
        a=AssetCatalog(SimpleNamespace(proc=proc))
        self.assertEqual(a.at_offset(1,20),'1629649299')
        proc.read.return_value=b'neighbor data rbxassetid://1629649299\0'
        self.assertIsNone(a.at_offset(1,20))


class BoostRoutingTests(unittest.TestCase):
    def test_live_boost_breaks_equal_objectives_without_replacing_them(self):
        from test_bss_progression import state as sample,settings as config,FIELDS
        from bss_progression import Planner,parse_task
        quests=(Quest('Fields',tuple(parse_task('Collect 10 Pollen from the '+f+'. 0/10',FIELDS)
                                   for f in ('Cactus Field','Spider Field'))),)
        s=sample(quests=quests,advanced={'buffs':{'verified':True,'values':{'Spider Field':{}}}})
        self.assertEqual(Planner().choose(s,1000,config()).target,'Spider Field')
        s['advanced']['buffs']['values']={'Pine Tree Forest':{}}
        self.assertIn(Planner().choose(s,1000,config()).target,('Cactus Field','Spider Field'))

    def test_unverified_buff_does_not_change_routing(self):
        from test_bss_progression import state as sample,settings as config,FIELDS
        from bss_progression import Planner,parse_task
        quests=(Quest('Fields',tuple(parse_task('Collect 10 Pollen from the '+f+'. 0/10',FIELDS)
                                   for f in ('Cactus Field','Spider Field'))),)
        baseline=Planner().choose(sample(quests=quests),1000,config()).target
        s=sample(quests=quests,advanced={'buffs':{'verified':False,'values':{'Spider Field':{}}}})
        self.assertEqual(Planner().choose(s,1000,config()).target,baseline)


if __name__=='__main__':unittest.main()
