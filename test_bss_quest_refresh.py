"""Stale UI counters, completion refresh and truthful rate windows."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from bss_quest_refresh import QuestDisplayRefresh
from bss_color_fields import ColorRouter
from bss_progression import Quest,Task,Decision
from bss_macro import Runner


def state(current=1000,pollen=0,done=False):
    return {'quests':(Quest('Brown Bear: Bamboo',(Task('field',done,'pollen','Bamboo Field',current,10000),)),),
            'fields':{'Bamboo Field':{'position':(0,0,0),'size':(100,1,100),'colors':{'Blue':.75}}},
            'position':(0,3,0),'health':100,'max_health':100,'quest_panel_ready':True,'pollen':pollen,
            'equipment':[],'build':'v','observed_at':0}


class QuestRefreshTests(unittest.TestCase):
    def ready(self):
        m=QuestDisplayRefresh();s=state();m.observe(s,'Bamboo Field',0);m.refreshed(s,0)
        return m

    def harvest(self,m,until=20):
        for t in range(1,until+1):m.observe(state(pollen=t*500),'Bamboo Field',t)

    def test_frozen_counter_with_real_harvest_requests_refresh(self):
        m=self.ready();self.harvest(m)
        self.assertTrue(m.due(state(pollen=10000),Decision('gather','Bamboo Field'),20))

    def test_honey_or_time_alone_never_fakes_harvesting(self):
        m=self.ready()
        for t in range(1,21):m.observe(state(),'Bamboo Field',t)
        self.assertFalse(m.due(state(),Decision('gather','Bamboo Field'),20))

    def test_naturally_updated_counter_clears_staleness(self):
        m=self.ready();self.harvest(m)
        s=state(current=5000,pollen=11000);m.observe(s,'Bamboo Field',21)
        self.assertFalse(m.due(s,Decision('gather','Bamboo Field'),21))

    def test_completion_and_new_field_require_fresh_baseline(self):
        m=QuestDisplayRefresh();s=state();m.observe(s,'Bamboo Field',0)
        self.assertTrue(m.due(s,Decision('gather','Bamboo Field'),0))
        self.assertFalse(m.refreshed(state(current=0,done=True),1))
        self.assertFalse(m.values)

    def test_low_health_dialogue_and_payments_are_not_interrupted(self):
        m=self.ready();self.harvest(m)
        for kind in ('recover','npc','gear_purchase','gear_blender','dialogue','mondo_fight'):
            self.assertFalse(m.due(state(pollen=10000),Decision(kind),20))
        s=state(pollen=10000);s['health']=20
        self.assertFalse(m.due(s,Decision('gather','Bamboo Field'),20))

    def test_near_completion_is_checked_before_twenty_seconds(self):
        m=QuestDisplayRefresh();s=state(current=9000);m.observe(s,'Bamboo Field',0);m.refreshed(s,0)
        for t in range(1,4):m.observe(state(current=9000,pollen=t*500),'Bamboo Field',t)
        self.assertTrue(m.due(state(current=9000,pollen=1500),Decision('gather','Bamboo Field'),3))

    def test_refresh_reveals_progress_instead_of_marking_it_failed(self):
        m=self.ready();self.harvest(m)
        self.assertFalse(m.refreshed(state(current=8000,pollen=10000),21))
        self.assertTrue(m.report['counter_changed']);self.assertEqual(m.unchanged,0)
        self.assertFalse(m.due(state(current=8000,pollen=10000),Decision('gather','Bamboo Field'),22))

    def test_two_fresh_reads_without_credit_after_harvesting_request_field_recheck(self):
        m=self.ready();self.harvest(m)
        self.assertFalse(m.refreshed(state(pollen=10000),21))
        for t in range(22,43):m.observe(state(pollen=(t-21)*500),'Bamboo Field',t)
        self.assertTrue(m.refreshed(state(pollen=10500),43))

    def test_refreshed_counter_jump_uses_full_observation_window_for_rate(self):
        r=ColorRouter()
        for t in range(21):r.observe(state(pollen=t*100),'Bamboo Field',t)
        r.observe(state(current=3000,pollen=2000),'Bamboo Field',21)
        self.assertAlmostEqual(r.rate('Bamboo Field','Bamboo Field',21),2000/21)


class QuestRefreshInputTests(unittest.TestCase):
    def test_refresh_only_toggles_verified_tab_and_never_moves_avatar(self):
        r=Runner.__new__(Runner);r.stop_walking=Mock();r.click=Mock();r.wait=Mock();r.open_quests=Mock();r.notify=Mock()
        r.reader=SimpleNamespace(button=Mock(return_value='quests-tab'));r.teleport=Mock()
        before=state();before['quest_panel_open']=True
        closed=dict(before,quest_panel_open=False,quest_panel_ready=False)
        after=state(current=8000);after['quest_panel_open']=True
        r.state=Mock(side_effect=[before,closed,after])
        a,b=r.refresh_quests()
        self.assertEqual((a['quests'][0].tasks[0].current,b['quests'][0].tasks[0].current),(1000,8000))
        r.click.assert_called_once_with('quests-tab');r.open_quests.assert_called_once();r.teleport.assert_not_called()


if __name__=='__main__':unittest.main()
