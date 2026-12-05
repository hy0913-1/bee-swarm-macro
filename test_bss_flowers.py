"""Depleted patches, moving pickups and cached observations; no game input."""
import unittest
from unittest.mock import patch

from bss_flowers import FlowerMap, bloom_samples
from bss_gathering import FieldWalker, contains, flat_distance
from bss_macro import Runner
from test_bss_gathering import FIELD, token
import test_bss_gathering as gathering_fixture


def flowers(bloom=lambda x,z:1):
    return FlowerMap([{'position':(x,12,z),'bloom':bloom(x,z)}
                      for x in range(-28,29,4) for z in range(-28,29,4)])


class FlowerScoringTests(unittest.TestCase):
    def test_cut_tiles_score_lower_and_regrown_tiles_recover(self):
        full=[{'position':(i*4,12,0),'size':(4,2.5,4)} for i in range(20)]
        _,top=bloom_samples(full)
        cut=[dict(p,position=(p['position'][0],9.6,0)) for p in full]
        samples,kept_top=bloom_samples(cut,top)
        self.assertEqual(top,kept_top)
        self.assertLess(max(s['bloom'] for s in samples),.05)
        regrown,_=bloom_samples(full,kept_top)
        self.assertEqual(min(s['bloom'] for s in regrown),1)

    def test_too_few_observations_are_unknown_not_empty(self):
        self.assertEqual(bloom_samples([],12),(None,12))

    def test_sparse_isolated_tall_tile_is_not_a_dense_patch(self):
        sample=FlowerMap([{'position':(0,12,0),'bloom':1}])
        self.assertLess(sample.density((0,13,0)),.3)
        self.assertGreater(flowers().density((0,13,0)),.9)

    def test_patch_choices_respect_the_field_inset(self):
        field=dict(FIELD,rotation=(0,0,1,0,1,0,-1,0,0),size=(60,1,30))
        point,quality=flowers().best_patch(field,(0,13,0),4)
        self.assertTrue(contains(field,point,4))
        self.assertGreater(quality,.8)


class FlowerWalkerTests(unittest.TestCase):
    def setUp(self):
        self.walker=FieldWalker();self.walker.bind('Pineapple Patch')
        self.map=flowers(lambda x,z:1 if x>=8 else 0)

    def test_barren_nearest_token_loses_to_token_by_flowers(self):
        target=self.walker.next_target(FIELD,(0,13,0),[token(1,-4),token(2,12)],0,flowers=self.map)
        self.assertEqual(target.token_id,2)
        self.assertTrue(self.walker.flower_info['relocating'])

    def test_only_barren_tokens_cannot_prevent_walking_to_flowers(self):
        target=self.walker.next_target(FIELD,(0,13,0),[token(1,-4),token(2,-8)],0,flowers=self.map)
        self.assertEqual(target.kind,'flowers')
        self.assertGreater(target.position[0],4)
        self.assertGreater(self.map.density(target.position),.6)

    def test_nearby_pickup_on_route_still_advances_to_flowers(self):
        target=self.walker.next_target(FIELD,(0,13,0),[token(1,2)],0,flowers=self.map)
        self.assertEqual(target.token_id,1)
        destination=self.walker.flower_destination
        target=self.walker.next_target(FIELD,(2,13,0),[token(1,2),token(2,0)],.5,flowers=self.map)
        self.assertEqual(target.kind,'flowers')
        self.assertEqual(self.walker.flower_destination,destination)
        self.assertIn(1,self.walker.ignored)

    def test_new_token_behind_does_not_turn_character_back(self):
        self.walker.next_target(FIELD,(0,13,0),[],0,flowers=self.map)
        target=self.walker.next_target(FIELD,(2,13,0),[token(1,0)],.5,flowers=self.map)
        self.assertEqual(target.kind,'flowers')

    def test_a_long_side_trip_does_not_interrupt_relocation(self):
        self.walker.next_target(FIELD,(0,13,0),[],0,flowers=self.map)
        target=self.walker.next_target(FIELD,(1,13,0),[token(1,12,18)],.5,flowers=self.map)
        self.assertEqual(target.kind,'flowers')

    def test_sticky_token_is_dropped_when_its_patch_is_depleted(self):
        self.walker.next_target(FIELD,(0,13,0),[token(1,-8)],0,flowers=flowers())
        target=self.walker.next_target(FIELD,(0,13,0),[token(1,-8)],.5,flowers=self.map)
        self.assertEqual(target.kind,'flowers')

    def test_sticky_target_does_not_jitter_in_plentiful_flowers(self):
        rich=flowers()
        self.walker.next_target(FIELD,(0,13,0),[token(1,8),token(2,12)],0,flowers=rich)
        target=self.walker.next_target(FIELD,(1,13,0),[token(1,8),token(2,3)],.5,flowers=rich)
        self.assertEqual(target.token_id,1)

    def test_empty_patch_search_can_reach_rich_area_beyond_token_radius(self):
        large=dict(FIELD,size=(140,1,60))
        distant=FlowerMap([{'position':(x,12,z),'bloom':1 if x>35 else 0}
                          for x in range(-60,61,4) for z in range(-24,25,4)])
        target=self.walker.next_target(large,(0,13,0),[token(1,-3)],0,flowers=distant)
        self.assertEqual(target.kind,'flowers')
        self.assertGreater(flat_distance((0,13,0),target.position),25)
        self.assertTrue(contains(large,target.position,4))

    def test_unknown_flower_data_clears_stale_flower_destination(self):
        self.walker.next_target(FIELD,(0,13,0),[],0,flowers=self.map)
        target=self.walker.next_target(FIELD,(0,13,0),[token(1,-5)],.2)
        self.assertEqual(target.token_id,1)
        self.assertIsNone(self.walker.flower_destination)
        self.assertIsNone(self.walker.flower_info)


class FlowerIntegrationTests(unittest.TestCase):
    def test_reader_cache_is_throttled_and_changes_fields_immediately(self):
        calls=[]
        class Reader:
            def field_flowers(self,field):
                calls.append(field['address']);return flowers().samples
        runner=Runner.__new__(Runner);runner.reader=Reader();runner.notify=lambda *_:None
        field=dict(FIELD,address=1)
        with patch('bss_macro.time.monotonic',side_effect=[1,1.2,1.3,2.1]):
            first=runner.nearby_flowers(field)
            self.assertIs(runner.nearby_flowers(field),first)
            second=runner.nearby_flowers(dict(field,address=2))
            self.assertIsNot(first,second)
            self.assertIsNot(runner.nearby_flowers(dict(field,address=2)),second)
        self.assertEqual(calls,[1,2,2])

    def test_flower_relocation_uses_walking_without_field_teleports(self):
        fixture=gathering_fixture.GatherIntegrationTests();r=fixture.runner()
        r.nearby_flowers=lambda _:flowers(lambda x,z:1 if x>=8 else 0)
        r.nearby_tokens=lambda *_:[token(1,-4)]
        r.gather(r.snapshot,'Spider Field')
        self.assertEqual(r.walker.target.kind,'flowers')
        self.assertFalse(r.teleports)
        self.assertTrue(any('d' in keys for keys in r.controls.movements))
        self.assertFalse(r.controls.held)
        self.assertGreater(r.controls.clicks,0)


if __name__=='__main__':unittest.main()
