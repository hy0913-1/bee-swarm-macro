"""Quest-tab destruction/rebuild never publishes a partial quest list."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from bss_reader import Reader,TransientObservation
from bss_macro import Runner
from bss_progression import Planner
from test_bss_progression import state,settings


class QuestTreeTests(unittest.TestCase):
    def setUp(self):
        self.r=Reader.__new__(Reader);r=self.r;r.sg='gui';r.world={'fields':{'Dandelion Field':{}}}
        self.frame='frame';self.visible=True;self.missing=False
        self.kids={'frame':['box'],'box':['one','two']}
        self.names={'box':'QuestBox','one':'TaskBar','two':'TaskBar'}
        self.labels={'title':'Brown Bear: Test','d1':'Collect 100 Pollen from the Dandelion Field. Complete!',
                     'd2':'Collect 100 Red Pollen. 10/100'}
        def path(obj,*parts,**kwargs):return self.frame if obj=='gui' else 'title'
        def child(obj,name,optional=False):return None if self.missing and obj=='two' else {'one':'d1','two':'d2'}[obj]
        r.path=Mock(side_effect=path);r.child=Mock(side_effect=child);r.text=Mock(side_effect=lambda obj:self.labels[obj])
        r.visible=Mock(side_effect=lambda _:self.visible)
        r.tree=SimpleNamespace(children=Mock(side_effect=lambda obj:list(self.kids[obj])),name=lambda obj:self.names[obj])

    def test_closed_or_hidden_panel_does_not_read_stale_quest_children(self):
        for frame,visible in ((None,True),('frame',False)):
            self.frame,self.visible=frame,visible
            view=self.r.quest_listing()
            self.assertFalse(view['ready']);self.assertFalse(view['open']);self.assertFalse(view['quests'])
        self.r.tree.children.assert_not_called();self.r.text.assert_not_called()

    def test_missing_description_returns_rebuilding_instead_of_fatal_or_partial_quests(self):
        self.missing=True;view=self.r.quest_listing()
        self.assertTrue(view['open']);self.assertFalse(view['ready']);self.assertEqual(view['quests'],())
        decision=Planner().choose(state(quest_panel_ready=view['ready'],quests=view['quests']),0,settings())
        self.assertEqual(decision.kind,'open_quests')

    def test_rebuilt_description_restores_entire_quest_on_the_next_read(self):
        self.missing=True;self.assertFalse(self.r.quest_listing()['ready'])
        self.missing=False;view=self.r.quest_listing()
        self.assertTrue(view['ready']);self.assertEqual(len(view['quests'][0].tasks),2)
        self.assertFalse(view['quests'][0].done)
        self.assertEqual(view['quests'][0].tasks[1].target,'Red')

    def test_empty_title_or_no_tasks_is_not_treated_as_an_empty_valid_quest(self):
        self.labels['title']='';self.assertFalse(self.r.quest_listing()['ready'])
        self.labels['title']='q';self.kids['box']=[];self.assertFalse(self.r.quest_listing()['ready'])

    def test_frame_replacement_mid_read_discards_the_entire_snapshot(self):
        original=self.r.path.side_effect;calls=0
        def path(obj,*parts,**kwargs):
            nonlocal calls
            if obj=='gui':
                calls+=1
                return 'frame' if calls==1 else 'replacement'
            return original(obj,*parts,**kwargs)
        self.r.path.side_effect=path
        view=self.r.quest_listing();self.assertFalse(view['ready']);self.assertFalse(view['quests'])

    def test_task_removal_mid_read_discards_the_entire_snapshot(self):
        original=self.r.tree.children.side_effect;calls=0
        def children(obj):
            nonlocal calls
            if obj=='box':
                calls+=1
                return ['one','two'] if calls==1 else ['one']
            return original(obj)
        self.r.tree.children.side_effect=children
        self.assertFalse(self.r.quest_listing()['ready'])

    def test_empty_list_requires_a_stable_open_frame_and_resets_after_closing(self):
        self.kids['frame']=[]
        with patch('bss_reader.time.monotonic',side_effect=[0,.25,.5,1]):
            self.assertFalse(self.r.quest_listing()['ready'])
            self.assertFalse(self.r.quest_listing()['ready'])
            self.assertTrue(self.r.quest_listing()['ready'])
            self.visible=False;self.r.quest_listing()
            self.visible=True;self.assertFalse(self.r.quest_listing()['ready'])

    def test_twenty_inventory_tab_cycles_do_not_create_a_partial_or_completed_quest(self):
        for _ in range(20):
            self.visible=False;self.assertFalse(self.r.quest_listing()['ready'])
            self.visible=True;self.missing=True;self.assertFalse(self.r.quest_listing()['ready'])
            self.missing=False;view=self.r.quest_listing()
            self.assertTrue(view['ready']);self.assertFalse(view['quests'][0].done)


class QuestOpenTests(unittest.TestCase):
    def setUp(self):
        self.r=Runner.__new__(Runner);r=self.r
        r.reader=SimpleNamespace(button=Mock(return_value='quest-tab'));r.click=Mock();r.wait=Mock()

    def test_ready_panel_is_not_toggled_closed(self):
        self.r.state=Mock(return_value={'quest_panel_open':True,'quest_panel_ready':True})
        self.r.open_quests();self.r.click.assert_not_called()

    def test_open_panel_rebuilding_gets_time_without_any_click(self):
        self.r.state=Mock(side_effect=[{'quest_panel_open':True,'quest_panel_ready':False},
                                       {'quest_panel_open':True,'quest_panel_ready':True}])
        self.r.open_quests();self.r.click.assert_not_called();self.r.wait.assert_called()

    def test_closed_panel_is_opened_once_then_verified(self):
        self.r.state=Mock(side_effect=[{'quest_panel_open':False,'quest_panel_ready':False},
                                       {'quest_panel_open':True,'quest_panel_ready':True}])
        self.r.open_quests();self.r.click.assert_called_once_with('quest-tab')

    def test_persistently_partial_open_panel_is_reopened_once(self):
        clicks=[]
        self.r.click=lambda _:clicks.append('tab')
        self.r.state=lambda:{'quest_panel_open':len(clicks)!=1,'quest_panel_ready':len(clicks)==2}
        self.r.open_quests();self.assertEqual(clicks,['tab','tab'])

    def test_failed_close_never_clicks_open_again_without_verification(self):
        self.r.state=Mock(return_value={'quest_panel_open':True,'quest_panel_ready':False})
        with self.assertRaises(TransientObservation):self.r.open_quests()
        self.r.click.assert_called_once()

    def test_never_loading_panel_stops_after_bounded_rereads(self):
        self.r.state=Mock(return_value={'quest_panel_open':False,'quest_panel_ready':False})
        with self.assertRaises(TransientObservation):self.r.open_quests()
        self.r.click.assert_called_once();self.assertLessEqual(self.r.state.call_count,10)


if __name__=='__main__':unittest.main()
