import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

from bss_activity import Activity,read_activity
from bss_commando import Commando,arena_from_parts
from bss_progression import Decision
from bss_macro import Runner
from bss_color_fields import ColorRouter
from bss_gathering import contains


ARENA={'position':(0,0,0),'size':(100,1,100)}
SETTINGS={'commando_enabled':True,'commando_interval':1800,'commando_timeout':120}


def state(**kw):
    s={'health':100,'max_health':100,'position':(20,3,0),'dialogue':None,'shop':None,
       'monsters':[],'dead_monster_ids':[],'mondo':None,'fields':{'Mountain Top Field':ARENA}}
    s.update(kw);return s


class ActivityTests(unittest.TestCase):
    def test_stock_is_timestamped_durable_and_separate_by_account(self):
        with tempfile.TemporaryDirectory() as d:
            a=Activity(d,'A','job');a.inventory({'Ticket':14,'Pineapple':0},100)
            self.assertEqual(read_activity(d,'A')['inventory']['items']['Pineapple'],0)
            self.assertEqual(read_activity(d,'A')['inventory']['observed_at'],100)
            self.assertEqual(read_activity(d,'B'),{})
            a.inventory(None,200)
            self.assertEqual(read_activity(d,'A')['inventory']['observed_at'],100)

    def test_mondo_disappearance_does_not_count_and_confirmed_death_counts_once_across_restart(self):
        with tempfile.TemporaryDirectory() as d:
            a=Activity(d,'A','job')
            def alive(hp):return state(mondo={'id':1,'alive':True},monsters=[{'id':1,'health':hp}])
            a.observe_mondo(alive(100),[],100)
            a.observe_mondo(alive(90),[],101)
            a.observe_mondo(state(),[],102)
            self.assertNotIn('mondo',a.record['bosses'])
            a.observe_mondo(state(mondo={'id':1,'alive':False}),[],103)
            self.assertEqual(a.record['bosses']['mondo']['confirmed'],1)
            a=Activity(d,'A','job');a.observe_mondo(state(mondo={'id':1,'alive':False}),[],104)
            self.assertEqual(a.record['bosses']['mondo']['confirmed'],1)

    def test_mondo_cannot_count_remote_death_without_participation(self):
        with tempfile.TemporaryDirectory() as d:
            a=Activity(d,'A','job')
            for n,h in enumerate([100,90]):
                a.observe_mondo(state(position=(500,3,0),mondo={'id':1,'alive':True},monsters=[{'id':1,'health':h}]),[],100+n)
            a.observe_mondo(state(mondo={'id':1,'alive':False}),[],102)
            self.assertNotIn('mondo',a.record['bosses'])

    def test_new_drop_burst_after_local_damage_counts_but_old_drops_do_not(self):
        with tempfile.TemporaryDirectory() as d:
            a=Activity(d,'A','job');tokens=[{'id':i} for i in range(6)]
            for n,h in enumerate([100,90]):a.observe_mondo(state(mondo={'id':1,'alive':True},monsters=[{'id':1,'health':h}]),tokens,100+n)
            a.observe_mondo(state(),tokens,102);self.assertNotIn('mondo',a.record['bosses'])
            a.observe_mondo(state(),tokens+[{'id':i} for i in range(10,15)],103)
            self.assertEqual(a.record['bosses']['mondo']['confirmed'],1)


class CommandoTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.a=Activity(self.temp.name,'A','job');self.c=Commando(self.a);self.base=Decision('gather','Rose Field')

    def begin(self):
        self.assertEqual(self.c.choose(self.base,state(),SETTINGS,1000,0).kind,'commando')
        self.c.entered=True

    def test_maximum_total_time_includes_spawn_wait_and_loot_and_does_not_reenter(self):
        self.begin()
        self.assertEqual(self.c.choose(self.base,state(),SETTINGS,1119,119).kind,'commando')
        self.assertEqual(self.c.choose(self.base,state(),SETTINGS,1120,120),self.base)
        self.assertEqual(self.c.record['phase'],'timeout')
        self.assertEqual(self.c.choose(self.base,state(),SETTINGS,1121,121),self.base)
        self.assertEqual(self.c.choose(self.base,state(),SETTINGS,2800,1800).kind,'commando')

    def test_wall_deadline_still_expires_after_clock_or_worker_pause(self):
        self.begin();self.c.choose(self.base,state(),SETTINGS,1121,5)
        self.assertFalse(self.c.active)

    def test_never_interrupts_dialogue_conversion_healing_or_mondo_to_start(self):
        for kind in ['dialogue','open_quests','convert','recover','mondo_fight','mondo_walk','gear_blender','shop','npc']:
            base=Decision(kind)
            self.assertEqual(self.c.choose(base,state(),SETTINGS,1000,0),base)
        self.assertFalse(self.c.active)

    def test_low_health_ends_attempt_instead_of_going_back_and_forth(self):
        self.begin();self.c.choose(Decision('recover'),state(health=15),SETTINGS,1010,10)
        self.assertEqual(self.c.record['phase'],'low_health')
        self.assertEqual(self.c.choose(self.base,state(),SETTINGS,1012,12),self.base)

    def test_restart_preserves_30_minute_reservation(self):
        self.begin();other=Commando(Activity(self.temp.name,'A','job'))
        self.assertEqual(other.record['phase'],'interrupted')
        self.assertEqual(other.choose(self.base,state(),SETTINGS,1100,0),self.base)

    def test_spawn_missing_gives_up_without_kill(self):
        self.begin();self.c.observe(state(),ARENA,[],1013,13)
        self.assertFalse(self.c.active);self.assertEqual(self.c.record['phase'],'unavailable')
        self.assertNotIn('commando',self.a.record['bosses'])

    def test_explicit_death_starts_loot_once_and_empty_grace_finishes(self):
        self.begin()
        boss={'id':4,'name':'Commando Chick (Lvl 3)','health':10,'position':(0,3,0)}
        self.c.observe(state(monsters=[boss]),ARENA,[],1001,1)
        self.c.observe(state(dead_monster_ids=[4]),ARENA,[],1002,2)
        self.assertEqual(self.a.record['bosses']['commando']['confirmed'],1)
        self.assertEqual(self.c.record['phase'],'loot')
        self.c.observe(state(),ARENA,[],1006,6)
        self.assertFalse(self.c.active)
        self.assertEqual(self.a.record['bosses']['commando']['confirmed'],1)

    def test_disappearance_does_not_count_and_ends_after_grace(self):
        self.begin();boss={'id':4,'name':'Commando Chick','health':10,'position':(0,3,0)}
        self.c.observe(state(monsters=[boss]),ARENA,[],1001,1)
        self.c.observe(state(),ARENA,[],1010,10)
        self.assertEqual(self.c.record['phase'],'missing')
        self.assertNotIn('commando',self.a.record['bosses'])

    def test_live_geometry_requires_floor_and_rejects_cramped_room(self):
        territory={'position':(0,20,0),'size':(100,40,100)}
        floor={'position':(0,-5,0),'size':(110,10,110)}
        wall={'position':(45,25,0),'size':(10,60,110)}
        arena=arena_from_parts(territory,[floor],[wall])
        self.assertEqual(arena['size'][0],90)
        self.assertTrue(contains(arena,(-5,3,0)))
        self.assertIsNone(arena_from_parts(territory,[],[wall]))

    def test_runtime_leaves_room_without_repeated_teleport(self):
        self.begin();r=Runner.__new__(Runner);r.commando=self.c;r.check=Mock()
        r.reader=SimpleNamespace(commando_arena=lambda:ARENA);r.teleport=Mock()
        r.commando_step(state(position=(500,3,0)))
        self.assertEqual(self.c.record['phase'],'left_arena');r.teleport.assert_not_called()

    def test_stop_is_not_swallowed(self):
        from bss_macro import Stopped
        r=Runner.__new__(Runner);r.commando=self.c;r.check=Mock(side_effect=Stopped('stop'))
        with self.assertRaises(Stopped):r.commando_step(state())


class PhoneAndRouteTests(unittest.TestCase):
    def test_cached_items_follow_selected_account_even_when_status_is_stale(self):
        import bss_phone as p
        with tempfile.TemporaryDirectory() as d:
            data=Path(d)/'artifacts/bss';a=Activity(data,'A','job');a.inventory({'Ticket':5},1)
            with patch.object(p,'ROOT',Path(d)),patch.object(p,'selection',return_value={'account':'A'}):
                self.assertEqual(p.status_data()['inventory']['items'],{'Ticket':5})
            with patch.object(p,'ROOT',Path(d)),patch.object(p,'selection',return_value={'account':'B'}):
                self.assertIsNone(p.status_data()['inventory'])

    def test_explicit_white_pool_selects_pumpkin(self):
        fields={'Pumpkin Patch':dict(ARENA,colors={'White':20}),'Pineapple Patch':dict(ARENA,colors={'White':70})}
        s=state(fields=fields,quests=[],hive={'bees':28})
        cfg={'color_field_candidates':{'White':['Pumpkin Patch']},'preferred_color_fields':{'White':'Pumpkin Patch'}}
        self.assertEqual(ColorRouter().pick('White',s,cfg,list(fields),0),'Pumpkin Patch')


if __name__=='__main__':unittest.main()
