import tempfile
import unittest
import json
from pathlib import Path
import threading
from urllib.request import urlopen
from urllib.error import HTTPError
from types import SimpleNamespace
from unittest.mock import Mock,patch
from bss_progression import Quest,Task,Decision
from bss_observability import Efficiency,QuestWatchdog,Diagnostics
from bss_mythic import report,estimate,QUESTS
from bss_sprinkler import Sprinkler


def state(value=0,pollen=0,honey=1000,done=False):
    return dict(account='A',position=(0,3,0),health=100,max_health=100,pollen=pollen,honey=honey,
                equipment=['Tool'],hive={'bees':35},quest_panel_ready=True,
                fields={'Spider Field':{'position':(0,0,0),'size':(100,1,100),'colors':{'White':1}}},
                quests=[Quest('Low Tier Treck',(Task('Collect Pollen',done,'pollen','Spider Field',value,10000),))])


class WatchdogTests(unittest.TestCase):
    def test_unrelated_honey_or_pollen_does_not_hide_frozen_quest_and_three_failures_reroute(self):
        w=QuestWatchdog();d=Decision('gather','Spider Field','Low Tier Treck')
        for attempt in range(3):
            result=d
            for n in range(40):
                result=w.choose(state(pollen=n*100,honey=n*1000),d,attempt*100+n,30)
                if result.kind=='refresh_quests':break
            self.assertEqual(result.kind,'refresh_quests')
            self.assertEqual(w.refreshed(state(),'Spider Field'),attempt==2)

    def test_conversion_and_offline_gap_do_not_count_as_active_stall(self):
        w=QuestWatchdog();d=Decision('gather','Spider Field')
        w.choose(state(),d,0,30);w.choose(state(),Decision('convert'),10,30)
        self.assertEqual(w.choose(state(),d,500,30),d)
        self.assertEqual(w.active,0)

    def test_real_counter_and_complete_reset_stall(self):
        w=QuestWatchdog();d=Decision('gather','Spider Field')
        for n in range(100):self.assertEqual(w.choose(state(value=n),d,n,30),d)
        self.assertEqual(w.choose(state(done=True),d,101,30),d)
        self.assertEqual(w.active,0)


class EfficiencyTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.e=Efficiency(self.tmp.name,'A')

    def test_net_rate_includes_spending_and_nonharvest_time_but_not_offline(self):
        d=Decision('gather','Spider Field');self.e.observe(state(),d,'Spider Field',0)
        for n in range(1,13):self.e.observe(state(value=n*10,pollen=n*10,honey=1000+n*100),d,'Spider Field',n*5)
        self.assertEqual(self.e.view['net_honey_per_hour'],72000)
        self.e.observe(state(honey=2000),Decision('convert'),None,65)
        self.assertEqual(self.e.view['spent_honey'],200)
        seconds=self.e.record['seconds'];self.e.observe(state(honey=100000),d,'Spider Field',5000)
        self.assertEqual(self.e.record['seconds'],seconds)

    def test_accounts_and_gear_profiles_are_isolated(self):
        self.e.observe(state(),Decision('gather','Spider Field'),'Spider Field',0)
        self.e.observe(state(value=20,pollen=20),Decision('gather','Spider Field'),'Spider Field',5)
        self.e.save();other=Efficiency(self.tmp.name,'B');self.assertFalse(other.record['rates'])
        s=state();s['equipment']=['new'];self.e.observe(s,Decision('wait'),None,6)
        self.assertFalse(self.e.record['rates'])

    def test_two_failed_boss_visits_defer_combat_but_keep_loot_and_active_fight(self):
        self.e.record['encounters']={'mondo':[{'at':100,'seconds':90,'outcome':'died'},{'at':200,'seconds':90,'outcome':'timeout'}]}
        cfg={'mondo_fight_enabled':True,'mondo_loot_enabled':True};new,view=self.e.boss_policy(cfg,220)
        self.assertFalse(new['mondo_fight_enabled']);self.assertTrue(new['mondo_loot_enabled']);self.assertTrue(cfg['mondo_fight_enabled'])
        self.assertEqual(view['mondo']['defer_until'],1100)
        self.assertTrue(self.e.boss_policy(cfg,1200)[0]['mondo_fight_enabled'])

    def test_confirmed_kill_is_separate_from_postfight_item_increase(self):
        self.e.stock({'mondo':{'confirmed':0}},{'items':{'Ticket':5},'observed_at':10})
        self.e.encounters(Decision('mondo_fight'),11)
        self.e.stock({'mondo':{'confirmed':1}},{'items':{'Ticket':5},'observed_at':10})
        self.e.encounters(Decision('gather'),20)
        self.e.stock({'mondo':{'confirmed':1}},{'items':{'Ticket':8},'observed_at':21})
        row=self.e.record['encounters']['mondo'][0]
        self.assertTrue(row['kill_confirmed']);self.assertEqual(row['observed_item_increases'],{'Ticket':3})

    def test_final_reward_requires_completed_quest_and_actual_black_bear_turnin(self):
        final=Quest('Myth In The Making',(Task('Complete!',True,'pollen'),))
        self.e.quest_visit('Brown Bear',[final],[],100);self.assertNotIn('mythic_completed',self.e.record)
        self.e.quest_visit('Black Bear',[final],[final],101);self.assertNotIn('mythic_completed',self.e.record)
        self.e.quest_visit('Black Bear',[final],[],102)
        self.assertEqual(self.e.dashboard(state(),Decision('wait'),{},0)['mythic']['phase'],'complete')


class MythicTests(unittest.TestCase):
    def test_remaining_count_includes_current_and_unknown_ant_never_guarantees_eta(self):
        r=report(state(),{'Spider Field':{'gain':30000,'seconds':30}},.5)
        self.assertEqual(len(QUESTS),20);self.assertEqual(r['quest_number'],63)
        self.assertEqual(r['remaining_including_current'],13);self.assertEqual(r['remaining_after_current'],12)
        self.assertIn('Ant Field',r['blockers']);self.assertFalse(r['complete_estimate'])

    def test_overlapping_general_and_field_goals_are_not_always_summed(self):
        r=estimate([('Spider Field',100,'pollen'),('',100,'pollen')],
                   {'Spider Field':{'gain':300,'seconds':30},'':{'gain':300,'seconds':30}},.5)
        self.assertEqual(r['low_seconds'],20);self.assertEqual(r['high_seconds'],40)

    def test_hidden_quest_list_is_unverified_and_manual_work_never_zero_time_complete(self):
        s=state();s['quest_panel_ready']=False;self.assertEqual(report(s,{},1)['phase'],'unverified')
        r=estimate([('Ant Field',100,'pollen')],{},1)
        self.assertFalse(r['complete_estimate']);self.assertEqual(r['manual'],['Ant Field'])


class SprinklerTests(unittest.TestCase):
    def runner(self,tooltip):
        r=SimpleNamespace(settings={},controls=SimpleNamespace(aim=Mock()),stop_walking=Mock(),wait=Mock(),check=Mock(),tap=Mock())
        r.reader=SimpleNamespace(sg=1,hotbar_slot=lambda _:dict(point=(100,100),viewport=(1000,800)),
                                 label=lambda *_:tooltip,child=lambda *_:1,visible=lambda _:True,sprinklers=Mock(return_value=[]),inventory_slot=lambda _:None)
        return r

    def test_missing_permanent_builder_never_uses_slot_one(self):
        r=self.runner('Gumdrops');r.open_quests=Mock();p=Sprinkler(r)
        with patch('bss_item_io.ItemIO') as io:
            p.ensure(state(),'Spider Field')
        r.tap.assert_not_called()
        self.assertEqual(p.report['phase'],'binding_required')

    def test_confirmed_placement_once_per_field_and_after_death_again(self):
        r=self.runner('Sprinkler Builder');r.reader.sprinklers.side_effect=[[],[],[dict(id=42,name='Silver Soakers',position=(0,0,0))]]
        p=Sprinkler(r);p.bound=True;p.ensure(state(),'Spider Field');p.ensure(state(),'Spider Field')
        r.tap.assert_called_once_with('1');self.assertEqual(p.report['phase'],'placed')
        p.reset();self.assertFalse(p.placed)

    def test_airborne_or_low_health_does_not_deploy(self):
        r=self.runner('Sprinkler Builder');p=Sprinkler(r);s=state();s['position']=(0,20,0);p.ensure(s,'Spider Field')
        s['position']=(0,3,0);s['health']=10;p.ensure(s,'Spider Field');r.tap.assert_not_called()

    def test_registering_same_item_toggles_off_then_binds_once_more(self):
        r=self.runner('Sprinkler Builder');r.open_quests=Mock();r.controls.drag=Mock()
        r.reader.inventory_slot=lambda _:dict(button=True)
        r.reader.hotbar_slot=Mock(side_effect=[dict(point=(100,100),viewport=(1000,800),occupied=True),
                                              dict(occupied=False),dict(occupied=True)])
        r.reader.item_prompt=lambda:None
        r.reader.sprinklers.side_effect=[[],[],[dict(id=42,name='Basic Sprinkler',position=(0,0,0))]]
        with patch('bss_item_io.ItemIO') as io:
            io.return_value.source.return_value=dict(point=(20,100),viewport=(1000,800))
            p=Sprinkler(r);p.ensure(state(),'Spider Field')
        self.assertEqual(r.controls.drag.call_count,2);r.tap.assert_called_once_with('1')
        self.assertEqual(p.report['phase'],'placed')

    def test_restart_preserves_binding_previously_proven_by_live_creation(self):
        r=self.runner('Sprinkler Builder');r.controls.drag=Mock()
        r.reader.hotbar_slot=lambda _:dict(point=(100,100),viewport=(1000,800),occupied=True)
        r.activity=SimpleNamespace(record={'sprinkler_binding':{'key':1}},save=Mock())
        r.reader.sprinklers.side_effect=[[],[],[dict(id=42,name='Silver Soakers',position=(0,0,0))]]
        p=Sprinkler(r);p.ensure(state(),'Spider Field')
        r.controls.drag.assert_not_called();r.tap.assert_called_once_with('1')
        self.assertEqual(p.report['phase'],'placed')


class DiagnosticsTests(unittest.TestCase):
    def test_capture_failure_still_saves_trace_and_rate_limits_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Diagnostics(tmp,'A',123)
            with patch('subprocess.run',side_effect=TimeoutError):
                item=d.capture('stalled',[{'pollen':1}],100)
                self.assertIsNone(d.capture('again',[],110))
            saved=json.loads((Path(tmp)/'diagnostics'/item['file']).read_text(encoding='utf8'))
            self.assertEqual(saved['trace'],[{'pollen':1}]);self.assertIn('screenshot_error',saved)


class DiagnosticHTTPTests(unittest.TestCase):
    def test_control_only_latest_account_record_and_no_traversal(self):
        import bss_phone
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);data=root/'artifacts/bss';(data/'diagnostics').mkdir(parents=True)
            status={'account':'A','last_diagnostic':{'file':'100_A.json'}}
            (data/'status.json').write_text(json.dumps(status),encoding='utf8')
            (data/'diagnostics/100_A.json').write_text(json.dumps({'account':'A','reason':'test'}),encoding='utf8')
            with patch.object(bss_phone,'ROOT',root),patch.object(bss_phone,'selection',return_value={'account':'A'}):
                server=bss_phone.make_server();thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                origin=f'http://127.0.0.1:{server.server_port}'
                try:
                    with urlopen(origin+server.control_path+'/diagnostic.json') as response:
                        self.assertEqual(json.load(response)['reason'],'test')
                    with self.assertRaises(HTTPError) as denied:urlopen(origin+server.access_path+'/diagnostic.json')
                    self.assertEqual(denied.exception.code,404);denied.exception.close()
                    status['last_diagnostic']['file']='../efficiency.json'
                    (data/'status.json').write_text(json.dumps(status),encoding='utf8')
                    with self.assertRaises(HTTPError) as denied:urlopen(origin+server.control_path+'/diagnostic.json')
                    self.assertEqual(denied.exception.code,404);denied.exception.close()
                finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':unittest.main()
