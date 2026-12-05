"""Gear budgets, exact recipes, durable commits and fake Blender inputs."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bss_equipment import GEAR,RECIPES,REQUIRED,PRIMARY_ITEM,EquipmentGoals,craftable,deficits,purchase_valid,primary_purchase_valid,valid_recipe
from bss_progression import Decision,Planner,shop_commit_action
from test_bss_progression import state,settings
from bss_macro import Runner


def inventory(**values):
    result=dict.fromkeys(REQUIRED,0);result.update(values);return result


class GearRulesTests(unittest.TestCase):
    def test_exact_requested_gear_budget_and_materials(self):
        self.assertEqual(sum(g['price'] for g in GEAR.values()),35000000)
        missing=deficits([],inventory(**{'Blue Extract':1}))
        self.assertEqual(missing,{'Enzymes':5,'Glue':3,'Glitter':1,'Oil':5,'Red Extract':3,'Blue Extract':2})

    def test_owned_gear_or_verified_receipt_is_not_purchased_again(self):
        missing=deficits(["Beekeeper's Mask"],inventory(),["Beekeeper's Boots"])
        self.assertFalse(missing)

    def test_magic_bean_is_reserved_for_glitter_not_planted(self):
        stock=inventory(**{'Moon Charm':59,'Magic Bean':0})
        self.assertIsNone(craftable({'Glitter':1},stock))
        stock['Magic Bean']=1
        self.assertEqual(craftable({'Glitter':1},stock),'Glitter')

    def test_only_affordable_whitelisted_recipes_are_selected(self):
        stock=inventory(Pineapple=143,**{'Royal Jelly':35})
        self.assertEqual(craftable({'Enzymes':5},stock),'Enzymes')
        stock['Royal Jelly']=9
        self.assertIsNone(craftable({'Enzymes':5},stock))
        self.assertIsNone(craftable({'Star Jelly':1},stock))

    def test_gumdrops_can_be_prepared_for_glue_with_owned_fruit(self):
        stock=inventory(Pineapple=6,Strawberry=6,Blueberry=6,**{'Royal Jelly':10})
        self.assertEqual(craftable({'Glue':3},stock),'Gumdrops')
        stock['Royal Jelly']=0
        self.assertIsNone(craftable({'Glue':3},stock))

    def test_recipe_name_and_all_amounts_must_match(self):
        self.assertTrue(valid_recipe({'name':'Enzymes','ingredients':[10,50]},'Enzymes'))
        self.assertFalse(valid_recipe({'name':'Oil','ingredients':[10,50]},'Enzymes'))
        self.assertFalse(valid_recipe({'name':'Enzymes','ingredients':[10,50,1]},'Enzymes'))

    def test_purchase_requires_exact_item_price_recipe_and_reserve(self):
        shop={'name':"Beekeeper's Mask",'cost':'20,000,000 Honey','can_buy':True,'ingredient_counts':[5,3,1]}
        stock=inventory(Enzymes=5,Glue=3,Glitter=1)
        self.assertTrue(purchase_valid(shop,shop['name'],stock,21000000))
        for change in ({'cost':'20 Tickets'},{'ingredient_counts':[5,3,2]},{'can_buy':False},{'name':'Honey Mask'}):
            self.assertFalse(purchase_valid(dict(shop,**change),"Beekeeper's Mask",stock,66000000))
        self.assertFalse(purchase_valid(shop,shop['name'],stock,20000000))
        self.assertFalse(purchase_valid(shop,shop['name'],stock,66000000,spent=20000000))

    def test_dipper_requires_exact_honey_price_no_materials_and_own_budget(self):
        shop={'name':PRIMARY_ITEM,'cost':'150,000,000 Honey','can_buy':True,'ingredient_counts':[]}
        self.assertTrue(primary_purchase_valid(shop,PRIMARY_ITEM,150100000))
        self.assertFalse(primary_purchase_valid(shop,PRIMARY_ITEM,150000000))
        self.assertFalse(primary_purchase_valid(shop,PRIMARY_ITEM,300000000,spent=150000000))
        for change in ({'cost':'150,000,000 Tickets'},{'cost':'200,000,000 Honey'},
                       {'ingredient_counts':[1]},{'name':'Porcelain Port-O-Hive'},{'can_buy':False}):
            self.assertFalse(primary_purchase_valid(dict(shop,**change),PRIMARY_ITEM,300000000))

    def test_blender_overlay_prevents_regular_gather_input(self):
        self.assertEqual(Planner().choose(state(blender={'name':'Enzymes'}),0,settings()).kind,'close_blender')

    def test_menu_blender_and_shop_clicks_refresh_hover_inside_the_button(self):
        for path in (['Menus','ChildTabs','Quests Tab'],['Blender','Box','CloseButton'],['Shop','Scroller','RightButton']):
            with self.subTest(path=path):
                button={'path':path,'point':(84,130),'viewport':(2560,1440),'rect':(60,106,48,48)}
                r=Runner.__new__(Runner);r.check=Mock();r.wait=Mock();r.settings={}
                r.reader=SimpleNamespace(button=Mock(return_value=button))
                r.controls=SimpleNamespace(aim=Mock(),click=Mock(return_value=True))
                r.click(button)
                self.assertEqual(r.controls.aim.call_count,2)
                for call in r.controls.aim.call_args_list:
                    x,y=call.args[0];self.assertTrue(60<x<108 and 106<y<154)
                r.controls.click.assert_called_once()


class GearControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.stock=inventory(Pineapple=143,**{'Royal Jelly':35,'Gumdrops':109,'Sunflower Seed':221,'Strawberry':220,'Blueberry':429,'Moon Charm':59,'Blue Extract':1})
        self.runner=SimpleNamespace(settings=dict(settings(),account='A'),notify=Mock())
        self.goal=EquipmentGoals(self.runner,Path(self.tmp.name));self.goal.inventory=self.stock.copy();self.goal.inventory_at=10**12
        self.s=state(equipment=[],hive={'bees':25},fields={n:{} for n in ('Pineapple Patch','Spider Field','Sunflower Field','Pine Tree Forest','Strawberry Field','Bamboo Field','Clover Field')})
        self.base=Decision('gather','Bamboo Field','quest')

    def test_missing_inventory_is_read_before_any_material_use(self):
        self.goal.inventory=None;self.goal.inventory_at=0
        self.assertEqual(self.goal.choose(self.s,10,self.base,{}).kind,'gear_inventory')

    def test_survival_dialogue_and_reward_preempt_equipment_actions(self):
        for kind in ('recover','convert','npc','dialogue','close_blender'):
            d=Decision(kind);self.assertIs(self.goal.choose(self.s,10,d,{}),d)

    def test_only_requested_completed_gear_ends_the_plan(self):
        self.s['equipment']=list(GEAR)
        self.assertIs(self.goal.choose(self.s,10,self.base,{}),self.base)

    def test_already_started_job_is_not_orphaned_after_gear_is_obtained(self):
        self.s['equipment']=list(GEAR);self.goal.job={'item':'Oil','done':0,'total':1}
        self.goal.blender_at=20
        self.assertIs(self.goal.choose(self.s,10,self.base,{}),self.base)
        self.assertEqual(self.goal.choose(self.s,21,self.base,{}).kind,'gear_blender')

    def test_active_blender_job_does_not_start_a_duplicate_before_recheck(self):
        self.goal.job={'item':'Enzymes','done':0,'total':1};self.goal.blender_at=100
        self.assertEqual(self.goal.choose(self.s,10,self.base,{}).kind,'gather')
        self.assertEqual(self.goal.choose(self.s,101,self.base,{}).kind,'gear_blender')

    def test_adaptive_work_choice_exposes_comparison_instead_of_fixed_time_ratio(self):
        self.goal.blender_at=10**12;self.goal.started=0
        result=self.goal.choose(self.s,1,self.base,{})
        self.assertEqual(result.kind,'gather')
        self.assertIn('성장 판단',result.reason)
        self.assertTrue(self.goal.strategy.report['alternatives'])

    def test_excluded_or_blocked_material_fields_are_not_used(self):
        self.goal.blender_at=10**12;self.goal.started=0
        self.runner.settings['excluded_fields']=['Pineapple Patch']
        result=self.goal.choose(self.s,1,self.base,{'Spider Field':100})
        self.assertNotIn(result.target,('Pineapple Patch','Spider Field'))

    def test_saving_defers_ready_accessories_but_preserves_active_craft(self):
        self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        self.s['honey']=70000000;self.stock.update(Enzymes=5,Glue=3,Glitter=1)
        self.goal.inventory=self.stock.copy()
        self.goal.record['craft']={'item':'Oil','quantity':1}
        self.goal.job={'item':'Oil','done':0,'total':1};self.goal.blender_at=100
        result=self.goal.choose(self.s,10,self.base,{})
        self.assertEqual(result.kind,'gather');self.assertIn('저축',result.reason)
        self.assertEqual(self.goal.record['craft']['item'],'Oil')
        self.assertEqual(self.goal.choose(self.s,101,self.base,{}).kind,'gear_blender')
        progress=self.goal.progress(self.s)
        self.assertEqual(progress['primary_goal']['remaining_honey'],80100000)
        self.assertIn("Beekeeper's Mask",progress['primary_goal']['deferred_purchases'])

    def test_reaching_savings_target_purchases_only_dipper_even_before_inventory_refresh(self):
        self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        self.s['honey']=150100000;self.goal.inventory=None;self.goal.inventory_at=0
        decision=self.goal.choose(self.s,10,self.base,{})
        self.assertEqual((decision.kind,decision.target),('gear_purchase',PRIMARY_ITEM))

    def test_owned_dipper_allows_prepared_accessories_again(self):
        self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        self.s['equipment']=[PRIMARY_ITEM];self.s['honey']=30000000
        self.goal.inventory.update(Enzymes=5,Glue=3,Glitter=1)
        decision=self.goal.choose(self.s,10,self.base,{})
        self.assertEqual((decision.kind,decision.target),('gear_purchase',"Beekeeper's Mask"))

    def test_restart_reconciles_dipper_intent_once_with_separate_budget(self):
        self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        self.s['equipment']=[PRIMARY_ITEM]
        self.goal.record.update(purchase={'item':PRIMARY_ITEM,'price':150000000},craft={'item':'Glue'})
        self.goal.blender_at=100
        self.goal.choose(self.s,10,self.base,{})
        self.goal.choose(self.s,11,self.base,{})
        self.assertEqual(self.goal.record['spent'],0)
        self.assertEqual(self.goal.record['primary_spent'],150000000)
        self.assertNotIn('purchase',self.goal.record)
        self.assertEqual(self.goal.record['craft'],{'item':'Glue'})

    def test_unresolved_dipper_payment_blocks_all_further_purchases(self):
        self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        self.s['honey']=300000000;self.goal.record['purchase']={'item':PRIMARY_ITEM}
        self.assertIs(self.goal.choose(self.s,10,self.base,{}),self.base)
        self.assertEqual(self.goal.record['purchase'],{'item':PRIMARY_ITEM})
        self.assertIn('결제/제작 차단',self.goal.last_error)

    def fake_blender(self):
        r=self.runner;self.page='Red Extract';self.open=True;self.quantity=False;self.job=None;self.actions=[]
        def view():
            return {'name':self.page,'ingredients':list(RECIPES[self.page].values()),
                    'quantity':'1' if self.quantity else None,'progress':self.job} if self.open else None
        r.reader=SimpleNamespace(blender=view,button=lambda *p:p)
        r.state=lambda:dict(self.s,honey=66000000)
        r.wait=lambda *_:None;r.stop_walking=Mock()
        def scan():self.goal.inventory=self.stock.copy();self.goal.inventory_at=10**12
        self.goal.scan_inventory=scan
        self.goal.open_blender=lambda:setattr(self,'open',True)
        def click(path):
            self.actions.append(path)
            last=path[-1]
            if last=='ForwardButton':
                pages=list(RECIPES);self.page=pages[(pages.index(self.page)+1)%len(pages)]
            elif last=='SelectButton':self.quantity=True
            elif last=='ConfirmButton':
                saved=json.loads(self.goal.path.read_text(encoding='utf-8'))['A']['craft']
                self.assertEqual(saved['item'],self.page)
                for raw,n in RECIPES[self.page].items():self.stock[raw]-=n
                self.job={'item':self.page,'done':0,'total':1};self.quantity=False
            elif last=='CloseButton':self.open=False
            elif last=='EndButton':
                self.stock[self.job['item']]+=self.job['total'];self.job=None
        r.click=click

    def test_craft_intent_is_durable_before_single_confirm_and_no_speedup(self):
        self.fake_blender();self.goal.blender()
        self.assertEqual(self.stock['Pineapple'],93);self.assertEqual(self.stock['Royal Jelly'],25)
        self.assertEqual(self.goal.job['item'],'Enzymes')
        self.assertEqual(sum(p[-1]=='ConfirmButton' for p in self.actions),1)
        self.assertFalse(any('TicketButton' in p or 'EndButton' in p for p in self.actions))
        self.assertFalse(self.open)

    def test_unfinished_queue_is_never_cancelled_or_replaced(self):
        self.fake_blender();self.job={'item':'Oil','done':0,'total':5}
        self.goal.blender()
        self.assertFalse(any(p[-1] in ('ConfirmButton','EndButton') for p in self.actions))
        self.assertEqual(self.goal.job['total'],5)

    def test_finished_queue_requires_observed_inventory_increase(self):
        self.fake_blender();self.job={'item':'Enzymes','done':1,'total':1}
        self.goal.blender()
        self.assertEqual(self.stock['Enzymes'],1)
        self.assertEqual(sum(p[-1]=='EndButton' for p in self.actions),1)
        self.assertIsNone(self.goal.job)

    def test_changed_resources_with_unresolved_commit_stop_instead_of_recraft(self):
        self.fake_blender();self.goal.record['craft']={'item':'Enzymes','quantity':1,'before':{'Pineapple':193,'Royal Jelly':45,'Enzymes':0}}
        with self.assertRaisesRegex(RuntimeError,'불확실'):self.goal.blender()
        self.assertFalse(any(p[-1]=='ConfirmButton' for p in self.actions))

    def test_inventory_is_account_scoped(self):
        self.goal.record['craft']={'item':'Enzymes'};self.goal.save()
        other=EquipmentGoals(SimpleNamespace(settings={'account':'B'}),Path(self.tmp.name))
        self.assertFalse(other.record.get('craft'))

    def fake_purchase(self,price='20,000,000 Honey'):
        self.stock.update(Enzymes=5,Glue=3,Glitter=1)
        self.goal.scan_inventory=lambda:setattr(self.goal,'inventory',self.stock.copy())
        s=dict(self.s,honey=66000000,shop_entries={'Mountaintop':(0,3,0)},shop={
            'name':"Beekeeper's Mask",'cost':price,'can_buy':True,'buy':'buy','next':'next'})
        self.runner.state=lambda:s;self.runner.wait=lambda *_:None;self.runner.teleport=Mock()
        self.runner.reader=SimpleNamespace(shop_ingredient_counts=lambda:[5,3,1])
        self.runner.close_shop=Mock();clicks=[]
        def click(button):
            clicks.append(button)
            if button=='buy':
                saved=json.loads(self.goal.path.read_text(encoding='utf-8'))['A']['purchase']
                self.assertEqual(saved['item'],"Beekeeper's Mask")
                s['equipment']=["Beekeeper's Mask"];s['honey']-=20000000
        self.runner.click=click
        return s,clicks

    def test_purchase_commits_once_and_requires_equipment_evidence(self):
        s,clicks=self.fake_purchase();self.goal.purchase("Beekeeper's Mask")
        self.assertEqual(clicks,['buy']);self.assertEqual(self.goal.record['spent'],20000000)
        self.assertIn("Beekeeper's Mask",self.goal.record['completed'])
        self.assertNotIn('purchase',self.goal.record)
        self.runner.close_shop.assert_called_once()

    def test_wrong_live_price_never_reaches_buy_or_creates_commit(self):
        _,clicks=self.fake_purchase('25,000,000 Honey')
        self.assertFalse(self.goal.purchase("Beekeeper's Mask"))
        self.assertFalse(clicks);self.assertNotIn('purchase',self.goal.record)
        self.assertFalse(self.goal.purchase_ready("Beekeeper's Mask"))
        self.runner.close_shop.assert_called_once()

    def test_material_gear_craft_item_label_is_a_commit_action_but_unequip_is_not(self):
        self.assertEqual(shop_commit_action('Craft Item'),'craft')
        self.assertEqual(shop_commit_action('Buy'),'buy')
        self.assertEqual(shop_commit_action('<b>아이템 제작</b>'),'craft')
        for text in ('Owned','Equip','Unequip','Cannot Buy','Buy for 500 Robux','Not Enough Honey'):
            self.assertFalse(shop_commit_action(text))

    def test_uncertain_purchase_preserves_journal_and_continues_quests_without_second_click(self):
        s,clicks=self.fake_purchase()
        self.runner.click=lambda button:clicks.append(button)
        self.assertFalse(self.goal.purchase("Beekeeper's Mask"))
        self.assertEqual(clicks,['buy'])
        self.assertIn('purchase',self.goal.record)
        self.assertEqual(self.goal.record['spent'],0)
        self.assertIs(self.goal.choose(s,10,self.base,{}),self.base)
        self.assertEqual(clicks,['buy'])
        restarted=EquipmentGoals(self.runner,Path(self.tmp.name))
        self.assertIs(restarted.choose(s,20,self.base,{}),self.base)
        self.assertIn('purchase',restarted.record)

    def test_purchase_failure_backoff_persists_and_three_failures_suspend_only_that_item(self):
        self.fake_purchase('25,000,000 Honey')
        for _ in range(3):self.assertFalse(self.goal.purchase("Beekeeper's Mask"))
        record=self.goal.record['purchase_deferrals']["Beekeeper's Mask"]
        self.assertTrue(record['blocked']);self.assertEqual(record['attempts'],3)
        restarted=EquipmentGoals(self.runner,Path(self.tmp.name))
        self.assertFalse(restarted.purchase_ready("Beekeeper's Mask"))
        self.assertTrue(restarted.purchase_ready("Beekeeper's Boots"))

    def test_uncertain_payment_is_reconciled_once_when_equipment_is_observed_later(self):
        s,clicks=self.fake_purchase();self.runner.click=lambda button:clicks.append(button)
        self.goal.purchase("Beekeeper's Mask")
        s['equipment']=["Beekeeper's Mask"]
        self.goal.choose(s,10,self.base,{})
        self.goal.choose(s,11,self.base,{})
        self.assertEqual(self.goal.record['spent'],20000000)
        self.assertNotIn('purchase',self.goal.record)
        self.assertNotIn("Beekeeper's Mask",self.goal.record.get('purchase_deferrals',{}))
        self.assertEqual(clicks,['buy'])

    def test_already_equipped_item_skips_shop_and_spending(self):
        s,clicks=self.fake_purchase();s['equipment']=["Beekeeper's Mask"]
        self.goal.purchase("Beekeeper's Mask")
        self.assertFalse(clicks);self.runner.teleport.assert_not_called()
        self.assertEqual(self.goal.record['spent'],0)


    def test_dipper_purchase_writes_intent_before_click_and_verifies_equipment(self):
        self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        self.goal.scan_inventory=Mock()
        s=dict(self.s,honey=150100000,shop_entries={'Mountaintop':(0,3,0)},shop={
            'name':PRIMARY_ITEM,'cost':'150,000,000 Honey','can_buy':True,'buy':'buy','next':'next'})
        self.runner.state=lambda:s;self.runner.wait=lambda *_:None;self.runner.teleport=Mock()
        self.runner.reader=SimpleNamespace(shop_ingredient_counts=lambda:[])
        self.runner.close_shop=Mock();clicks=[]
        def click(button):
            self.assertEqual(json.loads(self.goal.path.read_text(encoding='utf-8'))['A']['purchase']['item'],PRIMARY_ITEM)
            clicks.append(button);s['equipment']=[PRIMARY_ITEM];s['honey']-=150000000
        self.runner.click=click
        self.goal.purchase(PRIMARY_ITEM)
        self.assertEqual(clicks,['buy']);self.assertEqual(self.goal.record['spent'],0)
        self.assertEqual(self.goal.record['primary_spent'],150000000)
        self.assertIn(PRIMARY_ITEM,self.goal.record['completed'])
        self.assertNotIn('purchase',self.goal.record)

    def test_direct_accessory_purchase_is_blocked_during_savings(self):
        _,clicks=self.fake_purchase();self.runner.settings['primary_gear_goal']=PRIMARY_ITEM
        with self.assertRaisesRegex(RuntimeError,'보류'):self.goal.purchase("Beekeeper's Mask")
        self.assertFalse(clicks)


if __name__=='__main__':unittest.main()
