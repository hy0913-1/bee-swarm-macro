"""Coordinate-hold verification uses fake poses/writers; no live writes."""
from types import SimpleNamespace
import unittest

from bss_position_hold import HoldMonitor, HoldRejected
from bss_macro import Stopped
import test_bss_gathering as gathering_tests


class HoldMonitorTests(unittest.TestCase):
    def test_stable_local_position_can_be_maintained_until_user_stops(self):
        monitor = HoldMonitor((0,13,0),0)
        for now in (0,1,10,100,1000):
            self.assertEqual(monitor.observe((0,13,0),now),'local_hold')

    def test_never_arriving_is_bounded(self):
        monitor = HoldMonitor((0,13,0),0)
        self.assertEqual(monitor.observe((100,13,0),.1),'arriving')
        with self.assertRaises(HoldRejected):
            monitor.observe((100,13,0),3)

    def test_small_temporary_knockback_is_not_counted_as_large_return(self):
        monitor = HoldMonitor((0,13,0),0)
        monitor.observe((0,13,0),0)
        self.assertEqual(monitor.observe((9,13,0),.1),'correcting')
        monitor.observe((0,13,0),.2)
        self.assertFalse(monitor.corrections)

    def test_three_separate_large_returns_are_reported(self):
        monitor = HoldMonitor((0,13,0),0)
        for now in (0,1):
            monitor.observe((0,13,0),now)
            monitor.observe((250,13,0),now+.1)
        monitor.observe((0,13,0),2)
        with self.assertRaisesRegex(HoldRejected,'3회'):
            monitor.observe((250,13,0),2.1)

    def test_same_far_episode_is_only_counted_once_then_times_out(self):
        monitor = HoldMonitor((0,13,0),0)
        monitor.observe((0,13,0),0)
        for now in (.1,.2,.4,1):
            monitor.observe((250,13,0),now)
        self.assertEqual(len(monitor.corrections),1)
        with self.assertRaises(HoldRejected):
            monitor.observe((250,13,0),2.2)

    def test_old_corrections_expire_from_window(self):
        monitor = HoldMonitor((0,13,0),0)
        monitor.observe((0,13,0),0)
        monitor.observe((250,13,0),.1)
        monitor.observe((0,13,0),.2)
        monitor.observe((250,13,0),11)
        self.assertEqual(len(monitor.corrections),1)


class HoldRunnerTests(unittest.TestCase):
    def runner(self):
        r = gathering_tests.GatherIntegrationTests().runner(position=(100,13,100))
        r.snapshot['hive'] = {'bees':1,'position':(100,13,100)}
        r.settings['minimum_bees'] = {'Spider Field':5}
        self.position = (100,13,100)
        self.writes = []
        def write(address, point):
            self.writes.append((address,point))
            self.position = point
            r.snapshot['position'] = point
        r.writer = SimpleNamespace(write_physics_hold=write)
        r.ensure_writer = lambda: None
        r.write_tree = SimpleNamespace(resolve=lambda:(12,self.position))
        r.reader.health = lambda:100
        r.publish = lambda *args:None
        self.checks = 0
        def check():
            self.checks += 1
            if self.checks > 5:
                raise Stopped('F6')
        r.check = check
        return r

    def test_hold_uses_continuous_own_root_writer_not_one_shot_teleport(self):
        r = self.runner()
        with self.assertRaises(Stopped):
            r.hold_field('Spider Field')
        self.assertEqual(len(self.writes),5)
        self.assertTrue(all(address==12 and point==(0,13,0) for address,point in self.writes))
        self.assertFalse(r.teleports)

    def test_replaced_root_stops_before_writing_to_new_character(self):
        r = self.runner()
        poses = iter([(12,self.position),(12,self.position),(99,self.position)])
        r.write_tree.resolve = lambda:next(poses)
        with self.assertRaisesRegex(Stopped,'캐릭터'):
            r.hold_field('Spider Field')
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.writes[0][0],12)

    def test_dead_character_is_not_repositioned(self):
        r = self.runner()
        r.reader.health = lambda:0
        with self.assertRaisesRegex(Stopped,'사망'):
            r.hold_field('Spider Field')
        self.assertFalse(self.writes)


if __name__ == '__main__':
    unittest.main()
