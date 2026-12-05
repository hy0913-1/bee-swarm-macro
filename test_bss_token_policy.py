"""Policy and target-chain replays from static profile concepts; no live input."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bss_token_policy import token_policy,remaining_ratio,token_cost
from bss_gathering import FieldWalker
from bss_reader import Reader
import kl_coordinates as coordinates
from test_bss_gathering import FIELD,token
import test_bss_smooth_walking as motion
import test_bss_gathering as gathering


class TokenPolicyTests(unittest.TestCase):
    def test_percent_fraction_and_clock_are_never_confused(self):
        self.assertEqual(remaining_ratio({'remaining_ratio':.3}),.3)
        self.assertEqual(remaining_ratio({'remaining_percent':30}),.3)
        self.assertEqual(remaining_ratio({'text':'x10 30%'}),.3)
        self.assertEqual(remaining_ratio({'remaining_seconds':30,'duration_seconds':100}),.3)
        for b in ({'text':'x10'},{'text':'0:30'},{'remaining_ratio':30},{'text':'130%'}):
            self.assertIsNone(remaining_ratio(b))

    def test_sufficient_long_buff_is_skipped_but_expiring_one_is_valued(self):
        def policy(ratio):return token_policy({'type':'Baby Love'},{'verified':True,'values':{'BabyLove':{'remaining_ratio':ratio}}})
        self.assertFalse(policy(.8)['collect'])
        self.assertTrue(policy(.1)['collect'])
        self.assertGreater(policy(.1)['priority'],policy(.8)['priority'])

    def test_quest_token_overrides_redundant_buff_gate(self):
        task=SimpleNamespace(done=False,text='Collect 10 Baby Love Tokens')
        result=token_policy({'type':'BabyLove'},{'values':{'Baby Love':{'text':'80%'}}},
                            [SimpleNamespace(tasks=[task])])
        self.assertTrue(result['collect']);self.assertTrue(result['quest_required'])
        self.assertEqual(result['policy_reason'],'quest_token')
        task.done=True
        self.assertFalse(token_policy({'type':'BabyLove'},{'values':{'Baby Love':{'text':'80%'}}},
                                     [SimpleNamespace(tasks=[task])])['collect'])

    def test_unverified_or_unknown_duration_never_blocks_collection(self):
        t={'type':'Melody'}
        self.assertTrue(token_policy(t,{'verified':False,'values':{'Melody':{'text':'90%'}}})['collect'])
        self.assertTrue(token_policy(t,{'values':{'Melody':{'text':'0:30'}}})['collect'])

    def test_profile_boosts_only_relevant_tokens(self):
        t={'type':'Blue Boost'}
        self.assertGreater(token_policy(t,{},profile='blue')['priority'],token_policy(t,{},profile='mixed')['priority'])
        self.assertEqual(token_policy(t,{},profile='mixed')['priority'],token_policy(t,{},profile='red')['priority'])
        self.assertEqual(token_policy(t,{},profile='invalid')['hive_profile'],'mixed')

    def test_first_seen_age_is_not_an_expiration_timer(self):
        young=dict(token(1,8),priority=12,seen_age=1)
        old=dict(young,seen_age=1000)
        self.assertEqual(token_cost(young,(0,13,0),[]),token_cost(old,(0,13,0),[]))

    def test_cluster_can_beat_isolated_token_at_similar_distance(self):
        w=FieldWalker();ts=[token(1,5),token(2,-6),token(3,-6,1),token(4,-7)]
        self.assertEqual(w.next_target(FIELD,(0,13,0),ts,0).token_id,2)

    def test_huge_far_cluster_does_not_override_short_travel(self):
        w=FieldWalker();ts=[token(1,3)]+[token(i,24,i/100) for i in range(2,32)]
        self.assertEqual(w.next_target(FIELD,(0,13,0),ts,0).token_id,1)

    def test_redundant_or_unreachable_before_expiry_token_is_not_chased(self):
        w=FieldWalker();ts=[dict(token(1,2),collect=False),dict(token(2,10),priority=60,remaining_seconds=.1),token(3,-5)]
        self.assertEqual(w.next_target(FIELD,(0,13,0),ts,0).token_id,3)

    def test_cluster_behind_wall_cannot_influence_safe_choice(self):
        w=FieldWalker();ts=[token(1,-4)]+[token(i,5,i/100) for i in range(2,12)]
        selected=w.next_target(FIELD,(0,13,0),ts,0,route=lambda start,end:end[0]<0)
        self.assertEqual(selected.token_id,1)


class ChainedMotionTests(unittest.TestCase):
    def test_three_adjacent_targets_share_one_unbroken_key_hold(self):
        w=motion.World();next_points=iter([(10,13,0),(17,13,0),None]);calls=[]
        def retarget(s):calls.append(w.now);return next(next_points)
        result=w.walk((4,13,0),retarget=retarget,duration=2)
        self.assertEqual(result,'arrived');self.assertEqual(len(calls),3)
        self.assertEqual([keys for _,keys in w.events],[{'d'},set()])
        self.assertGreaterEqual(w.position[0],15.4)

    def test_disappearing_target_changes_direction_without_full_stop(self):
        w=motion.World();valid=[True]
        def target_valid():return valid[0] and w.now<.12
        def retarget(s):valid[0]=True;return (-6,13,0)
        # Invalidating on every subsequent sample is harmless and bounded.
        w.walk(retarget=retarget,target_valid=target_valid,duration=.4)
        self.assertEqual([k for _,k in w.events],[{'d'},{'a'},set()])

    def test_slow_target_planner_and_boundary_destination_release_keys(self):
        w=motion.World()
        def slow(s):w.now+=.2;return (10,13,0)
        self.assertEqual(w.walk((2,13,0),retarget=slow),'slow_plan')
        self.assertFalse(w.keys)


        w=motion.World()
        self.assertEqual(w.walk((2,13,0),retarget=lambda s:(100,13,0)),'unsafe')
        self.assertFalse(w.keys)

    def test_ui_interrupts_target_chain_and_prevents_further_planning(self):
        w=motion.World();w.ui_at=.16;calls=[]
        w.walk(retarget=lambda s:calls.append(s) or (20,13,0),duration=2)
        self.assertFalse(calls);self.assertFalse(w.keys)
        self.assertLessEqual(w.now,.201)

    def test_real_runner_retargets_when_live_token_disappears(self):
        r=gathering.GatherIntegrationTests().runner();w=motion.World()
        r.reader.walking_observation=w.observe;r.reader.monsters=lambda:[]
        r.reader.walking_tokens=lambda ts:[t for t in ts if t['id']!=1]
        r.nearby_tokens=lambda *_:[token(1,20),token(2,-22)]
        r.controls.movement=w.move;r.check=w.check;r.wait=w.wait;r.last_click=-1
        with patch('time.monotonic',w.clock):r.gather(r.snapshot,'Spider Field')
        self.assertGreater(r.walk_feedback['chained_targets'],0)
        self.assertIn({'a'},[keys for _,keys in w.events])
        self.assertTrue(all(keys for _,keys in w.events[1:-1]))
        self.assertFalse(w.keys);self.assertFalse(r.teleports)

    def test_real_runner_low_health_does_not_keep_walking(self):
        r=gathering.GatherIntegrationTests().runner();w=motion.World()
        base=w.observe
        def hurt():
            result=base();result['health']=15 if w.now>=.12 else 100;return result
        r.reader.walking_observation=hurt;r.reader.monsters=lambda:[]
        r.controls.movement=w.move;r.check=w.check;r.wait=w.wait;r.last_click=-1
        with patch('time.monotonic',w.clock):r.gather(r.snapshot,'Spider Field')
        self.assertEqual(r.walk_feedback['result'],'unsafe')
        self.assertFalse(w.keys)


class WalkingTokenReaderTests(unittest.TestCase):
    def reader(self,live):
        r=Reader.__new__(Reader);r.ws=1
        r.child=lambda *_:100;r.off=lambda *_:0
        r.tree=SimpleNamespace(children=lambda _:live)
        r.proc=SimpleNamespace(ptr=lambda address:100 if address in live else 200)
        r.read=lambda *_:(4,13,0)
        return r

    def test_missing_candidate_is_dropped_before_its_memory_is_read(self):
        r=self.reader([1]);calls=[]
        r.read=lambda address,fmt:calls.append(address) or (4,13,0)
        rows=r.walking_tokens([token(1,5),token(2,8)])
        self.assertEqual([t['id'] for t in rows],[1]);self.assertEqual(len(calls),1)

    def test_failed_read_is_only_ignored_after_confirmed_token_removal(self):
        r=self.reader([1]);live=[1];r.tree.children=lambda _:list(live)
        error=coordinates.MemoryReadError(299,12,0)
        def gone(*_):live.clear();raise error
        r.read=gone
        self.assertEqual(r.walking_tokens([token(1,5)]),[])
        live.append(1)
        def bad(*_):raise error
        r.read=bad
        with self.assertRaises(coordinates.MemoryReadError):r.walking_tokens([token(1,5)])

    def test_reused_object_in_another_folder_is_not_a_target(self):
        r=self.reader([1]);r.proc.ptr=lambda _:500
        r.read=lambda *_:self.fail('must not read another folder object')
        self.assertEqual(r.walking_tokens([token(1,5)]),[])


if __name__=='__main__':unittest.main()
