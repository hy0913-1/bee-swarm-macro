"""Connection recovery replay; no Roblox launches, network or game inputs."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from urllib.parse import parse_qs,urlsplit

from bss_reconnect import Disconnected,RecoveryBlocked,Reconnector,disconnect_kind,manual_account_conflict,join_uri,run_supervised
from bss_macro import Runner,Stopped
from bss_reader import ObservationError


def config():
    return {'account':'A','private_server_only':True,'private_server_job_id':'11111111-2222-4333-8444-555555555555','auto_reconnect_enabled':True}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.data=Path(self.tmp.name);self.now=0;self.cfg=config()
        self.session={'pid':10,'account':'A','job_id':self.cfg['private_server_job_id']}
        self.launch=Mock();self.probe=Mock(return_value=self.session.copy());self.check=Mock();self.rebind=Mock()
        self.r=Reconnector(self.cfg,self.data,Mock(),self.check,sleep=self.sleep,clock=lambda:self.now,
                           launch=self.launch,probe=self.probe,find=lambda:10,rebind=self.rebind)

    def sleep(self,seconds):self.now+=seconds

    def test_join_has_only_pinned_game_and_private_instance_no_matchmaking_fallback(self):
        # Roblox's documented direct-app syntax puts parameters after //,
        # without a URL question mark.
        query=parse_qs(join_uri(self.cfg).removeprefix('roblox://'))
        self.assertEqual(query,{'placeId':['1537690962'],'gameInstanceId':[self.cfg['private_server_job_id']]})
        for change in ({'private_server_only':False},{'private_server_job_id':''},{'account':''}):
            with self.assertRaises(ValueError):join_uri(dict(self.cfg,**change))

    def test_saved_private_invite_uses_roblox_route_without_public_matchmaking_fallback(self):
        cfg=dict(self.cfg,private_server_url='https://www.roblox.com/share?code='+'a'*32+'&type=Server')
        self.assertEqual(join_uri(cfg),'roblox://navigation/share_links?code='+'a'*32+'&type=Server')
        for link in ('https://wrong.invalid/share?code='+'a'*32+'&type=Server',
                     'https://www.roblox.com/share?code='+'a'*32+'&type=Experience',
                     'https://www.roblox.com/share?code=bad&type=Server'):
            with self.assertRaises(ValueError):join_uri(dict(cfg,private_server_url=link))

    def test_recognizes_network_errors_but_not_kick_ban_or_account_conflict(self):
        for text in ('Disconnected. Error Code: 277','연결이 끊겼습니다. 오류 코드: 279','Lost connection to the game server'):
            self.assertEqual(disconnect_kind(text),'retry')
        for text in ('You were kicked. Error Code: 267','Disconnected. Error Code: 273','Banned','Unknown error'):
            self.assertEqual(disconnect_kind(text),'blocked')

    def test_273_remains_automatic_block_but_explicit_loading_can_wait_for_old_prompt(self):
        self.assertTrue(manual_account_conflict('Error Code: 273'))
        self.assertEqual(disconnect_kind('Error Code: 273'),'blocked')
        self.assertFalse(manual_account_conflict('Error Code: 267'))
        reader=SimpleNamespace(disconnection=lambda:'Error Code: 273',close=Mock())
        with patch('bss_session.read_session',return_value=self.session),patch('bss_reader.Reader',return_value=reader):
            with self.assertRaises(RecoveryBlocked):self.r.read_candidate(10)
            self.r.manual_requested=True
            with self.assertRaises(RuntimeError) as error:self.r.read_candidate(10)
            self.assertNotIsInstance(error.exception,RecoveryBlocked)

    def test_resume_requires_three_stable_verified_sessions(self):
        self.assertEqual(self.r.recover(),10)
        self.launch.assert_called_once_with(join_uri(self.cfg));self.assertEqual(self.probe.call_count,3)
        self.assertEqual(json.loads((self.data/'reconnect.json').read_text(encoding='utf-8'))['phase'],'connected')
        self.rebind.assert_called_once_with(10)

    def test_unstable_loading_resets_stability(self):
        self.probe.side_effect=[self.session,RuntimeError('loading'),self.session,self.session,self.session]
        self.r.recover();self.assertEqual(self.probe.call_count,5)

    def test_wrong_account_or_job_blocks_instead_of_registering_new_server(self):
        for change in ({'account':'B'},{'job_id':'another-server'}):
            self.probe.return_value=dict(self.session,**change)
            with self.assertRaises(RecoveryBlocked):self.r.recover()
            self.assertEqual(self.cfg,config())
        self.assertFalse((self.data/'bss_config.json').exists())
        self.rebind.assert_not_called()

    def test_manual_stop_during_delay_prevents_launch(self):
        def stop():
            if self.now>=1:raise Stopped('F6')
        self.r.check=stop
        with self.assertRaises(Stopped):self.r.recover()
        self.launch.assert_not_called()

    def test_manual_stop_during_connection_verification_prevents_resume(self):
        def stop():
            if self.probe.call_count:raise Stopped('phone stop')
        self.r.check=stop
        with self.assertRaises(Stopped):self.r.recover()
        self.assertEqual(self.probe.call_count,1)

    def test_only_five_retries_even_when_loading_never_finishes(self):
        self.probe.side_effect=RuntimeError('login needed')
        with self.assertRaises(RecoveryBlocked):self.r.recover()
        self.assertEqual(self.launch.call_count,5)
        self.assertEqual(json.loads((self.data/'reconnect.json').read_text(encoding='utf-8'))['phase'],'failed')

    def test_rapid_repeated_disconnects_share_retry_budget(self):
        for _ in range(5):self.r.recover()
        with self.assertRaises(RecoveryBlocked):self.r.recover()
        self.assertEqual(self.launch.call_count,5)

    def test_supervisor_recreates_runner_only_for_connection_loss(self):
        first=SimpleNamespace(run=Mock(side_effect=Disconnected('network')))
        second=SimpleNamespace(run=Mock())
        factory=Mock(side_effect=[first,second]);reconnect=SimpleNamespace(recover=Mock(return_value=20))
        run_supervised(10,self.cfg,self.data,Mock(),factory,self.check,lost=lambda p,e:isinstance(e,Disconnected),reconnector=reconnect,stop_type=Stopped)
        self.assertEqual(factory.call_args_list[1].args[0],20)
        first.run.assert_called_once_with(reconnected=False);second.run.assert_called_once_with(reconnected=True)

    def test_manual_stop_or_programming_error_never_restarts(self):
        for error in (Stopped('manual'),ValueError('bad recipe')):
            reconnect=SimpleNamespace(recover=Mock())
            factory=Mock(return_value=SimpleNamespace(run=Mock(side_effect=error)))
            with self.assertRaises(type(error)):
                run_supervised(10,self.cfg,self.data,Mock(),factory,self.check,lost=lambda p,e:isinstance(e,Stopped),reconnector=reconnect,stop_type=Stopped)
            reconnect.recover.assert_not_called()


class HiveRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.r=Runner.__new__(Runner);self.r.settings=config();self.r.assert_session=Mock()
        self.r.teleport=Mock();self.r.wait=Mock();self.r.tap=Mock();self.r.notify=Mock()
        self.r.reader=SimpleNamespace(own_hive=Mock(),vacant_hives=Mock(return_value=[{'name':'Hive1','position':(1,2,3)}]),
            activation_text=Mock(),player=lambda:1,tree=SimpleNamespace(name=lambda _:self.cfg_account))
        self.cfg_account='A'

    def test_existing_owned_hive_needs_no_claim_input(self):
        self.r.prepare_reconnected_hive();self.r.teleport.assert_not_called();self.r.tap.assert_not_called()

    def test_changed_account_never_claims_hive(self):
        self.cfg_account='B'
        with self.assertRaises(Stopped):self.r.prepare_reconnected_hive()
        self.r.teleport.assert_not_called();self.r.tap.assert_not_called()

    def test_claim_only_after_exact_activation_and_verified_ownership(self):
        self.r.reader.own_hive.side_effect=[ObservationError('먼저 벌집을 선택하세요.'),{'name':'Hive1','bees':25}]
        self.r.reader.activation_text.return_value='[E] Claim Hive'
        self.r.prepare_reconnected_hive();self.r.tap.assert_called_once_with('e')

    def test_other_hive_action_is_never_clicked(self):
        self.r.reader.own_hive.side_effect=ObservationError('먼저 벌집을 선택하세요.')
        self.r.reader.activation_text.return_value='Make Honey'
        with self.assertRaises(ObservationError):self.r.prepare_reconnected_hive()
        self.r.tap.assert_not_called()

    def test_failed_claim_is_bounded_and_never_repeated(self):
        self.r.reader.own_hive.side_effect=ObservationError('먼저 벌집을 선택하세요.')
        self.r.reader.activation_text.return_value='Claim Hive'
        with self.assertRaises(ObservationError):self.r.prepare_reconnected_hive()
        self.r.tap.assert_called_once_with('e');self.assertEqual(self.r.reader.own_hive.call_count,13)


if __name__=='__main__':unittest.main()
