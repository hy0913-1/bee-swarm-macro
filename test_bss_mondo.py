"""Fake clock, poses and inventory; never connects to or controls Roblox."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bss_mondo import BurstAborted, burst_pickup, evidence, inventory_rows
from bss_macro import Stopped
import test_bss_gathering as gathering


class FakeBurst:
    def __init__(self):
        self.now = 0
        self.position = (100,13,100)
        self.root = 12
        self.tokens = {1:{'id':1,'position':(5,12,0)},2:{'id':2,'position':(-5,12,0)}}
        self.writes, self.report = [], {}

    def guard(self):
        pass

    def sleep(self, seconds):
        self.now += seconds

    def write(self, root, point):
        self.writes.append((self.now,root,point))
        self.position = point

    def run(self):
        burst_pickup(gathering.FIELD,lambda:list(self.tokens.values()),lambda key:self.tokens.get(key),
                     lambda:(self.root,self.position),self.write,self.guard,self.report,
                     clock=lambda:self.now,sleep=self.sleep)


class BurstTests(unittest.TestCase):
    def test_burst_ends_within_five_seconds_and_write_budget(self):
        f = FakeBurst()
        f.run()
        self.assertLessEqual(f.now,5.00001)
        self.assertGreater(len(f.writes),0)
        self.assertLessEqual(len(f.writes),400)
        self.assertEqual(f.report['attempted_tokens'],2)

    def test_no_tokens_means_no_coordinate_write(self):
        f = FakeBurst()
        f.tokens.clear()
        f.run()
        self.assertFalse(f.writes)
        self.assertEqual(f.report['phase'],'no_tokens')

    def test_stopping_after_first_write_never_writes_again(self):
        f = FakeBurst()
        def guard():
            if f.writes:
                raise Stopped('F6')
        f.guard = guard
        with self.assertRaises(Stopped):
            f.run()
        self.assertEqual(len(f.writes),1)

    def test_character_replacement_never_writes_to_new_root(self):
        f = FakeBurst()
        base_write = f.write
        def replace(root,point):
            base_write(root,point)
            f.root = 99
        f.write = replace
        with self.assertRaises(BurstAborted):
            f.run()
        self.assertEqual(len(f.writes),1)
        self.assertEqual(f.writes[0][1],12)

    def test_disappearing_tokens_are_not_reused(self):
        f = FakeBurst()
        base_write = f.write
        def remove(root,point):
            base_write(root,point)
            f.tokens.clear()
        f.write = remove
        f.run()
        self.assertEqual(len(f.writes),1)

    def test_outside_field_tokens_are_never_targets(self):
        f = FakeBurst()
        f.tokens = {1:{'id':1,'position':(300,12,0)}}
        f.run()
        self.assertFalse(f.writes)

    def test_a_slow_read_cannot_write_after_the_deadline(self):
        f = FakeBurst()
        def read_tokens():
            f.now += 6
            return list(f.tokens.values())
        burst_pickup(gathering.FIELD,read_tokens,lambda key:f.tokens[key],lambda:(12,f.position),
                     f.write,f.guard,f.report,clock=lambda:f.now,sleep=f.sleep)
        self.assertFalse(f.writes)


class EvidenceTests(unittest.TestCase):
    def test_honey_alone_is_not_item_reward_confirmation(self):
        result = evidence({'Oil':5},{'Oil':5},100,10000)
        self.assertEqual(result['result'],'no_item_increase_observed')
        self.assertFalse(result['item_increases'])
        self.assertEqual(result['mondo_attribution'],'unverified')

    def test_missing_before_count_is_not_assumed_zero(self):
        result = evidence({}, {'Mythic Egg':1},100,100)
        self.assertEqual(result['result'],'inventory_unverified')
        self.assertFalse(result['item_increases'])

    def test_readable_item_increase_is_observed_but_not_attributed_to_mondo(self):
        result = evidence({'Oil':5},{'Oil':7},100,120)
        self.assertEqual(result['item_increases'],{'Oil':2})
        self.assertEqual(result['mondo_attribution'],'unverified')

    def test_unreadable_inventory_stays_unverified(self):
        self.assertEqual(evidence(None,None,100,120)['result'],'inventory_unverified')

    def test_ambiguous_and_abbreviated_counts_are_rejected(self):
        rows = [{'item':'Oil','count':'x5'},{'item':'Oil','count':'x9'},
                {'item':'Treat','count':'1.2K'},{'item':'Frame','count':'x5'},
                {'item':'Royal Jelly','count':'1,2'},{'item':'Ticket','count':'×1,234'}]
        self.assertEqual(inventory_rows(rows),{'Ticket':1234})


class RunnerModeTests(unittest.TestCase):
    def runner(self):
        r = gathering.GatherIntegrationTests().runner()
        r.snapshot['fields'] = {'Mountain Top Field':gathering.FIELD}
        r.snapshot['hive'] = {'bees':20,'position':(100,13,100)}
        r.reader.field_tokens = lambda field:[{'id':1,'position':(5,12,0)}]
        r.reader.field_token = lambda field,key:{'id':key,'position':(5,12,0)}
        r.reader.health = lambda:100
        r.ensure_writer = lambda:None
        r.writer = SimpleNamespace(write_physics_hold=lambda *args:None)
        r.write_tree = SimpleNamespace(resolve=lambda:(12,(0,13,0)))
        r.check = lambda:None
        r.publish = lambda *args:None
        counts = iter([{'Oil':5},{'Oil':6}])
        r.capture_inventory = lambda:next(counts)
        self.messages = []
        r.notify = self.messages.append
        return r

    def test_live_mondo_means_no_inventory_or_coordinate_actions(self):
        r = self.runner()
        r.snapshot['monsters'] = [{'name':'Mondo Chick (Lvl 8)'}]
        r.capture_inventory = lambda:self.fail('inventory must not be opened')
        with patch('bss_macro.write_text') as saved:
            r.mondo_loot()
        self.assertFalse(r.teleports)
        result = json.loads(saved.call_args.args[1])
        self.assertEqual(result['outcome'],'boss_alive')
        self.assertEqual(result['writes'],0)

    def test_no_field_drops_means_no_inventory_or_coordinate_actions(self):
        r = self.runner()
        r.reader.field_tokens = lambda field:[]
        r.capture_inventory = lambda:self.fail('inventory must not be opened')
        with patch('bss_macro.write_text') as saved:
            r.mondo_loot()
        self.assertFalse(r.teleports)
        self.assertEqual(json.loads(saved.call_args.args[1])['outcome'],'no_tokens')

    def test_completed_attempt_records_real_count_change_and_returns_to_hive(self):
        r = self.runner()
        def fake_burst(*args,**kwargs):
            args[6].update(writes=20,attempted_tokens=2,observed_returns=1,bound_root=12)
        with patch('bss_macro.burst_pickup',fake_burst),patch('bss_macro.write_text') as saved:
            r.mondo_loot()
        result = json.loads(saved.call_args.args[1])
        self.assertEqual(result['item_increases'],{'Oil':1})
        self.assertEqual(result['mondo_attribution'],'unverified')
        self.assertEqual(r.teleports,[(100,13,100)])

    def test_cancel_does_not_run_return_teleport_or_post_inventory_clicks(self):
        r = self.runner()
        captures = []
        r.capture_inventory = lambda:captures.append(1) or {'Oil':5}
        def cancel(*args,**kwargs):
            args[6]['writes'] = 3
            raise Stopped('F6')
        with patch('bss_macro.burst_pickup',cancel),patch('bss_macro.write_text') as saved:
            with self.assertRaises(Stopped):
                r.mondo_loot()
        result = json.loads(saved.call_args.args[1])
        self.assertEqual(result['writes'],3)
        self.assertEqual(result['outcome'],'interrupted_or_error')
        self.assertFalse(r.teleports)
        self.assertEqual(len(captures),1)

    def test_tokens_disappearing_during_preparation_do_not_trigger_return_teleport(self):
        r = self.runner()
        def empty_burst(*args,**kwargs):
            args[6].update(writes=0,attempted_tokens=0)
        with patch('bss_macro.burst_pickup',empty_burst),patch('bss_macro.write_text') as saved:
            r.mondo_loot()
        self.assertFalse(r.teleports)
        self.assertEqual(json.loads(saved.call_args.args[1])['outcome'],'no_pickup_writes')

    def test_replacement_after_burst_does_not_trigger_post_actions(self):
        r = self.runner()
        r.write_tree.resolve = lambda:(99,(0,13,0))
        def burst(*args,**kwargs):
            args[6].update(writes=3,attempted_tokens=1,bound_root=12)
        with patch('bss_macro.burst_pickup',burst),patch('bss_macro.write_text'):
            with self.assertRaises(Stopped):
                r.mondo_loot()
        self.assertFalse(r.teleports)

    def test_new_mondo_during_preparation_prevents_burst(self):
        r = self.runner()
        def capture():
            r.snapshot['monsters'] = [{'name':'Mondo Chick'}]
            return {'Oil':5}
        r.capture_inventory = capture
        with patch('bss_macro.burst_pickup') as burst,patch('bss_macro.write_text') as saved:
            r.mondo_loot()
        burst.assert_not_called()
        self.assertFalse(r.teleports)
        self.assertEqual(json.loads(saved.call_args.args[1])['outcome'],'boss_alive')


if __name__ == '__main__':
    unittest.main()
