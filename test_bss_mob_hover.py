import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from bss_mob_hover import MobHover,field_monsters
from bss_macro import Runner,Stopped
from bss_repeat import RepeatQuests
from bss_reader import Reader
from bss_progression import Planner,Quest,Task
from test_bss_color_routing import setup


FIELD={'position':(0,10,0),'size':(100,1,100)}


class HoverPolicyTests(unittest.TestCase):
    def test_observed_deaths_allow_landing_even_if_billboard_timer_is_stale(self):
        h=MobHover(FIELD,(0,13,0),0)
        h.observe([{'id':1,'health':20},{'id':2,'health':20}],0)
        h.observe([{'id':2,'health':10}],1,dead_ids=[1])
        self.assertEqual(h.observe([],2,[{'remaining':1}],dead_ids=[2]),'holding')
        self.assertEqual(h.observe([],3.5,[{'remaining':1}]),'land')
    def test_ground_activation_is_short_bounded_and_stops_after_enemy_is_seen(self):
        h=MobHover(FIELD,(0,13,0),0)
        ready=[{'remaining':1}]
        self.assertEqual(h.pose([],ready,0),h.target)
        self.assertEqual(h.pose([],ready,2),h.landing)
        self.assertEqual(h.pose([],ready,3),h.target)
        self.assertEqual(h.pose([],ready,7),h.landing)
        self.assertEqual(h.pose([],ready,13),h.target)
        self.assertEqual(h.activation_attempts,2)
        h=MobHover(FIELD,(0,13,0),0)
        h.observe([{'id':1,'name':'Ladybug (Lvl 2)','health':10}],1)
        self.assertEqual(h.pose([],ready,2),h.target)
    def test_hold_during_live_mobs_then_land_only_after_confirmed_empty_period(self):
        h=MobHover(FIELD,(10,13,8),0,height=12)
        self.assertEqual(h.target,(10,24.5,8))
        mobs=[{'id':1,'health':100}]
        self.assertEqual(h.observe(mobs,0),'holding')
        self.assertEqual(h.observe([],1),'holding')
        self.assertEqual(h.observe(mobs,2),'holding')
        self.assertEqual(h.observe([],3,[{'remaining':300}]),'holding')
        self.assertEqual(h.observe([],4.5,[{'remaining':298}]),'land')

    def test_missing_monster_with_ready_spawn_does_not_trigger_false_landing(self):
        h=MobHover(FIELD,(0,13,0),0)
        h.observe([{'id':1,'health':100}],0)
        self.assertEqual(h.observe([],3,[{'remaining':1}]),'holding')
        self.assertEqual(h.observe([],5),'holding')
        self.assertEqual(h.observe([],60,[{'remaining':1}]),'no_damage')

    def test_other_monster_type_requires_its_own_cooldown_evidence(self):
        h=MobHover(FIELD,(0,13,0),0)
        h.observe([{'id':1,'name':'Werewolf (Lvl 7)','health':100}],0)
        self.assertEqual(h.observe([],2,[{'monster_type':'Mantis','remaining':300}]),'holding')
        self.assertEqual(h.observe([],4,[{'monster_type':'Mantis','remaining':298}]),'holding')

    def test_no_damage_and_total_time_limits_are_bounded(self):
        h=MobHover(FIELD,(0,13,0),0);mobs=[{'id':1,'health':100}]
        h.observe(mobs,0)
        self.assertEqual(h.observe(mobs,60),'no_damage')
        self.assertEqual(h.observe([{'id':1,'health':50}],61),'holding')
        self.assertEqual(h.observe([{'id':1,'health':1}],180),'timeout')

    def test_only_live_mobs_near_selected_field_trigger_hover(self):
        s={'fields':{'Pine':FIELD},'monsters':[
            {'id':1,'position':(1,13,1),'health':100},
            {'id':2,'position':(1,13,1),'health':0},
            {'id':3,'position':(500,13,0),'health':100},
            {'id':4,'position':(1,100,1),'health':100}]}
        self.assertEqual([m['id'] for m in field_monsters(s,'Pine')],[1])

    def test_blue_preference_does_not_silently_fall_back_to_other_fields(self):
        s,cfg=setup();cfg['preferred_color_fields']={'Blue':'Pine Tree Forest'}
        self.assertEqual(Planner().choose(s,0,cfg).target,'Pine Tree Forest')
        p=Planner();p.blocked['Pine Tree Forest']=100
        self.assertEqual(p.choose(s,0,cfg).kind,'wait')

    def test_user_pinned_blue_field_has_priority_until_blue_goal_is_done(self):
        s,cfg=setup();cfg['preferred_color_fields']={'Blue':'Pine Tree Forest'}
        s['quests']+=(Quest('Another Field',(Task('Collect field pollen',False,'pollen','Bamboo Field'),)),)
        self.assertEqual(Planner().choose(s,0,cfg).target,'Pine Tree Forest')


class SpawnTimerReaderTests(unittest.TestCase):
    def test_clover_attachment_layout_is_read_like_pine_timer_attachment(self):
        for attachment in ('Attachment','TimerAttachment'):
            r=Reader.__new__(Reader);r.ws=1
            children={1:[2],2:[3],3:[4,8],4:[5],5:[6],6:[],8:[]}
            names={1:'Workspace',2:'MonsterSpawners',3:'Ladybug Bush',4:attachment,5:'TimerGui',6:'TimerLabel',8:'MonsterType'}
            kinds={1:'Workspace',2:'Folder',3:'Part',4:'Attachment',5:'BillboardGui',6:'TextLabel',8:'StringValue'}
            r.tree=SimpleNamespace(children=lambda o:children[o],name=lambda o:names[o],class_name=lambda o:kinds[o])
            r.part=lambda o:{'position':(0,13,0),'size':(5,5,5)}
            r.text=lambda o:'Ladybug: 4:59';r.value=lambda o:'Ladybug'
            rows=r.field_spawn_timers(FIELD)
            self.assertEqual(rows,[{'name':'Ladybug Bush','monster_type':'Ladybug','label':'Ladybug: 4:59','remaining':299}])


class HoverInputTests(unittest.TestCase):
    def setUp(self):
        telemetry=patch('bss_macro.write_text')
        telemetry.start();self.addCleanup(telemetry.stop)

    def runner(self):
        r=Runner.__new__(Runner);r.settings={'physics_move':True,'mob_hover_height':12};r.controls=SimpleNamespace(movement=Mock(),click=Mock())
        r.last_click=0
        r.planner=Planner()
        r.stop_walking=Mock();r.ensure_writer=Mock();r.check=Mock();r.wait=Mock(side_effect=Stopped('F6'))
        r.notify=Mock();r.publish=Mock();r.teleport=Mock();r.walker=SimpleNamespace(bind=Mock())
        s={'health':100,'max_health':100,'position':(0,13,0),'fields':{'Pine':FIELD},'dialogue':None,'shop':None,
           'camera':{'viewport':(1920,1080)},
           'monsters':[{'id':1,'name':'Mantis','health':100,'position':(0,13,0)}]}
        r.state=Mock(return_value=s);r.write_tree=SimpleNamespace(resolve=Mock(return_value=(123,(0,13,0))))
        r.writer=SimpleNamespace(write_physics_hold=Mock(),write_hold=Mock())
        r.reader=SimpleNamespace(field_spawn_timers=Mock(return_value=[{'remaining':1}]),
                                 sg=0,child=lambda *a:0,visible=lambda *a:False)
        return r,s

    def test_stop_interrupts_hold_without_landing_teleport_or_enemy_writes(self):
        r,s=self.runner()
        with self.assertRaises(Stopped):r.hover_field_monsters(s,'Pine')
        r.writer.write_physics_hold.assert_called_once_with(123,(0,24.5,0))
        r.writer.write_hold.assert_not_called();r.teleport.assert_not_called()

    def test_ready_spawner_without_visible_enemy_does_not_preempt_ground_collection(self):
        from test_bss_gathering import GatherIntegrationTests
        r=GatherIntegrationTests().runner(position=(100,13,100))
        r.settings['mob_hover_fields']=['Spider Field']
        r.reader.field_spawn_timers=Mock(return_value=[{'remaining':1}])
        r.hover_field_monsters=Mock(side_effect=AssertionError('no live enemy'))
        r.gather(r.snapshot,'Spider Field')
        r.hover_field_monsters.assert_not_called()
        self.assertEqual(len(r.teleports),1)
        self.assertGreater(r.controls.clicks,0)

    def test_changed_root_aborts_before_any_write(self):
        from bss_reader import Respawning
        r,s=self.runner();r.write_tree.resolve.side_effect=[(123,(0,13,0)),(456,(0,13,0))]
        with self.assertRaises(Respawning):r.hover_field_monsters(s,'Pine')
        r.writer.write_physics_hold.assert_not_called()

    def test_hover_keeps_tool_input_when_enemies_temporarily_disappear(self):
        r,s=self.runner();s['monsters']=[]
        with self.assertRaises(Stopped):r.hover_field_monsters(s,'Pine')
        r.controls.click.assert_called_once()

    def test_brown_completion_exits_hover_for_reward_without_claiming_enemy_kill(self):
        r,s=self.runner();r.settings['priority_quest_npc']='Brown Bear'
        s['quests']=(Quest('Brown Bear: Test',(Task('Complete!',True,'pollen','Pine'),)),)
        s['hive']={'position':(100,3,0)}
        r.hover_field_monsters(s,'Pine')
        r.teleport.assert_called_once_with((100,3,0))
        r.writer.write_physics_hold.assert_not_called()

    def test_full_bag_exits_hover_for_conversion(self):
        r,s=self.runner()
        s.update(capacity=100,pollen=95,hive={'position':(100,3,0)})
        r.hover_field_monsters(s,'Pine')
        self.assertTrue(r.planner.converting)
        r.teleport.assert_called_once_with((100,3,0))

    def test_only_empty_monster_confirmation_triggers_landing_and_walking(self):
        r,s=self.runner();s['monsters']=[]
        with patch('bss_macro.MobHover') as policy:
            h=policy.return_value;h.target=(0,25,0);h.landing=(0,13,0);h.observe.return_value='land'
            r.hover_field_monsters(s,'Pine')
        r.teleport.assert_called_once_with((0,13,0));r.walker.bind.assert_called_once_with('Pine')

    def test_brown_reward_is_due_before_next_acceptance_timer(self):
        with tempfile.TemporaryDirectory() as folder:
            r=RepeatQuests('A',Path(folder)/'records.json')
            pending=Quest('Brown Bear: Blue',(Task('Collect pollen',False,'pollen','Blue'),))
            done=Quest(pending.title,(Task('Complete!',True,'pollen','Blue'),))
            self.assertEqual(done.giver,'Brown Bear')
            r.after_visit('Brown Bear',(),(pending,),100,[])
            s={'quests':(done,),'npcs':{'Brown Bear':{}}}
            self.assertEqual(r.due(s,300,{'quest_npcs':['Brown Bear']}),'Brown Bear')
            r.after_visit('Brown Bear',(done,),(done,),300,[])
            self.assertIsNone(r.due(s,301,{'quest_npcs':['Brown Bear']}))


if __name__=='__main__':unittest.main()
