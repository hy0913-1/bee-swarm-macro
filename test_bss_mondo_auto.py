import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from bss_mondo import MondoLootTracker
from bss_reader import Reader, ObservationError
from bss_macro import Runner, Stopped


def tokens(n, start=0):
    return [{'id':i,'position':(0,0,0)} for i in range(start,start+n)]


class MondoLifecycleTests(unittest.TestCase):
    def test_old_tokens_and_missing_boss_are_not_kill_evidence(self):
        t=MondoLootTracker()
        self.assertFalse(t.observe(None,tokens(20),0))
        t.observe({'id':1,'alive':True},tokens(20),1)
        self.assertFalse(t.observe(None,tokens(20),2))

    def test_fresh_drop_burst_after_seen_boss_triggers_once(self):
        t=MondoLootTracker();t.observe({'id':1,'alive':True},tokens(1),0)
        self.assertTrue(t.observe(None,tokens(10),1));t.begin(1)
        self.assertFalse(t.observe(None,tokens(10),42))
        self.assertFalse(t.observe(None,tokens(10),43))

    def test_explicit_death_waits_for_drops(self):
        t=MondoLootTracker();t.observe({'id':1,'alive':True},[],0)
        self.assertFalse(t.observe({'id':1,'alive':False},[],1))
        self.assertTrue(t.observe(None,tokens(1),2))

    def test_empty_grace_and_timeout_finish_collection(self):
        t=MondoLootTracker();t.observe({'id':1,'alive':True},[],0)
        t.observe(None,tokens(5),1);t.begin(1)
        self.assertTrue(t.observe(None,[],2))
        self.assertFalse(t.observe(None,[],5))
        self.assertFalse(t.observe(None,tokens(10),65))

    def test_returning_alive_boss_cancels_loot_and_next_spawn_can_trigger(self):
        t=MondoLootTracker();boss={'id':1,'alive':True}
        t.observe(boss,[],0);t.observe(None,tokens(5),1);t.begin(1)
        self.assertFalse(t.observe(boss,[],2))
        self.assertTrue(t.observe(None,tokens(5),3))

    def test_stale_boss_observation_cannot_trigger_from_unrelated_tokens(self):
        t=MondoLootTracker();t.observe({'id':1,'alive':True},[],0)
        self.assertFalse(t.observe(None,tokens(10),11))


class ReaderLayoutTests(unittest.TestCase):
    def test_text_classes_use_their_own_exact_build_layout(self):
        for kind,offset in [('TextLabel',2608),('TextButton',3248),('TextBox',2600)]:
            r=Reader.__new__(Reader)
            r.tree=SimpleNamespace(build='version-2c6fd5e09aaf4cfa',class_name=lambda _:kind)
            r.off=lambda *args:2608
            reads=[]
            def read(address,size):
                reads.append(address)
                return b'OK'+b'\0'*14+struct.pack('<QQ',2,15)
            r.proc=SimpleNamespace(read=read)
            self.assertEqual(r.text(10000),'OK')
            self.assertEqual(reads,[10000+offset])

    def test_unknown_button_build_is_rejected(self):
        r=Reader.__new__(Reader);r.tree=SimpleNamespace(build='unknown',class_name=lambda _:'TextButton')
        with self.assertRaises(ObservationError):r.text(123)


class SessionTests(unittest.TestCase):
    def test_only_registered_job_can_pass_private_guard(self):
        r=Runner.__new__(Runner);r.settings={'private_server_only':True,'private_server_job_id':'private-job'}
        r.reader=SimpleNamespace(assert_place=lambda:None,off=lambda *a:0,
                                 tree=SimpleNamespace(model=0),proc=SimpleNamespace(string=lambda _:'private-job'))
        r.assert_session()
        r.reader.proc.string=lambda _:'other-job'
        with self.assertRaises(Stopped):r.assert_session()
        r.settings.pop('private_server_job_id')
        with self.assertRaises(Stopped):r.assert_session()


class WalkingRuntimeTests(unittest.TestCase):
    def runner(self):
        r=Runner.__new__(Runner)
        from bss_gathering import FieldWalker
        r.mondo_tracker=MondoLootTracker();r.mondo_walker=FieldWalker(150,0)
        r.check=Mock();r.wait=Mock();r.teleport=Mock();r.notify=Mock()
        r.controls=SimpleNamespace(movement=Mock())
        field={'position':(0,0,0),'size':(60,1,60)}
        s=dict(dialogue=None,shop=None,fields={'Mountain Top Field':field},position=(0,3,0),
               camera={'rotation':(1,0,0,0,1,0,0,0,1)})
        r.state=lambda:s
        return r,s

    def test_teleports_only_on_arrival_then_walks_and_releases_keys(self):
        r,s=self.runner();outside=dict(s,position=(100,3,0))
        loot=[{'id':1,'position':(10,3,0)}]
        r.walk_mondo_loot(outside,loot)
        r.walk_mondo_loot(s,loot)
        r.teleport.assert_called_once_with((0,3,0))
        self.assertEqual(r.controls.movement.call_args.args,(set(),))

    def test_fall_does_not_start_repeated_teleport_loop(self):
        r,s=self.runner();r.mondo_tracker.begin(0)
        r.walk_mondo_loot(dict(s,position=(0,-30,0)),tokens(1))
        r.teleport.assert_not_called()
        self.assertEqual(r.mondo_tracker.phase,'left_field')


if __name__=='__main__':unittest.main()
