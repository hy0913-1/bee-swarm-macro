"""Power/display transitions and failed process reads without live input."""
import ctypes as C
import itertools
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
import kl_coordinates as coord
from bss_runtime import SystemAwake,interactive_desktop
from bss_input import Controls,DesktopUnavailable,Retryable
from bss_resilience import RecoveryBudget
from bss_progression import Decision
from bss_reader import TransientObservation
from bss_macro import Runner,Stopped
from bss_reconnect import run_supervised
import test_bss_resilience as resilience_tests


class RuntimePolicyTests(unittest.TestCase):
    def test_system_wake_request_allows_display_off_and_restores_previous_state(self):
        api=Mock(return_value=0x80000000);lease=SystemAwake(api=api)
        lease.start();lease.close();lease.close()
        self.assertEqual([c.args[0] for c in api.call_args_list],[0x80000001,0x80000000])

    def test_opt_out_and_failure_never_change_persistent_power_settings(self):
        api=Mock(return_value=0);notice=Mock()
        lease=SystemAwake(False,api=api);lease.start();lease.close();api.assert_not_called()
        lease=SystemAwake(True,notice,api);lease.start();lease.close()
        api.assert_called_once_with(0x80000001);notice.assert_called_once()

    def test_locked_desktop_is_not_switched_or_unlocked(self):
        api=SimpleNamespace(OpenInputDesktop=Mock(return_value=0),CloseDesktop=Mock(),GetUserObjectInformationW=Mock())
        self.assertFalse(interactive_desktop(api));api.CloseDesktop.assert_not_called()

    def test_default_desktop_probe_closes_read_handle(self):
        def read(handle,index,buffer,size,needed):buffer.value='Default';return True
        api=SimpleNamespace(OpenInputDesktop=Mock(return_value=123),CloseDesktop=Mock(),GetUserObjectInformationW=Mock(side_effect=read))
        self.assertTrue(interactive_desktop(api));api.CloseDesktop.assert_called_once_with(123)

    def test_partial_read_reports_counts_and_never_returns_partial_data(self):
        p=coord.Process.__new__(coord.Process);p.handle=123
        def read(handle,address,data,size,count):
            count._obj.value=4;C.set_last_error(299);return False
        p.k=SimpleNamespace(ReadProcessMemory=read)
        with self.assertRaises(coord.MemoryReadError) as error:p.read(0x10000,8)
        self.assertEqual((error.exception.winerror,error.exception.received),(299,4))
        self.assertTrue(error.exception.transient)

    def test_only_known_transient_reads_are_retried_and_writes_offsets_access_denial_are_not(self):
        d=Decision('gather','Field')
        for code in (299,487,998):self.assertEqual(RecoveryBudget().plan(coord.MemoryReadError(code,8,0),d,0).category,'memory')
        for error in (coord.MemoryReadError(5,8,0),coord.MemoryReadError(6,8,0),coord.UnsupportedBuild('build'),
                      coord.CoordinateError('invalid address'),coord.CoordinateError('write failure')):
            self.assertIsNone(RecoveryBudget().plan(error,d,0))

    def test_screen_off_mapping_outside_virtual_desktop_waits_instead_of_clicking(self):
        c=Controls.__new__(Controls)
        c.input_point_snapshot=lambda *_:{'mapped_point':(2000,100)}
        c.u=SimpleNamespace(GetSystemMetrics=lambda i:{76:0,77:0,78:640,79:480}[i])
        self.assertFalse(c.mapping_ready((100,100),(2560,1440)))
        c.u.GetSystemMetrics=lambda i:{76:0,77:0,78:2560,79:1440}[i]
        self.assertTrue(c.mapping_ready((100,100),(2560,1440)))


class RecoveryTransitionTests(unittest.TestCase):
    def setUp(self):resilience_tests.RecoveryIntegrationTests.setUp(self)

    def test_focus_unavailable_longer_than_two_minutes_waits_and_resumes_without_retry_budget(self):
        r=self.r;r.controls.foreground.side_effect=[False,False,True]
        clock=itertools.chain((0,130,260),itertools.repeat(400))
        with patch('bss_macro.time.monotonic',side_effect=lambda:next(clock)):
            self.assertTrue(r.recover_transient(Retryable('게임이 전면에 없어'),None))
        self.assertEqual(r.recovery_budget.total,0);self.assertGreaterEqual(r.recovery_wait.call_count,2)

    def test_lock_wait_sends_no_focus_input_and_stop_still_wins(self):
        r=self.r;r.controls.interactive_desktop=Mock(return_value=False)
        r.check_stop.side_effect=[None,Stopped('phone stop')]
        with self.assertRaises(Stopped):r.recover_transient(DesktopUnavailable('locked'),None)
        r.controls.focus.assert_not_called();r.assert_session.assert_not_called()

    def test_zero_viewport_waits_for_new_dimensions_before_resume(self):
        r=self.r;r.reader.camera=Mock(side_effect=[TransientObservation('zero','display'),{'viewport':(1920,1080)}])
        self.assertTrue(r.recover_transient(TransientObservation('zero','display'),None))
        self.assertEqual(r.reader.camera.call_count,2);r.controls.focus.assert_not_called()

    def test_memory_error_during_rebind_uses_same_bounded_budget(self):
        r=self.r;r.reopen_reader=Mock(side_effect=[coord.MemoryReadError(299,8,0),None])
        self.assertTrue(r.recover_transient(coord.MemoryReadError(299,8,0),Decision('gather','Field')))
        self.assertEqual(r.reopen_reader.call_count,2);self.assertEqual(r.recovery_budget.total,2)

    def test_partial_read_during_display_wait_rebinds_without_any_stale_click(self):
        r=self.r;r.wait_for_desktop=Mock(side_effect=coord.MemoryReadError(299,8,0));r.reopen_reader=Mock()
        self.assertTrue(r.recover_transient(DesktopUnavailable('display transition'),None))
        r.reopen_reader.assert_called_once();r.controls.focus.assert_not_called()

    def test_isolated_memory_races_do_not_consume_the_ui_half_hour_budget(self):
        budget=RecoveryBudget();d=Decision('gather','Field');error=coord.MemoryReadError(299,8,0)
        for at in (0,20,40):self.assertIsNotNone(budget.plan(error,d,at))
        self.assertIsNone(budget.plan(error,d,60))
        self.assertEqual(budget.plan(error,d,180).attempt,1)

    def test_persistent_rebind_failure_exhausts_without_replaying_game_input(self):
        r=self.r;r.reopen_reader=Mock(side_effect=coord.MemoryReadError(299,8,0))
        self.assertFalse(r.recover_transient(coord.MemoryReadError(299,8,0),Decision('gather','Field')))
        self.assertEqual(r.reopen_reader.call_count,3);r.walker.reset.assert_not_called()

    def test_successful_reader_rebind_closes_old_handles_only_after_identity_validation(self):
        r=self.r;r.pid=1;r.writer=SimpleNamespace(__exit__=Mock())
        fresh=SimpleNamespace(assert_place=Mock(),tree=SimpleNamespace(name=lambda _:'A'),player=lambda:2,close=Mock())
        old=r.reader;writer=r.writer
        with patch('bss_macro.Reader',return_value=fresh):r.reopen_reader()
        self.assertIs(r.reader,fresh);old.close.assert_called_once();fresh.close.assert_not_called()
        writer.__exit__.assert_called_once();self.assertIsNone(r.writer)

    def test_reader_rebind_rejects_changed_account_and_closes_only_candidate(self):
        r=self.r;r.pid=1;r.writer=None
        fresh=SimpleNamespace(assert_place=Mock(),tree=SimpleNamespace(name=lambda _:'OTHER'),player=lambda:2,close=Mock())
        old=r.reader
        with patch('bss_macro.Reader',return_value=fresh):
            with self.assertRaises(Stopped):r.reopen_reader()
        self.assertIs(r.reader,old);fresh.close.assert_called_once();old.close.assert_not_called()

    def test_startup_partial_read_retries_with_new_runner_but_not_access_denial(self):
        good=SimpleNamespace(run=Mock());reconnect=SimpleNamespace(wait=Mock())
        make=Mock(side_effect=[coord.MemoryReadError(299,8,0),good]);lost=Mock(return_value=False)
        run_supervised(1,{'auto_recover_enabled':True},'.',Mock(),make,Mock(),reconnector=reconnect,lost=lost)
        self.assertEqual(make.call_count,2);reconnect.wait.assert_called_once_with(1);good.run.assert_called_once()
        with self.assertRaises(coord.MemoryReadError):
            run_supervised(1,{'auto_recover_enabled':True},'.',Mock(),Mock(side_effect=coord.MemoryReadError(5,8,0)),Mock(),reconnector=reconnect,lost=lost)


if __name__=='__main__':unittest.main()
