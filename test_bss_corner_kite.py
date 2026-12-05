import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from bss_corner_kite import CornerKite
from bss_gathering import contains
from bss_macro import Runner,Stopped
from bss_survival import clearance,FieldRetreat,guarded_collection_route
from bss_progression import Quest,Task
from bss_quest_refresh import QuestDisplayRefresh


FIELD={'position':(0,10,0),'size':(100,2,100)}


def mob(x=0,z=0,**changes):
    return dict(id=1,name='Ladybug (Lvl 2)',health=20,position=(x,12,z),radius=2,velocity=(0,0,0),**changes)


class CornerChoiceTests(unittest.TestCase):
    def test_safe_flower_walk_does_not_cross_mondo_or_leave_field(self):
        boss=dict(mob(),radius=6.3)
        route=guarded_collection_route(FIELD,[boss],36,lambda a,b:True)
        self.assertTrue(route((-40,12,-40),(-35,12,-40)))
        self.assertFalse(route((-40,12,-40),(40,12,40)))
        self.assertFalse(route((-40,12,-40),(-49,12,-40)))

    def test_safe_flower_walk_still_respects_walls(self):
        route=guarded_collection_route(FIELD,[mob()],36,lambda a,b:False)
        self.assertFalse(route((-40,12,-40),(-35,12,-40)))
    def test_large_mondo_safe_entry_and_escape_keep_wide_predicted_clearance(self):
        kite=CornerKite(FIELD,margin=10,trigger=36)
        boss=dict(mob(),name='Mondo Chick',radius=6.3,velocity=(13,0,13))
        point=kite.destination((200,3,200),[boss],0)
        self.assertIsNotNone(point);self.assertGreaterEqual(clearance(point,boss,.5),36)
        approach=dict(boss,position=(point[0]-5,12,point[2]-5))
        escape=kite.destination(point,[approach],2)
        self.assertIsNotNone(escape);self.assertGreaterEqual(clearance(escape,approach,.5),36)
    def test_initial_corner_is_inside_field_and_away_from_enemy(self):
        kite=CornerKite(FIELD)
        point=kite.destination((-35,12,-35),[mob(-35,-35)],0)
        self.assertEqual(point,(40,12,40))
        self.assertTrue(contains(FIELD,point,margin=9))

    def test_does_not_switch_while_enemy_is_far_but_switches_when_it_approaches(self):
        kite=CornerKite(FIELD);point=kite.destination((-35,12,-35),[mob(-35,-35)],0)
        self.assertIsNone(kite.destination(point,[mob(-35,-35)],2))
        opposite=kite.destination(point,[mob(32,32)],3)
        self.assertEqual(opposite,(-40,12,-40))

    def test_minimum_interval_prevents_fast_back_and_forth(self):
        kite=CornerKite(FIELD);point=kite.destination((0,12,0),[mob()],0)
        self.assertIsNone(kite.destination(point,[mob(point[0],point[2])],.5))
        self.assertEqual(kite.switches,1)

    def test_rejects_all_unsafe_destinations(self):
        kite=CornerKite(FIELD)
        enemies=[dict(mob(p[0],p[2]),id=i) for i,p in enumerate(kite.corners)]
        self.assertIsNone(kite.destination((0,12,0),enemies,0))

    def test_rotated_field_corners_still_stay_inside(self):
        field=dict(FIELD,rotation=(0,0,1,0,1,0,-1,0,0))
        self.assertTrue(all(contains(field,p,margin=9) for p in CornerKite(field).corners))

    def test_no_enemy_means_no_teleport(self):
        self.assertIsNone(CornerKite(FIELD).destination((0,12,0),[],0))

    def test_contact_is_still_dangerous_even_if_enemy_velocity_points_away(self):
        m=mob(1,0);m['velocity']=(50,0,0)
        self.assertTrue(CornerKite(FIELD).threatened((0,12,0),[m]))


class CornerInputTests(unittest.TestCase):
    def runner(self):
        r=Runner.__new__(Runner);r.settings={};r.check=Mock();r.stop_walking=Mock()
        r.notify=Mock();r.publish=Mock();r.last_click=0
        r.quest_refresh=QuestDisplayRefresh()
        from bss_progression import Planner
        r.planner=Planner()
        r.controls=SimpleNamespace(click=Mock())
        r.reader=SimpleNamespace(sg=0,child=lambda *a:0,visible=lambda *a:False)
        r.walker=SimpleNamespace(bind=Mock())
        r.snapshot=dict(health=100,max_health=100,position=(0,12,0),fields={'Clover':FIELD},monsters=[mob()],
                        quests=(),dialogue=None,shop=None,pollen=0,capacity=1000,hive={'position':(100,3,0)},
                        camera={'viewport':(1920,1080)})
        r.state=lambda:r.snapshot
        r.teleport=Mock(side_effect=lambda p:r.snapshot.update(position=p))
        r.wait=Mock(side_effect=Stopped('F6'))
        return r

    def test_one_safe_switch_and_tool_input_then_stop_is_immediate(self):
        r=self.runner()
        with self.assertRaises(Stopped):r.corner_kite(r.snapshot,'Clover')
        self.assertEqual(r.teleport.call_count,1)
        self.assertTrue(contains(FIELD,r.teleport.call_args.args[0],margin=9))
        r.controls.click.assert_called_once()

    def test_low_health_preempts_switch_and_returns_hive(self):
        r=self.runner();r.snapshot['health']=20
        r.corner_kite(r.snapshot,'Clover')
        r.teleport.assert_called_once_with((100,3,0));self.assertTrue(r.planner.recovering)
        r.controls.click.assert_not_called()

    def test_mondo_damage_preempts_any_more_collection(self):
        r=self.runner();r.snapshot['health']=60
        with self.assertRaises(FieldRetreat):r.corner_kite(r.snapshot,'Clover',mondo_gather=True)
        r.controls.click.assert_not_called();r.teleport.assert_not_called()

    def test_quest_completion_interrupts_corner_loop_before_next_tool_click(self):
        r=self.runner();q=Quest('q',(Task('field',False,'pollen','Clover',0,100),))
        r.snapshot['quests']=(q,)
        complete=dict(r.snapshot,quests=(Quest('q',(Task('done',True,'pollen','Clover'),)),))
        r.state=lambda:complete
        r.corner_kite(r.snapshot,'Clover')
        r.controls.click.assert_not_called();r.walker.bind.assert_called_once_with('Clover')


if __name__=='__main__':unittest.main()
