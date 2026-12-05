"""Wall/slope corner reproductions and bounded walking recovery."""
import unittest

from bss_navigation import WalkingRoutes
from bss_gathering import FieldWalker,WalkingBlocked,flat_distance
from test_bss_gathering import FIELD,token
from test_bss_flowers import flowers


class RouteTests(unittest.TestCase):
    def test_thin_wall_cannot_hide_between_sampling_points(self):
        field=dict(FIELD,size=(200,1,200))
        route=WalkingRoutes(field,[{'position':(.333,14,0),'size':(.01,12,40)}],padding=0)
        self.assertFalse(route((-50,13,0),(50,13,0)))

    def test_boundary_tangency_is_allowed_but_crossing_is_blocked(self):
        route=WalkingRoutes(FIELD,[{'position':(0,14,0),'size':(4,12,4)}],padding=0)
        self.assertTrue(route((-12,13,2),(12,13,2)))
        self.assertFalse(route((-12,13,1.99),(12,13,1.99)))
        self.assertTrue(route((-4,13,0),(0,13,4)))
        self.assertFalse(route((-4,13,0),(0,13,3.99)))

    def test_wall_between_endpoints_is_rejected(self):
        route=WalkingRoutes(FIELD,[{'position':(6,14,0),'size':(2,12,40)}])
        self.assertFalse(route((0,13,0),(12,13,0)))
        self.assertTrue(route((0,13,0),(-12,13,0)))

    def test_shallow_contact_can_escape_away_from_wall(self):
        route=WalkingRoutes(FIELD,[{'position':(8,14,0),'size':(4,12,40)}])
        self.assertTrue(route((5,13,0),(0,13,0)))
        self.assertFalse(route((5,13,0),(16,13,0)))
        self.assertFalse(route((5,13,0),(5,13,8)))

    def test_deeply_inside_unknown_geometry_is_not_treated_as_walkable(self):
        route=WalkingRoutes(FIELD,[{'position':(0,14,0),'size':(10,12,10)}])
        self.assertFalse(route((0,13,0),(12,13,0)))

    def test_escape_cannot_cross_a_second_obstacle(self):
        route=WalkingRoutes(FIELD,[{'position':(8,14,0),'size':(4,12,40)},
                                  {'position':(-4,14,0),'size':(2,12,40)}])
        self.assertFalse(route((5,13,0),(-10,13,0)))

    def test_field_boundary_still_limits_recovery(self):
        self.assertFalse(WalkingRoutes(FIELD,[])((0,13,0),(29,13,0)))

    def test_actual_bamboo_wedge_corner_replay(self):
        field={'position':(132.9634,18.172,-25.6),'size':(156.45,2,74.8)}
        route=WalkingRoutes(field,[{'position':(205.64975,25.22777,6.32497),
                                    'size':(12.79999,25.86001,83.90003)}])
        stuck=(198.17894,20,1.35928)
        self.assertFalse(route(stuck,(206,20,0)))
        self.assertTrue(route(stuck,(194,20,-4)))

    def test_rounded_strawberry_bounds_allow_outward_escape_but_not_entry(self):
        field={'position':(-178.175,18.132,-9.855),'size':(89.65,2,106.29)}
        box={'position':(-130.786,21.359,34.468),'size':(21.88,18.38,25.665),'bounds_only':True}
        route=WalkingRoutes(field,[box]);stuck=(-140.445,20,34.847)
        self.assertTrue(route(stuck,(-152,20,28)))
        self.assertFalse(route((-152,20,28),stuck))
        self.assertFalse(route(stuck,(-138,20,28)))


class WalkingRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.walker=FieldWalker();self.walker.bind('Bamboo Field')

    def test_failed_flower_patch_is_skipped_instead_of_reselected(self):
        map=flowers();start=(0,13,0)
        original=self.walker.next_target(FIELD,start,[],0,flowers=map)
        self.walker.flower_destination=original.position
        alternative=self.walker.next_target(FIELD,start,[],3.1,flowers=map)
        self.assertGreaterEqual(flat_distance(original.position,alternative.position),6)
        self.assertIsNone(self.walker.flower_destination)
        self.assertTrue(self.walker.blocked_positions)

    def test_obstacle_blocks_tokens_and_flower_destinations(self):
        route=WalkingRoutes(FIELD,[{'position':(8,14,0),'size':(3,12,60)}])
        target=self.walker.next_target(FIELD,(0,13,0),[token(1,12)],0,
                                       flowers=flowers(lambda x,z:1 if x>8 else .2),route=route)
        self.assertNotEqual(target.token_id,1)
        self.assertLess(target.position[0],5)
        self.assertTrue(route((0,13,0),target.position))

    def test_no_usable_route_raises_instead_of_endless_inputs(self):
        with self.assertRaises(WalkingBlocked):
            self.walker.next_target(FIELD,(0,13,0),[],0,route=lambda *_:False)

    def test_field_reset_clears_failed_places(self):
        self.walker.blocked_positions=[((5,13,0),100)]
        self.walker.bind('Pineapple Patch')
        self.assertFalse(self.walker.blocked_positions)


if __name__=='__main__':unittest.main()
