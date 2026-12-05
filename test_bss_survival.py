"""Simulated monster geometry, recovery transitions and one-shot travel."""
import math
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import struct

from bss_gathering import contains
from bss_survival import MonsterAvoidance, clearance, path_clearance
from bss_progression import Planner, selectable_fields
from bss_reader import ObservationError, Reader
from test_bss_progression import state, settings
from test_bss_gathering import FIELD, token
import test_bss_gathering as gathering_tests


def monster(key=1, x=6, z=0, y=13, **changes):
    result = dict(id=key, name='Spider', position=(x,y,z), health=50, velocity=(0,0,0), radius=2)
    result.update(changes)
    return result


class AvoidanceTests(unittest.TestCase):
    def setUp(self):
        self.avoid = MonsterAvoidance()

    def target(self, mobs, point=(0,13,0), **kwargs):
        return self.avoid.target('Spider Field', FIELD, point, mobs, kwargs.get('health',100), 100, kwargs.get('now',0))

    def test_near_monster_causes_step_away_inside_field(self):
        mob = monster()
        target = self.target([mob])
        self.assertEqual(target.kind, 'evade')
        self.assertLess(target.position[0], 0)
        self.assertTrue(contains(FIELD, target.position, margin=4))
        self.assertGreater(clearance(target.position, mob), clearance((0,13,0), mob))

    def test_two_monsters_are_considered_together(self):
        mobs = [monster(x=7), monster(2,x=-7)]
        target = self.target(mobs)
        self.assertGreater(abs(target.position[2]), 5)
        self.assertGreater(min(clearance(target.position,m) for m in mobs), 5)

    def test_approaching_monster_triggers_before_current_distance_is_close(self):
        target = self.target([monster(x=35, velocity=(-30,0,0))])
        self.assertIsNotNone(target)

    def test_far_monster_does_not_disable_normal_collection(self):
        self.assertIsNone(self.target([monster(x=60)]))

    def test_dead_monster_does_not_block_loot_collection(self):
        self.assertIsNone(self.target([monster(health=0)]))

    def test_other_floor_monster_does_not_block_collection(self):
        self.assertIsNone(self.target([monster(y=50)]))

    def test_token_behind_monster_is_skipped_even_when_endpoint_is_far(self):
        safe, behind = token(1,-5), token(2,24)
        chosen = self.avoid.safe_tokens((0,13,0), [safe,behind], [monster(x=16)])
        self.assertEqual([x['id'] for x in chosen], [1])

    def test_evasion_near_edge_does_not_run_outside(self):
        target = self.target([monster(x=18)], point=(25,13,0))
        self.assertTrue(contains(FIELD,target.position,margin=4))
        self.assertGreater(abs(target.position[2]), 3)

    def test_health_loss_extends_caution_for_monster_at_longer_distance(self):
        mob = monster(x=31)
        self.assertIsNone(self.target([mob],health=100,now=0))
        self.assertIsNotNone(self.target([mob],health=80,now=.5))

    def test_monster_disappearance_resumes_collection(self):
        self.assertIsNotNone(self.target([monster()]))
        self.assertIsNone(self.target([],now=.2))


class RecoveryTests(unittest.TestCase):
    def test_low_hp_preempts_full_bag_reward_and_menu_operations(self):
        p = Planner()
        s = state(health=25,max_health=100,pollen=1000,alerts=['Black Bear'],quest_panel_ready=False)
        self.assertEqual(p.choose(s,0,settings()).kind,'recover')

    def test_recovery_hysteresis_waits_until_eighty_five_percent(self):
        p = Planner()
        cfg = settings()
        self.assertEqual(p.choose(state(health=20,max_health=100),0,cfg).kind,'recover')
        self.assertEqual(p.choose(state(health=50,max_health=100),1,cfg).kind,'recover')
        self.assertNotEqual(p.choose(state(health=85,max_health=100),2,cfg).kind,'recover')

    def test_death_does_not_attempt_teleport(self):
        self.assertEqual(Planner().choose(state(health=0,max_health=100),0,settings()).kind,'wait')


class IntegratedSurvivalTests(unittest.TestCase):
    def runner(self):
        return gathering_tests.GatherIntegrationTests().runner()

    def test_threat_preempts_token_and_gather_click_without_teleport(self):
        r = self.runner()
        r.snapshot['monsters'] = [monster()]
        r.gather(r.snapshot,'Spider Field')
        self.assertEqual(r.survival_mode,'evade')
        self.assertIn('a',set.union(set(),*r.controls.movements))
        self.assertEqual(r.controls.clicks,0)
        self.assertFalse(r.controls.held)
        self.assertFalse(r.teleports)

    def test_death_of_monster_resumes_clicks(self):
        r = self.runner()
        r.snapshot['monsters'] = [monster()]
        r.gather(r.snapshot,'Spider Field')
        r.snapshot['monsters'] = [monster(health=0)]
        r.gather(r.snapshot,'Spider Field')
        self.assertEqual(r.survival_mode,'gather')
        self.assertGreater(r.controls.clicks,0)


class SelectedFieldTests(unittest.TestCase):
    def test_manual_list_includes_locked_and_auto_excluded_fields(self):
        s = state(fields={'Spider Field':FIELD,'Stump Field':FIELD,'Ant Field':FIELD,'Mountain Top Field':FIELD}, hive={'bees':20})
        cfg = dict(settings(),minimum_bees={'Stump Field':10,'Mountain Top Field':25},excluded_fields=['Stump Field'])
        self.assertEqual(selectable_fields(s,cfg),['Ant Field','Mountain Top Field','Spider Field','Stump Field'])

    def runner(self):
        r = gathering_tests.GatherIntegrationTests().runner(position=(100,13,100))
        r.snapshot['hive'] = {'bees':20,'position':(100,13,100)}
        r.settings['minimum_bees'] = {'Spider Field':5}
        return r

    def test_selected_field_moves_once_and_does_not_start_gathering(self):
        r = self.runner()
        r.snapshot['hive']['bees'] = 1
        r.move_to_field('Spider Field')
        self.assertEqual(len(r.teleports),1)
        self.assertEqual(r.controls.clicks,0)
        self.assertFalse(r.controls.held)

    def test_unknown_field_never_writes_coordinates(self):
        r = self.runner()
        r.snapshot['hive']['bees'] = 1
        for field in ('Not a Field',):
            with self.assertRaises(ObservationError):
                r.move_to_field(field)
        self.assertFalse(r.teleports)

    def test_one_shot_operation_returns_before_auto_loop(self):
        r = self.runner()
        r.controls.focus = lambda: None
        r.controls.release = lambda: r.controls.movement(set())
        r.reader.assert_place = lambda: None
        r.reader.close = lambda: None
        r.writer = None
        r.cancel=SimpleNamespace(is_set=lambda:False)
        r.gather = lambda *args: self.fail('one-shot travel must not start gathering')
        with patch('bss_macro.write_text'),patch('bss_macro.STOP',SimpleNamespace(exists=lambda:False)):
            r.run(goto='Spider Field')
        self.assertEqual(len(r.teleports),1)
        self.assertEqual(r.controls.clicks,0)


class MonsterReaderTests(unittest.TestCase):
    def reader(self):
        reader = Reader.__new__(Reader)
        reader.ws = 100
        self.children = {100:[1,2],1:[10],2:[],10:[11,12],11:[],12:[]}
        names = {100:'Workspace',1:'Monsters',2:'FEMonsters',10:'Spider',11:'HumanoidRootPart',12:'Humanoid'}
        classes = {100:'Workspace',1:'Folder',2:'Folder',10:'Model',11:'Part',12:'Humanoid'}
        reader.tree = SimpleNamespace(children=lambda x:self.children[x],name=lambda x:names[x],class_name=lambda x:classes[x])
        offsets = {('Humanoid','Health'):16,('BasePart','Primitive'):8,('Primitive','AssemblyLinearVelocity'):24}
        reader.off = lambda g,k:offsets[g,k]
        self.memory = {28:struct.pack('<f',50),1035:struct.pack('<3f',2,0,0)}
        reader.read = lambda address,fmt:struct.unpack(fmt,self.memory[address])
        reader.proc = SimpleNamespace(ptr=lambda address:1011)
        reader.part = lambda obj:dict(position=(6,13,0),size=(4,4,4))
        return reader

    def test_live_monster_position_health_and_velocity_are_read(self):
        rows = self.reader().monsters()
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['name'],rows[0]['health'],rows[0]['velocity']),('Spider',50,(2,0,0)))

    def test_dead_model_is_excluded(self):
        reader = self.reader()
        self.memory[28] = struct.pack('<f',0)
        self.assertEqual(reader.monsters(),[])

    def test_empty_live_folders_are_empty_even_if_templates_exist_elsewhere(self):
        reader = self.reader()
        self.children[1] = []
        # Model 10 still exists, but is no longer in a live folder.
        self.assertEqual(reader.monsters(),[])

    def test_missing_humanoid_is_treated_as_conservative_unknown_threat(self):
        reader = self.reader()
        self.children[10] = [11]
        self.assertIsNone(reader.monsters()[0]['health'])

    def test_invalid_health_or_velocity_does_not_silently_disable_avoidance(self):
        reader = self.reader()
        self.memory[28] = struct.pack('<f',math.nan)
        with self.assertRaises(ObservationError):
            reader.monsters()
        self.memory[28] = struct.pack('<f',50)
        self.memory[1035] = struct.pack('<3f',math.nan,0,0)
        with self.assertRaises(ObservationError):
            reader.monsters()

    def test_duplicate_live_reference_is_not_counted_twice(self):
        reader = self.reader()
        self.children[2] = [10]
        self.assertEqual(len(reader.monsters()),1)


if __name__ == '__main__':
    unittest.main()
