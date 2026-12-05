"""Specific quest routing and authorized Golden Rake purchase regressions."""
import unittest
import tempfile,json
from pathlib import Path
from unittest.mock import patch
from bss_progression import Planner,Quest,parse_task,pending_purchase_goal,goal_purchase_allowed
from bss_macro import Runner
from bss_reader import ObservationError

GOAL={'item':'Golden Rake','shop':'Mountaintop','price':20000000,'minimum_bees':25,'enabled':True}

def state():
    fields={name:{'colors':{'Blue':1,'Red':0,'White':0}} for name in ('Stump Field','Clover Field')}
    return dict(health=100,max_health=100,quest_panel_ready=True,dialogue=None,capacity=1000,pollen=0,
                honey=19000000,equipment=['Bubble Wand'],hive={'bees':25},alerts=[],fields=fields,
                quests=(Quest('Solo On The Stump',(parse_task('Collect 1,000,000 Pollen from the Stump Field. 0/1,000,000',fields),)),
                        Quest('Ladybug Poppers',(parse_task('Defeat 30 Ladybugs. 8/30',fields),))))

def settings():
    return dict(quest_npcs=[],auto_buy=False,fallback_field='Clover Field',shop_check_seconds=1200,
                hunt_monsters=True,monster_fields={'Ladybugs':['Clover Field']},excluded_fields=[],
                minimum_bees={'Stump Field':10},purchase_goals=[dict(GOAL)])

class QuestPurchaseTests(unittest.TestCase):
    def test_stump_quest_outranks_incidental_ladybug_grind(self):
        d=Planner().choose(state(),0,settings())
        self.assertEqual((d.kind,d.target,d.reason),('gather','Stump Field','Solo On The Stump'))

    def test_excluded_required_field_is_reported_not_replaced_with_clover(self):
        cfg=settings();cfg['excluded_fields']=['Stump Field']
        d=Planner().choose(state(),0,cfg)
        self.assertEqual(d.kind,'wait');self.assertIn('Stump Field',d.reason)

    def test_completed_stump_allows_remaining_monster_quest(self):
        s=state();s['quests']=s['quests'][1:]
        self.assertEqual(Planner().choose(s,0,settings()).target,'Clover Field')

    def test_exact_threshold_works_with_general_auto_buy_disabled(self):
        s=state();s['honey']=20000000
        self.assertFalse(settings()['auto_buy'])
        self.assertEqual(Planner().choose(s,0,settings()).kind,'purchase_goal')

    def test_below_threshold_keeps_working_on_quest(self):
        self.assertEqual(Planner().choose(state(),0,settings()).target,'Stump Field')

    def test_owned_or_previously_purchased_rake_is_not_bought_again(self):
        s=state();s['honey']=40000000;s['equipment']=['Golden Rake']
        self.assertIsNone(pending_purchase_goal(s,settings()))
        s['equipment']=['Bubble Wand'];cfg=settings();cfg['completed_purchase_goals']=['Golden Rake']
        self.assertIsNone(pending_purchase_goal(s,cfg))

    def test_name_price_material_and_button_must_all_match(self):
        s=state();s['honey']=20000000
        shop={'name':'Golden Rake','cost':'20,000,000 Honey','ingredients_visible':False,'can_buy':True}
        self.assertTrue(goal_purchase_allowed(shop,s,GOAL))
        for change in ({'name':"Beekeeper's Mask"},{'cost':'20,000,001 Honey'},{'ingredients_visible':True},
                       {'can_buy':False},{'cost':'20,000,000 Tickets'}):
            with self.subTest(change=change):self.assertFalse(goal_purchase_allowed(dict(shop,**change),s,GOAL))

    def test_insufficient_bees_or_money_never_trigger_purchase(self):
        s=state();s['honey']=20000000;s['hive']['bees']=24
        self.assertIsNone(pending_purchase_goal(s,settings()))
        s['hive']['bees']=25;s['honey']=19999999
        self.assertIsNone(pending_purchase_goal(s,settings()))

class PurchaseRuntimeTests(unittest.TestCase):
    def runner(self,price='20,000,000 Honey'):
        r=Runner.__new__(Runner);r.settings=settings();r.settings['account']='test'
        r.planner=Planner();r.notify=lambda *args:None;r.wait=lambda *args:None
        r.teleport=lambda *args:None;r.close_shop=lambda:None
        initial=state();initial.update(account='test',honey=20000000,shop_entries={'Mountaintop':(0,177,0)},
                                     shops={'Mountaintop':[{'name':'Golden Rake'}]})
        shop={'name':'Golden Rake','cost':price,'ingredients_visible':False,'can_buy':True,'buy':'buy','next':'next'}
        current=dict(initial,shop=shop)
        r.bought=False;r.clicks=[]
        def click(button):r.clicks.append(button);r.bought=True
        r.click=click
        r.state=lambda:dict(current,equipment=['Golden Rake'],honey=0) if r.bought else current
        return r,initial

    def test_verified_equipment_is_required_before_receipt_marks_completion(self):
        r,s=self.runner()
        with tempfile.TemporaryDirectory() as folder,patch('bss_macro.DATA',Path(folder)):
            r.purchase_goal(s)
            receipt=json.loads((Path(folder)/'purchase_receipts.json').read_text(encoding='utf-8'))
        self.assertEqual(r.clicks,['buy'])
        self.assertTrue(receipt['test']['Golden Rake']['equipped'])
        self.assertEqual(r.settings['completed_purchase_goals'],['Golden Rake'])

    def test_price_mismatch_never_clicks_purchase(self):
        r,s=self.runner('20,000,000 Tickets')
        with self.assertRaises(ObservationError):r.purchase_goal(s)
        self.assertFalse(r.clicks)

if __name__=='__main__':unittest.main()
