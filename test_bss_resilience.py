"""Replay transient UI/path failures and stop/transaction boundaries offline."""
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from bss_resilience import RecoveryBudget
from bss_reader import Reader,ObservationError,TransientObservation
from bss_input import Retryable
from bss_gathering import WalkingBlocked
from bss_macro import Runner,Stopped
from bss_progression import Decision
from bss_quest_refresh import QuestDisplayRefresh
from test_bss_progression import state


class PolicyTests(unittest.TestCase):
    def test_one_frame_string_failure_retries_then_exhausts_without_success_reset(self):
        b=RecoveryBudget();d=Decision('gather','Field');e=TransientObservation('UI')
        for attempt,now in enumerate((0,240,480),1):
            self.assertEqual(b.plan(e,d,now).attempt,attempt);b.recovered()
        self.assertIsNone(b.plan(e,d,720));self.assertEqual(b.last['phase'],'exhausted')
        self.assertIsNotNone(b.plan(e,d,2400))

    def test_unrelated_errors_share_a_total_retry_limit(self):
        b=RecoveryBudget()
        for i in range(8):self.assertIsNotNone(b.plan(TransientObservation('UI'),Decision('npc',str(i)),i))
        self.assertIsNone(b.plan(TransientObservation('UI'),Decision('npc','another'),9))

    def test_unknown_errors_and_identity_errors_are_never_retried(self):
        for error in (ValueError('bug'),RuntimeError('unresolved purchase'),Stopped('F6'),
                      ObservationError('wrong build'),ObservationError('wrong server')):
            self.assertIsNone(RecoveryBudget().plan(error,Decision('gather','Field'),0))

    def test_spending_or_crafting_errors_never_replay_commit(self):
        for kind in ('gear_purchase','purchase_goal','shop','gear_blender'):
            for error in (TransientObservation('UI'),Retryable('partial click'),WalkingBlocked('blocked')):
                self.assertIsNone(RecoveryBudget().plan(error,Decision(kind,'item'),0))

    def test_only_explicit_close_only_error_can_recover_after_a_transaction(self):
        self.assertIsNotNone(RecoveryBudget().plan(TransientObservation('close','ui_close'),Decision('gear_blender'),0))
        self.assertIsNone(RecoveryBudget().plan(TransientObservation('payment uncertain'),Decision('gear_blender'),0))

    def test_walk_error_carries_field_and_focus_error_is_distinct(self):
        plan=RecoveryBudget().plan(WalkingBlocked('blocked'),Decision('gather','Pine Tree Forest'),0)
        self.assertEqual((plan.category,plan.field),('walk','Pine Tree Forest'))
        self.assertEqual(RecoveryBudget().plan(Retryable('게임이 전면에 없어'),None,0).category,'focus')


class ReaderRaceTests(unittest.TestCase):
    def reader(self,head):
        r=Reader.__new__(Reader);r.tree=SimpleNamespace(class_name=lambda _: 'TextLabel',build='test')
        r.off=lambda *_:100;r.proc=SimpleNamespace(read=Mock(return_value=head))
        return r

    def test_invalid_utf8_becomes_retryable_without_replacement_text(self):
        head=bytearray(32);head[0]=255;struct.pack_into('<QQ',head,16,1,15)
        with patch('bss_reader.text_offset',return_value=100):
            with self.assertRaises(TransientObservation):self.reader(bytes(head)).text(1000)

    def test_changing_string_length_does_not_attempt_unsafe_read(self):
        head=bytearray(32);struct.pack_into('<QQ',head,16,9000,9000)
        r=self.reader(bytes(head))
        with patch('bss_reader.text_offset',return_value=100):
            with self.assertRaises(TransientObservation):r.text(1000)
        r.proc.read.assert_called_once()

    def test_unknown_text_offsets_remain_fatal(self):
        with patch('bss_reader.text_offset',side_effect=ValueError('unsupported build')):
            with self.assertRaises(ObservationError) as error:self.reader(bytes(32)).text(1000)
        self.assertNotIsInstance(error.exception,TransientObservation)


class RecoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.data=Path(self.tmp.name)
        self.r=Runner.__new__(Runner);r=self.r
        r.settings={'account':'A','auto_recover_enabled':True,'prevent_system_sleep':False}
        r.recovery_budget=RecoveryBudget();r.notify=Mock();r.recovery_wait=Mock()
        r.assert_session=Mock();r.check_stop=Mock();r.walker=SimpleNamespace(reset=Mock())
        r.reader=SimpleNamespace(tree=SimpleNamespace(name=lambda _:self.account),player=lambda:1,world={'old':True},close=Mock())
        self.account='A';r.controls=SimpleNamespace(release=Mock(),foreground=Mock(return_value=True),
            focus=Mock(),desktop_idle_seconds=Mock(return_value=30))
        r.planner=SimpleNamespace(blocked={});r.save_recovery=Mock();r.publish_runtime_pause=Mock()

    def test_ui_recovery_releases_keys_and_discards_stale_targets_without_clicking(self):
        r=self.r
        self.assertTrue(r.recover_transient(TransientObservation('button moved','ui'),Decision('npc','Brown Bear')))
        r.controls.release.assert_called_once();r.walker.reset.assert_called_once()
        self.assertIsNone(r.reader.world);self.assertIsNone(r.last_progress)
        self.assertFalse(r.planner.blocked);r.controls.focus.assert_not_called()

    def test_path_failure_temporarily_excludes_field_without_teleporting(self):
        r=self.r;r.teleport=Mock()
        self.assertTrue(r.recover_transient(WalkingBlocked('blocked'),Decision('gather','Field')))
        self.assertIn('Field',r.planner.blocked);r.teleport.assert_not_called()

    def test_manual_stop_during_recovery_prevents_any_new_action(self):
        r=self.r;r.recovery_wait.side_effect=Stopped('phone stop')
        with self.assertRaises(Stopped):r.recover_transient(TransientObservation('UI'),None)
        r.walker.reset.assert_not_called();r.controls.focus.assert_not_called()

    def test_account_changed_before_focus_prevents_focus_or_new_input(self):
        self.account='B'
        with self.assertRaises(Stopped):self.r.recover_transient(Retryable('게임이 전면에 없어'),None)
        self.r.controls.focus.assert_not_called()

    def test_foreground_pause_does_not_steal_focus_from_active_user(self):
        r=self.r;r.controls.foreground.side_effect=[False,True]
        r.controls.desktop_idle_seconds.return_value=1
        self.assertTrue(r.recover_transient(Retryable('게임이 전면에 없어'),None))
        r.controls.focus.assert_not_called()

    def test_idle_desktop_can_restore_only_the_verified_game(self):
        r=self.r;r.controls.foreground.side_effect=[False,True]
        self.assertTrue(r.recover_transient(Retryable('게임이 전면에 없어'),None))
        r.assert_session.assert_called();r.controls.focus.assert_called_once()

    def test_purchase_error_does_not_even_attempt_local_recovery(self):
        r=self.r
        self.assertFalse(r.recover_transient(TransientObservation('UI'),Decision('gear_purchase','Porcelain Dipper')))
        r.controls.release.assert_not_called();r.recovery_wait.assert_not_called()

    def test_main_loop_survives_read_error_and_replans_before_work(self):
        r=self.r;r.cancel=SimpleNamespace(is_set=lambda:False);r.writer=None;r.gear_goals=None;r.wealth_clock=None
        r.quest_refresh=QuestDisplayRefresh()
        from bss_observability import Efficiency,QuestWatchdog
        r.quest_watchdog=QuestWatchdog();r.efficiency=Efficiency(self.data,'A')
        r.state=Mock(side_effect=[TransientObservation('UI'),state(shop=None),Stopped('manual')])
        r.refresh_required_field_retries=Mock();r.walker.field_name=None
        r.planner.choose=Mock(return_value=Decision('wait'));r.repeat_quests=SimpleNamespace(due=lambda *_:None)
        r.mondo_fighter=SimpleNamespace(phase='idle');r.mondo_ready=False
        r.commando=SimpleNamespace(choose=lambda d,*_:d,active=False,record={});r.inventory_scan_at=float('inf')
        r.manual_gear=SimpleNamespace(choose=lambda d,*_:d)
        r.item_actions=SimpleNamespace(choose=lambda d,*_:d)
        r.stop_walking=Mock();r.publish=Mock();r.wait_for_required_field=Mock()
        with patch('bss_macro.STOP',self.data/'STOP'),patch('bss_macro.DATA',self.data),patch('bss_macro.mondo_decision',side_effect=lambda d,*_:d):
            with self.assertRaises(Stopped):r.run()
        r.wait_for_required_field.assert_called_once();r.publish.assert_called_once()
        self.assertEqual(r.recovery_budget.last['phase'],'recovered')
        saved=json.loads((self.data/'status.json').read_text(encoding='utf-8'))
        self.assertFalse(saved['running']);self.assertEqual(saved['stop_reason'],'manual')


if __name__=='__main__':unittest.main()
