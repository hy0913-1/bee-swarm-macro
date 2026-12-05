import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from urllib.request import Request,urlopen
from urllib.error import HTTPError

import bss_phone as phone
from bss_remote import RemoteControl,RemoteUnavailable
from bss_macro import Runner,Stopped


class RemoteControlTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.cfg={'account':'A','private_server_job_id':'11111111-2222-4333-8444-555555555555','private_server_only':True}
        self.write_config()
        self.selected={'pid':12,'account':'A','created':34}
        self.selection=Mock(return_value=dict(self.selected))
        self.session=Mock(return_value={'pid':12,'account':'A','job_id':self.cfg['private_server_job_id']})
        self.running=Mock(return_value=False)
        self.child=SimpleNamespace(poll=Mock(return_value=None))
        self.spawn=Mock(return_value=self.child)
        self.probe=Mock(return_value={'state':'connected','reason':'connected','retryable':True})
        self.control=RemoteControl(self.selection,self.root,self.running,self.spawn,self.session,
                                   stored_selection=lambda:self.selected,connection_probe=self.probe)

    def write_config(self):
        (self.root/'bss_config.json').write_text(json.dumps(self.cfg),encoding='utf-8')

    def test_start_is_fixed_command_and_does_not_change_configuration(self):
        before=(self.root/'bss_config.json').read_bytes()
        self.control.action('start')
        argv=self.spawn.call_args.args[0]
        self.assertEqual(argv[-4:],['--run','--respect-stop-file','--pid','12'])
        self.assertEqual(argv[4],str(self.root/'bss_macro.py'))
        self.assertNotIn('shell',self.spawn.call_args.kwargs)
        self.assertEqual((self.root/'bss_config.json').read_bytes(),before)

    def test_wrong_account_or_private_job_never_starts_or_clears_stop(self):
        for change in ({'account':'other'},{'private_server_job_id':'other-job'}):
            with self.subTest(change=change):
                self.cfg.update(change);self.write_config()
                self.control.stop_file.parent.mkdir(parents=True,exist_ok=True);self.control.stop_file.touch()
                with self.assertRaises(RemoteUnavailable):self.control.action('start')
                self.spawn.assert_not_called();self.assertTrue(self.control.stop_file.exists())

    def test_changed_process_identity_is_rejected_before_spawn(self):
        self.selection.side_effect=[self.selected,dict(self.selected,created=999)]
        with self.assertRaises(RemoteUnavailable):self.control.action('start')
        self.spawn.assert_not_called()

    def test_repeated_start_does_not_launch_duplicate_worker(self):
        self.control.action('start');self.control.action('start')
        self.spawn.assert_called_once()

    def test_simultaneous_start_requests_still_spawn_one_worker(self):
        threads=[threading.Thread(target=self.control.action,args=('start',)) for _ in range(8)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.spawn.assert_called_once()

    def test_stop_during_pending_start_is_kept_and_restarting_is_blocked_until_exit(self):
        self.control.action('start');self.control.action('stop')
        self.assertTrue(self.control.stop_file.exists())
        self.assertTrue(self.control.status()['stopping'])
        with self.assertRaises(RemoteUnavailable):self.control.action('start')
        self.assertTrue(self.control.stop_file.exists())
        self.child.poll.return_value=0
        self.control.action('start')
        self.assertFalse(self.control.stop_file.exists())
        self.assertEqual(self.spawn.call_count,2)

    def test_emergency_stop_works_when_roblox_is_no_longer_available(self):
        self.selection.side_effect=RuntimeError('game closed')
        self.control.action('stop')
        self.assertTrue(self.control.stop_file.exists())
        self.spawn.assert_not_called()

    def test_only_start_stop_are_supported(self):
        for action in ('exec','restart','register','join'):
            with self.assertRaises(ValueError):self.control.action(action)
        self.spawn.assert_not_called()

    def test_preexisting_stop_prevents_worker_focus_and_input(self):
        r=Runner.__new__(Runner);r.cancel=SimpleNamespace(is_set=lambda:False)
        r.controls=SimpleNamespace(focus=Mock(),release=Mock());r.reader=SimpleNamespace(close=Mock());r.writer=None
        with patch('bss_macro.STOP',SimpleNamespace(exists=lambda:True)),patch('bss_macro.DATA',self.root),patch('bss_macro.write_text'):
            with self.assertRaises(Stopped):r.run()
        r.controls.focus.assert_not_called()


class RemoteHTTPTests(unittest.TestCase):
    def setUp(self):
        self.server=phone.make_server()
        self.server.control=SimpleNamespace(action=Mock(return_value={'ok':True,'message':'accepted'}),
            status=Mock(return_value={'account':'A','running':False,'can_start':True}))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.origin=f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()

    def post(self,body=b'{"action":"start"}',path=None,**headers):
        values={'Content-Type':'application/json','Origin':self.origin,'X-BSS-CSRF':self.server.csrf}
        values.update(headers)
        request=Request(self.origin+(path or self.server.control_path+'/action'),data=body,headers=values,method='POST')
        return urlopen(request,timeout=3)

    def reject(self,status,**args):
        with self.assertRaises(HTTPError) as error:self.post(**args)
        self.assertEqual(error.exception.code,status);error.exception.close()
        self.server.control.action.assert_not_called()

    def test_start_and_stop_work_only_through_separate_control_capability(self):
        for action in ('start','stop'):
            with self.post(json.dumps({'action':action}).encode()) as response:
                self.assertTrue(json.load(response)['ok'])
            self.server.control.action.assert_called_with(action)

    def test_reconnect_uses_same_origin_and_csrf_protected_fixed_action(self):
        with self.post(b'{"action":"reconnect"}') as response:self.assertTrue(json.load(response)['ok'])
        self.server.control.action.assert_called_once_with('reconnect')

    def test_equipment_has_typed_payload_and_uses_same_control_capability(self):
        self.server.control.equipment=Mock(return_value={'ok':True})
        body=b'{"action":"equipment","item":"Honeycomb Belt","quote":"checked"}'
        with self.post(body) as response:self.assertTrue(json.load(response)['ok'])
        self.server.control.equipment.assert_called_once_with('Honeycomb Belt','checked')
        self.server.control.action.assert_not_called()
        self.server.control.equipment.reset_mock()
        self.reject(404,path=self.server.access_path+'/action',body=body)
        self.reject(403,Origin='https://wrong.invalid',body=body)
        self.reject(400,body=b'{"action":"equipment","item":{},"quote":"checked"}')
        self.reject(400,body=b'{"action":"equipment","item":"Honeycomb Belt","quote":"checked","price":1}')
        self.server.control.equipment.assert_not_called()

    def test_item_operation_cannot_override_price_quantity_or_game_identity(self):
        self.server.control.items=Mock(return_value={'ok':True})
        body={'action':'items','operation':'buy','item':'Basic Egg','target':None}
        with self.post(json.dumps(body).encode()) as response:self.assertTrue(json.load(response)['ok'])
        self.server.control.items.assert_called_once_with('buy','Basic Egg',None)
        self.server.control.items.reset_mock()
        self.reject(404,path=self.server.access_path+'/action',body=json.dumps(body).encode())
        self.reject(403,body=json.dumps(body).encode(),**{'X-BSS-CSRF':''})
        for extra in ({'price':1},{'quantity':999},{'pid':1},{'command':'x'}):
            self.reject(400,body=json.dumps(dict(body,**extra)).encode())
        self.reject(400,body=json.dumps(dict(body,operation='exec')).encode())
        self.reject(400,body=json.dumps(dict(body,target={'key':'C1','id':True,'type':'Empty','locked':False,'gifted':False})).encode())
        self.server.control.items.assert_not_called()

    def test_view_only_capability_cannot_reconnect(self):
        self.reject(404,path=self.server.access_path+'/action',body=b'{"action":"reconnect"}')

    def test_view_only_url_cannot_post_actions_or_discover_control_token(self):
        self.reject(404,path=self.server.access_path+'/action')
        with urlopen(self.origin+self.server.access_path+'/view') as response:
            page=response.read().decode()
            self.assertNotIn(self.server.control_path,page);self.assertNotIn(self.server.csrf,page)

    def test_invalid_origin_host_and_csrf_are_rejected(self):
        self.reject(403,Origin='https://wrong.invalid')
        self.reject(403,Host='wrong.invalid')
        self.reject(403,**{'X-BSS-CSRF':''})

    def test_wrong_content_type_oversize_invalid_json_and_extra_arguments_are_rejected(self):
        self.reject(415,**{'Content-Type':'text/plain'})
        self.reject(413,body=b'x'*1025)
        self.reject(400,body=b'not-json')
        self.reject(400,body=b'{"action":"start","pid":123}')
        self.reject(400,body=b'{"action":"exec"}')

    def test_control_page_contains_mobile_ui_and_only_control_page_has_csrf(self):
        with urlopen(self.origin+self.server.control_path) as response:
            page=response.read().decode()
            self.assertIn('매크로 시작',page);self.assertIn('매크로 중지',page)
            self.assertIn(self.server.csrf,page)
            self.assertNotIn('__CONTROL_BASE__',page);self.assertNotIn('__VIEW_BASE__',page)
            self.assertIn('no-referrer',response.headers['Referrer-Policy'])

    def test_status_route_does_not_trigger_actions(self):
        with patch('bss_phone.status_data',return_value={'account':'A','stale':True}):
            with urlopen(self.origin+self.server.control_path+'/status') as response:
                self.assertEqual(json.load(response)['control']['account'],'A')
        self.server.control.action.assert_not_called()

    def test_browser_get_requests_never_start_or_stop(self):
        with self.assertRaises(HTTPError) as error:urlopen(self.origin+self.server.control_path+'/start')
        self.assertEqual(error.exception.code,404);error.exception.close()
        self.server.control.action.assert_not_called()

    def test_changed_private_session_returns_conflict(self):
        self.server.control.action.side_effect=RemoteUnavailable('private server changed')
        with self.assertRaises(HTTPError) as error:self.post()
        self.assertEqual(error.exception.code,409);error.exception.close()


if __name__=='__main__':unittest.main()
