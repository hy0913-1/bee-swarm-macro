"""Walking/collection regressions; all observations and inputs are simulated."""
import math
import time
import unittest

from bss_gathering import FieldWalker, WalkingBlocked, contains, local_point
from bss_macro import Runner, Stopped
from bss_survival import MonsterAvoidance
from bss_input import movement_keys


IDENTITY = (1, 0, 0, 0, 1, 0, 0, 0, 1)
FIELD = {'position': (0, 10, 0), 'size': (60, 1, 60), 'rotation': IDENTITY}


def token(key, x, z=0):
    return {'id': key, 'position': (x, 12, z)}


class WalkerTests(unittest.TestCase):
    def setUp(self):
        self.walker = FieldWalker()
        self.walker.bind('Spider Field')

    def test_nearby_token_interrupts_roaming(self):
        self.assertEqual(self.walker.next_target(FIELD, (0,13,0), [], 0).kind, 'roam')
        target = self.walker.next_target(FIELD, (0,13,0), [token(1,5)], .1)
        self.assertEqual((target.kind, target.token_id), ('token', 1))

    def test_target_is_sticky_when_a_different_token_becomes_closer(self):
        self.walker.next_target(FIELD, (0,13,0), [token(1,5),token(2,8)], 0)
        target = self.walker.next_target(FIELD, (1,13,0), [token(1,5),token(2,2)], .2)
        self.assertEqual(target.token_id, 1)

    def test_nearest_reachable_inset_token_wins(self):
        target = self.walker.next_target(FIELD, (0,13,0), [token(1,29),token(2,4),token(3,9)], 0)
        self.assertEqual(target.token_id, 2)

    def test_tokens_outside_field_or_far_away_are_not_chased(self):
        target = self.walker.next_target(FIELD, (0,13,0), [token(1,31),token(2,26)], 0)
        self.assertEqual(target.kind, 'roam')

    def test_missing_token_is_dropped_immediately(self):
        self.walker.next_target(FIELD, (0,13,0), [token(1,5)], 0)
        self.assertEqual(self.walker.next_target(FIELD, (1,13,0), [], .2).kind, 'roam')

    def test_arrived_token_is_not_repeatedly_targeted_during_removal_delay(self):
        self.walker.next_target(FIELD, (0,13,0), [token(1,5)], 0)
        target = self.walker.next_target(FIELD, (5,13,0), [token(1,5)], .3)
        self.assertEqual(target.kind, 'roam')
        self.assertIn(1, self.walker.ignored)

    def test_unreachable_token_is_skipped_without_jump_or_teleport(self):
        self.walker.next_target(FIELD, (0,13,0), [token(1,5)], 0)
        target = self.walker.next_target(FIELD, (0,13,0), [token(1,5)], 2.6)
        self.assertEqual(target.kind, 'roam')
        self.assertGreater(self.walker.ignored[1], 2.6)

    def test_edge_recovery_ignores_tokens_and_walks_to_center(self):
        target = self.walker.next_target(FIELD, (29,13,0), [token(1,24)], 0)
        self.assertEqual(target.kind, 'return')
        self.assertEqual(target.position, (0,13,0))

    def test_stalled_edge_recovery_stops(self):
        self.walker.next_target(FIELD, (29,13,0), [], 0)
        with self.assertRaises(WalkingBlocked):
            self.walker.next_target(FIELD, (29,13,0), [], 3.1)

    def test_falling_off_the_field_stops(self):
        with self.assertRaises(WalkingBlocked):
            self.walker.next_target(FIELD, (0,-20,0), [], 0)

    def test_roaming_stops_after_three_blocked_directions(self):
        self.walker.next_target(FIELD, (0,13,0), [], 0)
        self.walker.next_target(FIELD, (0,13,0), [], 3.1)
        self.walker.next_target(FIELD, (0,13,0), [], 6.2)
        with self.assertRaises(WalkingBlocked):
            self.walker.next_target(FIELD, (0,13,0), [], 9.3)

    def test_field_rotation_is_respected(self):
        # Local X runs along world -Z, local Z along world +X.
        field = dict(FIELD, size=(60,1,20), rotation=(0,0,1,0,1,0,-1,0,0))
        self.assertTrue(contains(field, (0,13,20)))
        self.assertFalse(contains(field, (20,13,0)))
        self.assertEqual(local_point(field, 10, 0), (0,13,-10))

    def test_camera_rotation_changes_keys_but_not_world_target(self):
        self.assertEqual(movement_keys((0,13,0), (5,13,0), IDENTITY), {'d'})
        rotated = (0,0,-1,0,1,0,1,0,0)
        self.assertEqual(movement_keys((0,13,0), (5,13,0), rotated), {'w'})


class FakeControls:
    def __init__(self):
        self.held = set()
        self.movements = []
        self.clicks = 0

    def movement(self, keys):
        self.held = set(keys)
        self.movements.append(set(keys))

    def click(self, point, viewport, **kwargs):
        if kwargs.get('valid', lambda: True)():
            self.clicks += 1
        return True


class FakeReader:
    sg = 0

    def child(self, *args):
        return 0

    def visible(self, *args):
        return False


class GatherIntegrationTests(unittest.TestCase):
    def runner(self, position=(0,13,0)):
        r = Runner.__new__(Runner)
        r.controls, r.reader = FakeControls(), FakeReader()
        r.walker = FieldWalker()
        r.avoidance = MonsterAvoidance()
        r.survival_mode = 'gather'
        r.notify = lambda *args: None
        r.settings = {'no_progress_seconds': 180}
        r.last_click, r.last_progress = 0, None
        r.progress_at = time.monotonic()
        r.token_scan_at, r.token_scan_cache = 0, []
        r.nearby_tokens = lambda *args: [token(1,5)]
        r.wait = lambda *args: None
        r.snapshot = dict(dialogue=None, shop=None, position=position, honey=100, pollen=20, health=100, max_health=100, monsters=[],
                          quests=(), fields={'Spider Field': FIELD},
                          camera={'rotation': IDENTITY, 'viewport': (1920,1080)})
        r.state = lambda: r.snapshot
        r.teleports = []
        def teleport(point):
            self.assertFalse(r.controls.held, 'walking keys must be released before travel')
            r.teleports.append(point)
            r.snapshot['position'] = point
        r.teleport = teleport
        return r

    def test_arrived_field_uses_walking_and_clicks_with_zero_teleports(self):
        r = self.runner()
        for _ in range(10):
            r.gather(r.snapshot, 'Spider Field')
        self.assertFalse(r.teleports)
        self.assertIn({'d'}, r.controls.movements)
        self.assertFalse(r.controls.held)
        self.assertGreater(r.controls.clicks, 0)

    def test_travel_teleports_once_then_token_collection_walks(self):
        r = self.runner(position=(100,13,100))
        r.controls.held = {'w'}
        for _ in range(3):
            r.gather(r.snapshot, 'Spider Field')
        self.assertEqual(len(r.teleports), 1)
        self.assertIn({'d'}, r.controls.movements)
        self.assertFalse(r.controls.held)

    def test_slight_boundary_crossing_returns_on_foot(self):
        r = self.runner()
        r.gather(r.snapshot, 'Spider Field')
        r.snapshot['position'] = (31,13,0)
        r.gather(r.snapshot, 'Spider Field')
        self.assertFalse(r.teleports)
        self.assertEqual(r.controls.movements[-2], {'a'})
        self.assertFalse(r.controls.held)

    def test_stop_during_walking_releases_keys_immediately(self):
        r = self.runner()
        def interrupt(*args):
            raise Stopped('F6')
        r.wait = interrupt
        with self.assertRaises(Stopped):
            r.gather(r.snapshot, 'Spider Field')
        self.assertIn({'d'}, r.controls.movements)
        self.assertFalse(r.controls.held)
        self.assertFalse(r.teleports)

    def test_blocking_dialogue_releases_movement_before_failing(self):
        r = self.runner()
        r.gather(r.snapshot, 'Spider Field')
        r.snapshot['dialogue'] = {'name': 'Black Bear'}
        with self.assertRaises(Exception):
            r.gather(r.snapshot, 'Spider Field')
        self.assertFalse(r.controls.held)
        self.assertFalse(r.teleports)

    def test_fall_does_not_trigger_repeated_field_teleports(self):
        r = self.runner()
        r.gather(r.snapshot, 'Spider Field')
        r.snapshot['position'] = (0,-20,0)
        with self.assertRaises(WalkingBlocked):
            r.gather(r.snapshot, 'Spider Field')
        self.assertFalse(r.controls.held)
        self.assertFalse(r.teleports)

    def test_leaving_gathering_clears_held_keys_and_stale_target(self):
        r = self.runner()
        r.gather(r.snapshot, 'Spider Field')
        r.stop_walking()
        self.assertFalse(r.controls.held)
        self.assertIsNone(r.walker.field_name)
        self.assertIsNone(r.walker.target)

    def test_recent_mob_drops_get_bounded_collection_before_flower_relocation(self):
        r=self.runner();r.snapshot['fields']['Spider Field']=dict(FIELD,size=(120,1,120))
        r.material_loot=('Spider Field',time.monotonic()+30)
        r.nearby_tokens=lambda *_:[token(1,40)]
        r.nearby_flowers=lambda *_:self.fail('Fresh mob drops must be collected before flower relocation')
        r.gather(r.snapshot,'Spider Field')
        self.assertEqual(r.walker.target.token_id,1)
        self.assertFalse(r.teleports)
        self.assertEqual(r.walker.token_radius,150)
        r.material_loot=('Spider Field',0);r.nearby_flowers=lambda *_:None
        r.gather(r.snapshot,'Spider Field')
        self.assertEqual(r.walker.token_radius,25)
        self.assertNotEqual(r.walker.target.token_id,1)


if __name__ == '__main__':
    unittest.main()
