"""Phone reconnection and durable event timelines with fake processes only."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from bss_connection import ConnectionHistory
from bss_macro import Runner,Stopped
from bss_reconnect import ReconnectRequested,run_supervised
from bss_remote import RemoteUnavailable
import test_bss_remote as remote_tests


class ConnectionHistoryTests(unittest.TestCase):
    def test_repeated_poll_deduplicates_but_a_later_outage_is_a_new_event(self):
        with tempfile.TemporaryDirectory() as folder:
            now=[1000];h=ConnectionHistory(folder,'A',clock=lambda:now[0])
            h.add('disconnected','idle',source='connection',state='disconnected')
            now[0]=1001;h.add('disconnected','idle',source='connection',state='disconnected')
            self.assertEqual(len(h.recent()),1)
            now[0]=1100;h.add('connected','online',source='connection',state='connected')
            now[0]=1200;h.add('disconnected','network',source='connection',state='disconnected')
            self.assertEqual([e['at'] for e in h.recent()],[1200,1100,1000])
            self.assertFalse(ConnectionHistory(folder,'B').recent())

    def test_phone_and_worker_concurrent_writers_keep_all_events(self):
        with tempfile.TemporaryDirectory() as folder:
            h=ConnectionHistory(folder,'A');h.recent()
            threads=[threading.Thread(target=lambda n=n:ConnectionHistory(folder,'A').add('reconnect_attempt',str(n))) for n in range(8)]
            for t in threads:t.start()
            for t in threads:t.join()
            self.assertEqual({e['reason'] for e in h.recent()},set(map(str,range(8))))


class PhoneReconnectTests(unittest.TestCase):
    def setUp(self):remote_tests.RemoteControlTests.setUp(self)
    def write_config(self):remote_tests.RemoteControlTests.write_config(self)

    def test_closed_game_can_launch_fixed_reconnect_worker_without_guessing_a_pid(self):
        self.selection.side_effect=RuntimeError('game closed')
        self.probe.return_value={'state':'closed','reason':'process ended','retryable':True}
        self.control.action('reconnect')
        args=self.spawn.call_args.args[0]
        self.assertEqual(args[-2:],['--reconnect','--respect-stop-file'])
        self.assertNotIn('--pid',args);self.assertNotIn('shell',self.spawn.call_args.kwargs)

    def test_running_macro_receives_one_request_and_stop_cancels_it(self):
        self.running.return_value=True
        self.control.action('reconnect');self.control.action('reconnect')
        request=json.loads(self.control.request_file.read_text())
        self.assertEqual(request['account'],'A');self.assertEqual(request['job_id'],self.cfg['private_server_job_id'])
        self.spawn.assert_not_called()
        self.control.action('stop')
        self.assertFalse(self.control.request_file.exists());self.assertTrue(self.control.stop_file.exists())

    def test_wrong_live_account_or_private_server_never_reconnects(self):
        for change in ({'account':'OTHER'},{'job_id':'other-server'}):
            self.session.return_value.update(change)
            with self.assertRaises(RemoteUnavailable):self.control.action('reconnect')
        self.spawn.assert_not_called()

    def test_unknown_read_error_does_not_fabricate_a_disconnect_or_enable_reconnect(self):
        self.probe.return_value={'state':'unknown','reason':'unreadable','retryable':False}
        s=self.control.status()
        self.assertFalse(s['connection']['can_reconnect']);self.assertIsNone(s['connection']['last_disconnect_at'])

    def test_273_allows_only_explicit_phone_reconnect(self):
        self.probe.return_value={'state':'disconnected','reason':'Error Code: 273','retryable':False,
                                'manual_retryable':True,'account_conflict':True,'account':'A','job_id':self.cfg['private_server_job_id']}
        self.assertTrue(self.control.status()['connection']['can_reconnect'])
        self.control.action('reconnect')
        self.assertIn('--reconnect',self.spawn.call_args.args[0])

    def test_manual_273_never_bypasses_an_account_or_server_mismatch(self):
        self.probe.return_value={'state':'disconnected','reason':'Error Code: 273','manual_retryable':True,'account':'OTHER'}
        with self.assertRaises(RemoteUnavailable):self.control.action('reconnect')
        self.spawn.assert_not_called()

    def test_kick_ban_and_unknown_errors_do_not_become_manual_retryable(self):
        for reason in ('Error Code: 267','Banned','unknown'):
            self.probe.return_value={'state':'disconnected','reason':reason,'retryable':False}
            with self.assertRaises(RemoteUnavailable):self.control.action('reconnect')
        self.spawn.assert_not_called()

    def test_history_survives_new_phone_controller_and_repeated_poll(self):
        self.probe.return_value={'state':'disconnected','reason':'idle 20 minutes (278)','retryable':True}
        first=self.control.status()['connection'];second=self.control.status()['connection']
        self.assertEqual(first['last_disconnect_at'],second['last_disconnect_at'])
        self.assertEqual(len(second['history']),1)
        self.assertFalse(self.control.status()['can_start']);self.assertTrue(second['can_reconnect'])

    def test_background_monitor_observes_loss_without_a_phone_page_or_game_actions(self):
        from bss_phone import monitor_connection
        self.probe.return_value={'state':'disconnected','reason':'idle','retryable':True}
        stop=SimpleNamespace(is_set=Mock(side_effect=[False,False,True]),wait=Mock())
        monitor_connection(self.control,stop,interval=5)
        history=ConnectionHistory(self.control.stop_file.parent,'A').recent()
        self.assertEqual(len(history),1);self.assertEqual(history[0]['kind'],'disconnected')
        self.spawn.assert_not_called()

    def test_last_macro_failure_time_and_reason_are_visible_even_when_old(self):
        data=self.root/'artifacts'/'bss';data.mkdir(parents=True)
        (data/'status.json').write_text(json.dumps({'account':'A','running':False,'observed_at':1000,'stop_reason':'purchase check failed'}))
        s=self.control.status()['connection']
        self.assertEqual(s['last_stop_at'],1000);self.assertEqual(s['last_stop_reason'],'purchase check failed')

    def test_reconnect_during_pending_stop_never_clears_new_stop(self):
        self.running.return_value=True;self.control.action('stop')
        with self.assertRaises(RemoteUnavailable):self.control.action('reconnect')
        self.assertTrue(self.control.stop_file.exists());self.spawn.assert_not_called()


class WorkerReconnectTests(unittest.TestCase):
    def test_running_worker_consumes_only_matching_fresh_request_and_stop_wins(self):
        with tempfile.TemporaryDirectory() as folder:
            data=Path(folder);request=data/'RECONNECT_REQUEST.json'
            r=Runner.__new__(Runner);r.settings={'account':'A','private_server_job_id':'job'}
            r.cancel=SimpleNamespace(is_set=lambda:False,set=Mock())
            r.controls=SimpleNamespace(u=SimpleNamespace(GetAsyncKeyState=lambda _:0))
            with patch('bss_macro.DATA',data),patch('bss_macro.STOP',data/'STOP'),patch('bss_macro.time.time',return_value=1000):
                request.write_text(json.dumps({'account':'OTHER','job_id':'job','at':1000}));r.check_stop()
                r.phone_reconnect_check_at=0
                request.write_text(json.dumps({'account':'A','job_id':'job','at':1000}))
                with self.assertRaises(ReconnectRequested):r.check_stop()
                r.phone_reconnect_check_at=0;request.write_text('{}');(data/'STOP').touch()
                with self.assertRaises(Stopped):r.check_stop()

    def test_explicit_phone_request_works_when_automatic_reconnect_is_disabled(self):
        with tempfile.TemporaryDirectory() as folder:
            first=SimpleNamespace(run=Mock(side_effect=ReconnectRequested('phone request')))
            good=SimpleNamespace(run=Mock());factory=Mock(side_effect=[first,good])
            reconnect=SimpleNamespace(recover=Mock(return_value=22))
            run_supervised(11,{'account':'A','auto_reconnect_enabled':False},folder,Mock(),factory,Mock(),
                           lost=Mock(return_value=False),reconnector=reconnect,stop_type=Stopped)
            reconnect.recover.assert_called_once();good.run.assert_called_once_with(reconnected=True)

    def test_closed_game_reconnects_before_constructing_any_reader_or_sending_input(self):
        with tempfile.TemporaryDirectory() as folder:
            good=SimpleNamespace(run=Mock());factory=Mock(return_value=good)
            reconnect=SimpleNamespace(recover=Mock(return_value=22))
            run_supervised(None,{'account':'A'},folder,Mock(),factory,Mock(),reconnector=reconnect,force_reconnect=True)
            self.assertEqual(factory.call_args.args[0],22);good.run.assert_called_once_with(reconnected=True)


if __name__=='__main__':unittest.main()
