import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

from bss_activity import Activity
from bss_gear_catalog import CATALOG,catalog_view,quote_key
from bss_manual_gear import ManualGear,queue,read_request,save_request
from bss_macro import Stopped
from bss_progression import Decision
from bss_reader import TransientObservation
from bss_remote import RemoteControl,RemoteUnavailable


ITEM='Honeycomb Belt'


def ready_state(now=None):
    now=time.time() if now is None else now;g=CATALOG[ITEM]
    return dict(account='A',game_pid=1,observed_at=now,equipment=[],honey=1_000_000_000,hive={'bees':28},
                shop_entries={g['shop']:(0,3,0)},shops={g['shop']:[{'name':ITEM}]},
                inventory={'observed_at':now,'items':dict(g['materials'])},shop=None,dialogue=None,blender=None)


class CatalogAndQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.data=Path(self.temp.name);self.cfg={'account':'A','private_server_job_id':'job'}

    def test_missing_quantity_stays_unknown_and_cannot_authorize_spend(self):
        s=ready_state();s['inventory']['items'].pop('Glue')
        view=next(x for x in catalog_view(s,s['inventory']) if x['item']==ITEM)
        self.assertFalse(view['ready']);self.assertIsNone(next(x for x in view['requirements'] if x['item']=='Glue')['have'])
        with self.assertRaises(ValueError):queue(self.data,self.cfg,s,ITEM,quote_key(ITEM))

    def test_stale_inventory_or_honey_disables_purchase(self):
        for key in ('observed_at','inventory'):
            s=ready_state()
            if key=='inventory':s[key]['observed_at']-=301
            else:s[key]-=11
            with self.assertRaises(ValueError):queue(self.data,self.cfg,s,ITEM,quote_key(ITEM))

    def test_cost_reserve_and_owned_equipment_are_enforced(self):
        s=ready_state();s['honey']=CATALOG[ITEM]['price']
        with self.assertRaises(ValueError):queue(self.data,self.cfg,s,ITEM,quote_key(ITEM))
        s=ready_state();s['equipment']=[ITEM]
        self.assertNotIn(ITEM,[x['item'] for x in catalog_view(s,s['inventory'])])
        with self.assertRaises(ValueError):queue(self.data,self.cfg,s,ITEM,quote_key(ITEM))

    def test_same_queued_request_is_idempotent_and_uncertain_blocks_new_payment(self):
        req=queue(self.data,self.cfg,ready_state(),ITEM,quote_key(ITEM))
        again=queue(self.data,self.cfg,ready_state(),ITEM,quote_key(ITEM));self.assertEqual(req['id'],again['id'])
        req['phase']='uncertain';save_request(self.data,req)
        with self.assertRaises(ValueError):queue(self.data,self.cfg,ready_state(),ITEM,quote_key(ITEM))

    def test_unknown_item_or_changed_quote_cannot_create_request(self):
        for item,quote in [('exec','x'),(ITEM,'old-quote')]:
            with self.assertRaises(ValueError):queue(self.data,self.cfg,ready_state(),item,quote)
        self.assertFalse(read_request(self.data))

    def test_legacy_boot_alias_is_hidden_and_completed_items_stay_hidden(self):
        s=ready_state();s['equipment']=["Left Beekeeper's Boot","Right Beekeeper's Boot"]
        items=[x['item'] for x in catalog_view(s,s['inventory'],[ITEM])]
        self.assertNotIn("Beekeeper's Boots",items);self.assertNotIn(ITEM,items)


class ManualExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.data=Path(self.temp.name)
        self.cfg={'account':'A','private_server_job_id':'job','honey_reserve':100000}
        self.req=queue(self.data,self.cfg,ready_state(),ITEM,quote_key(ITEM))
        self.s=ready_state();g=CATALOG[ITEM]
        shop={'name':ITEM,'cost':'75,000,000 Honey','can_buy':True,'buy':{'path':['buy']},'next':{}}
        self.shop_state=dict(self.s,shop=shop,activation='Open Shop')
        self.r=SimpleNamespace(settings=self.cfg,check=Mock(),capture_inventory=Mock(return_value=dict(g['materials'])),
            reader=SimpleNamespace(world={},shop_ingredient_counts=Mock(return_value=list(g['materials'].values()))),
            state=Mock(side_effect=[self.s,self.shop_state,self.shop_state,dict(self.s,equipment=[ITEM])]),
            stop_walking=Mock(),teleport=Mock(),wait=Mock(),tap=Mock(),click=Mock(),
            controls=SimpleNamespace(release=Mock()),close_shop=Mock(),notify=Mock(),walker=SimpleNamespace(reset=Mock()),
            gear_goals=SimpleNamespace(record={},save=Mock()),activity=Activity(self.data,'A','job'))
        self.m=ManualGear(self.r,self.data)

    def test_one_payment_then_verified_completion_and_no_replay(self):
        self.m.execute();self.assertEqual(read_request(self.data)['phase'],'done')
        self.assertEqual(self.r.click.call_count,1);self.assertNotIn('purchase',self.r.gear_goals.record)
        self.m.execute();self.assertEqual(self.r.click.call_count,1)
        self.assertEqual(self.r.gear_goals.record['manual_spent'],CATALOG[ITEM]['price'])

    def test_changed_shop_price_never_clicks(self):
        self.shop_state['shop']['cost']='76,000,000 Honey';self.m.execute()
        self.r.click.assert_not_called();self.assertEqual(read_request(self.data)['phase'],'failed')

    def test_changed_recipe_never_clicks(self):
        self.r.reader.shop_ingredient_counts.return_value=[999]
        self.m.execute();self.r.click.assert_not_called()

    def test_uncertain_commit_keeps_both_ledgers_and_does_not_replay(self):
        self.r.click.side_effect=TransientObservation('click result unknown')
        self.m.execute();self.assertEqual(read_request(self.data)['phase'],'uncertain')
        self.assertIn('purchase',self.r.gear_goals.record)
        self.m.execute();self.assertEqual(self.r.click.call_count,1)

    def test_manual_stop_after_commit_is_propagated_and_keeps_uncertain_intent(self):
        self.r.click.side_effect=Stopped('stop')
        with self.assertRaises(Stopped):self.m.execute()
        self.assertEqual(read_request(self.data)['phase'],'uncertain')

    def test_later_equipped_observation_reconciles_without_another_click(self):
        self.req['phase']='uncertain';save_request(self.data,self.req)
        self.r.gear_goals.record['purchase']={'request_id':self.req['id'],'item':ITEM}
        self.m.choose(Decision('gather'),dict(self.s,equipment=[ITEM]))
        self.assertEqual(read_request(self.data)['phase'],'done');self.r.click.assert_not_called()
        self.m.confirm(read_request(self.data));self.assertEqual(self.r.gear_goals.record['manual_spent'],CATALOG[ITEM]['price'])

    def test_pending_waits_for_bosses_healing_and_conversion(self):
        for kind in ('commando','mondo_fight','recover','convert','dialogue','npc'):
            base=Decision(kind);self.assertEqual(self.m.choose(base,self.s),base)
        self.assertEqual(self.m.choose(Decision('gather'),self.s).kind,'manual_equipment')

    def test_expired_requests_and_restart_after_validation_are_cancelled(self):
        self.req['at']=time.time()-301;save_request(self.data,self.req)
        self.m.choose(Decision('gather'),self.s);self.assertEqual(read_request(self.data)['phase'],'expired')
        self.req.update(phase='validating',at=time.time());save_request(self.data,self.req)
        self.m.choose(Decision('gather'),self.s);self.assertEqual(read_request(self.data)['phase'],'cancelled')


class RemoteGearTests(unittest.TestCase):
    def test_account_session_guard_precedes_any_request_and_stop_cancels_queued(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);data=root/'artifacts/bss';data.mkdir(parents=True)
            (root/'bss_config.json').write_text(json.dumps({'account':'A','private_server_job_id':'job'}))
            sel=Mock(return_value={'account':'A','pid':1});session=Mock(return_value={'account':'B','pid':1,'job_id':'job'})
            c=RemoteControl(sel,root,running=lambda:True,session=session)
            with self.assertRaises(RemoteUnavailable):c.equipment(ITEM,quote_key(ITEM))
            self.assertFalse(read_request(data))
            save_request(data,{'account':'A','item':ITEM,'phase':'queued'})
            c.action('stop');self.assertEqual(read_request(data)['phase'],'cancelled')


if __name__=='__main__':unittest.main()
