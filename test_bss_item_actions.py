import json
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

from bss_item_actions import ItemActions,arm_expansion,load,save,queue,cell_signature,SLOT_PRICES
from bss_item_io import project,safe_cell_point,prompt_allows
from bss_post35 import apply_routes
from bss_progression import Decision
from bss_progression import shop_commit_action
from bss_reader import Reader
from bss_color_fields import unavailable_reason


def hive(n=34):
    return [dict(key=f'C{i}',id=i,type='BasicBee' if i<n else 'Empty',locked=i>=n,gifted=False,
                 position=(i*4,0,-30) if i<n else None) for i in range(50)]


class ItemActionsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.data=Path(self.temp.name)
        self.cells=hive();self.cfg={'account':'A','private_server_job_id':'job','honey_reserve':100000}
        self.activity=SimpleNamespace(record={'inventory':{'observed_at':time.time(),'items':{'Star Jelly':1,'Basic Egg':0,'Oil':2}}},save=Mock())
        self.r=SimpleNamespace(settings=self.cfg,reader=SimpleNamespace(hive_cells=lambda:deepcopy(self.cells)),
            activity=self.activity,controls=SimpleNamespace(release=Mock()),walker=SimpleNamespace(reset=Mock()),
            notify=Mock(),check=Mock(),close_shop=Mock(),open_quests=Mock())
        self.controller=ItemActions(self.r,self.data);self.controller.scan_at=float('inf')
        self.activity.record['item_hive']={'observed_at':time.time(),'cells':self.cells}
        self.state={'honey':300000000,'hive':{'bees':34}}

    def test_one_shot_cannot_be_rearmed_after_completion_or_uncertainty(self):
        p=arm_expansion(self.data,'A',self.cells)
        self.assertEqual(p['slot_price'],209117953)
        for phase in ['waiting','done','uncertain','cancelled']:
            records=load(self.data);records['A']['expansion']['phase']=phase;save(self.data,records)
            again=arm_expansion(self.data,'A',hive(35))
            self.assertEqual(again['id'],p['id']);self.assertEqual(again['phase'],phase)

    def test_waits_for_both_slot_egg_budget_and_star_jelly(self):
        arm_expansion(self.data,'A',self.cells);base=Decision('gather','Rose Field')
        self.assertEqual(self.controller.choose(base,dict(self.state,honey=209117953)),base)
        self.activity.record['inventory']['items']['Star Jelly']=0
        self.assertEqual(self.controller.choose(base,self.state),base)
        self.activity.record['inventory']['items']['Star Jelly']=1
        self.assertEqual(self.controller.choose(base,self.state).target,'expansion')

    def test_external_slot_change_does_not_purchase_another_slot(self):
        arm_expansion(self.data,'A',self.cells);self.activity.record['item_hive']['cells']=hive(35)
        self.controller.choose(Decision('gather'),self.state)
        self.assertEqual(load(self.data)['A']['expansion']['phase'],'blocked')

    def test_restart_during_submit_never_replays(self):
        arm_expansion(self.data,'A',self.cells);records=load(self.data)
        records['A']['expansion']['phase']='submitting';save(self.data,records)
        self.controller.choose(Decision('gather'),self.state)
        self.assertEqual(load(self.data)['A']['expansion']['phase'],'uncertain')

    def test_full_sequence_uses_only_the_single_new_cell_and_is_durable(self):
        arm_expansion(self.data,'A',self.cells);owner=self;calls=[]
        class IO:
            def __init__(self,r):pass
            def inventory(self):return {'Star Jelly':1}
            def cells(self):return deepcopy(owner.cells)
            def buy(self,item,limit,commit,verify,op,**kw):
                calls.append((item,op));commit(op,{'before':True})
                if item=='Hive Slot':owner.cells[34].update(locked=False,type='Empty',position=(136,0,-30))
                verify(op,{'after':True})
            def use(self,item,target,commit,verify,op):
                calls.append((item,target['key']));commit(op,{'target':target})
                self_cell=owner.cells[34]
                if item=='Basic Egg':self_cell['type']='BasicBee'
                else:self_cell.update(type='HastyBee',gifted=True)
                verify(op,{'cell':cell_signature(self_cell)})
        self.r.state=Mock(return_value=self.state)
        with patch('bss_item_io.ItemIO',IO):
            self.controller.execute('expansion');self.controller.execute('expansion')
        self.assertEqual(calls,[('Hive Slot','slot'),('Basic Egg','egg'),('Basic Egg','C34'),('Star Jelly','C34')])
        self.assertEqual(load(self.data)['A']['expansion']['phase'],'done')
        self.assertTrue(all(c['type']=='BasicBee' for c in self.cells[:34]))

    def test_resume_after_purchases_does_not_buy_slot_or_egg_again(self):
        p=arm_expansion(self.data,'A',self.cells)
        self.cells[34].update(type='Empty',locked=False,position=(136,0,-30))
        records=load(self.data);p=records['A']['expansion']
        p.update(phase='blocked',new_cell=cell_signature(self.cells[34]),ops={'slot':{'phase':'done'},'egg':{'phase':'done'}})
        save(self.data,records);self.controller.resume_expansion()
        owner=self;calls=[]
        class IO:
            def __init__(self,r):pass
            def inventory(self):return {'Star Jelly':1,'Basic Egg':1}
            def cells(self):return deepcopy(owner.cells)
            def buy(self,*a,**kw):raise AssertionError('must never purchase again')
            def use(self,item,target,commit,verify,op):
                calls.append(item);commit(op,{'target':target})
                owner.cells[34].update(type='HastyBee',gifted=item=='Star Jelly')
                verify(op,{'cell':cell_signature(owner.cells[34])})
        with patch('bss_item_io.ItemIO',IO):self.controller.execute('expansion')
        self.assertEqual(calls,['Basic Egg','Star Jelly'])
        self.assertEqual(load(self.data)['A']['expansion']['phase'],'done')

    def test_reserved_star_cannot_be_spent_on_other_bee_from_phone(self):
        arm_expansion(self.data,'A',self.cells)
        now=time.time();state={'observed_at':now,'honey':300000000,'inventory':self.activity.record['inventory'],
                              'item_hive':{'observed_at':now,'cells':self.cells}}
        with self.assertRaisesRegex(ValueError,'예약'):queue(self.data,self.cfg,state,'use','Star Jelly',cell_signature(self.cells[0]))

    def test_no_item_use_with_stale_or_changed_cell(self):
        now=time.time();state={'observed_at':now,'honey':300000000,'inventory':self.activity.record['inventory'],
                              'item_hive':{'observed_at':now,'cells':self.cells}}
        changed=cell_signature(self.cells[0]);changed['type']='MythicBee'
        state['inventory']['items']['Royal Jelly']=1
        with self.assertRaises(ValueError):queue(self.data,self.cfg,state,'use','Royal Jelly',changed)
        with self.assertRaises(ValueError):queue(self.data,self.cfg,state,'buy','Robux',None)


class ItemGeometryTests(unittest.TestCase):
    def test_honey_buy_label_never_accepts_other_currency_or_ambiguous_quantity(self):
        self.assertEqual(shop_commit_action('Buy for 10,000,000 Honey'),'buy')
        self.assertEqual(shop_commit_action('Buy for 100 Honey'),'buy')
        for label in ('Buy for 10 Robux','Buy for 100 Tickets',"Can't afford",'Buy for 0 Honey'):
            self.assertEqual(shop_commit_action(label),'')

    def test_duplicate_row_names_are_resolved_by_item_label(self):
        r=Reader.__new__(Reader);r.sg=0
        r.path=Mock(return_value=1)
        r.tree=SimpleNamespace(children=lambda o:[2,3] if o==1 else [],name=lambda o:'EggRow')
        r.child=lambda o,n,*_: {(2,'TypeName'):20,(3,'TypeName'):30,(2,'EggSlot'):200,(3,'EggSlot'):300}.get((o,n))
        r.text=lambda o:{20:'Basic Egg',30:'Star Jelly'}[o]
        self.assertEqual(r._inventory_slot_object('Star Jelly'),300)
        self.assertEqual(r._inventory_slot_object('Basic Egg'),200)

    def test_projection_and_cell_clearance(self):
        cam={'position':(0,0,0),'rotation':(1,0,0,0,1,0,0,0,1),'viewport':(1920,1080),'fov':70}
        self.assertEqual(project((0,0,-20),cam),(960,540));self.assertIsNone(project((0,0,20),cam))
        cell=dict(key='A',id=1,type='Empty',locked=False,gifted=False,position=(0,0,-20))
        self.assertEqual(safe_cell_point([cell],cell_signature(cell),cam),(960,540))
        other=dict(cell,key='B',id=2,position=(.01,0,-20))
        self.assertIsNone(safe_cell_point([cell,other],cell_signature(cell),cam))

    def test_item_and_single_quantity_required_and_robux_rejected(self):
        prompt={'yes':{},'no':{},'text':'Use Star Jelly on Basic Bee?','quantities':['1']}
        prompt['yes']={'path':['yes']};prompt['no']={'path':['no']}
        self.assertTrue(prompt_allows(prompt,'Star Jelly'))
        self.assertFalse(prompt_allows(dict(prompt,quantities=['10']),'Star Jelly'))
        self.assertFalse(prompt_allows(dict(prompt,text='Buy Star Jelly with Robux?'),'Star Jelly'))
        self.assertFalse(prompt_allows(prompt,'Royal Jelly'))
        transform=dict(prompt,text='Transform Lion Bee?')
        self.assertTrue(prompt_allows(transform,'Star Jelly',{'type':'LionBee'}))
        self.assertFalse(prompt_allows(transform,'Star Jelly',{'type':'BasicBee'}))


class Post35Tests(unittest.TestCase):
    def test_only_actual_35_bees_unlocks_requested_comparison_once(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'config.json';cfg={'compare_35_fields_enabled':True,'account':'A','excluded_fields':['Ant Field','Coconut Field','Pepper Patch'],'color_field_candidates':{'Red':['Rose Field'],'White':['Pumpkin Patch']}}
            p.write_text(json.dumps(cfg),encoding='utf-8')
            self.assertFalse(apply_routes(cfg,{'hive':{'bees':34}},p))
            self.assertTrue(apply_routes(cfg,{'hive':{'bees':35}},p))
            self.assertEqual(cfg['color_field_candidates']['Red'],['Rose Field','Pepper Patch'])
            self.assertEqual(cfg['color_field_candidates']['White'],['Pumpkin Patch','Coconut Field'])
            self.assertEqual(cfg['excluded_fields'],['Ant Field'])
            self.assertFalse(apply_routes(cfg,{'hive':{'bees':35}},p))

    def test_live_coconut_crab_blocks_field_comparison(self):
        s={'fields':{'Coconut Field':{}},'hive':{'bees':35},'monsters':[{'name':'Coconut Crab','health':100000}]}
        self.assertIn('크랩',unavailable_reason('Coconut Field',s,{}, {},0))


if __name__=='__main__':unittest.main()
