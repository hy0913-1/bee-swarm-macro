"""Local HTTP/security and dialogue-hover regressions; no game inputs."""
import json
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen,Request
from urllib.error import HTTPError

import bss_phone as phone
from bss_macro import Runner
from bss_reader import ObservationError


class PhoneHTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = phone.make_server()
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.origin = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()

    def test_token_is_required_and_server_only_binds_loopback(self):
        self.assertEqual(self.server.server_address[0],'127.0.0.1')
        with self.assertRaises(HTTPError) as error:
            urlopen(self.origin+'/view')
        self.assertEqual(error.exception.code,404)
        error.exception.close()

    def test_phone_page_reuses_frame_loop_without_control_endpoints(self):
        with urlopen(self.origin+self.server.access_path+'/view') as response:
            body = response.read().decode()
            self.assertIn('벌떼',body)
            self.assertIn('/frame.jpg',body)
            self.assertEqual(response.headers['Referrer-Policy'],'no-referrer')
        with self.assertRaises(HTTPError) as error:
            urlopen(self.origin+self.server.access_path+'/start')
        error.exception.close()

    def test_no_post_control_route(self):
        request = Request(self.origin+self.server.access_path,data=b'{}',method='POST')
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code,404)
        error.exception.close()

    def test_changed_account_never_returns_cached_frame(self):
        with patch('bss_phone.selection',side_effect=phone.CaptureUnavailable('계정 변경')):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.origin+self.server.access_path+'/frame.jpg')
        self.assertEqual(error.exception.code,503)
        error.exception.close()

    def test_identity_is_rechecked_after_capture(self):
        first = dict(pid=1,created=2,account='A')
        other = dict(pid=1,created=3,account='B')
        class FakeCapture:
            def __init__(self,**kwargs):pass
            def get(self):return b'PRIVATE-IMAGE',100
        with patch('bss_phone.selection',side_effect=[first,other]),patch('bss_phone.ScreenCache',FakeCapture):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.origin+self.server.access_path+'/frame.jpg')
            self.assertNotIn(b'PRIVATE-IMAGE',error.exception.read())
            error.exception.close()

    def test_account_text_is_escaped(self):
        html = phone.dashboard({'account':'<script>bad()</script>','stale':True},'/abc').decode()
        self.assertNotIn('<script>bad()',html)
        self.assertIn('&lt;script&gt;',html)


class HoverClickTests(unittest.TestCase):
    def runner(self):
        r = Runner.__new__(Runner)
        r.check = lambda:None
        r.settings = {}
        r.wait = lambda *args:None
        self.shifted,self.hidden = False,False
        self.aims,self.clicks = [],[]
        def button(*path):
            if self.hidden:return None
            x = 140 if self.shifted else 100
            return dict(path=list(path),point=[x+50,225],viewport=[1920,1080],rect=[x,200,100,50])
        class Reader:pass
        r.reader = Reader()
        r.reader.button = button
        class Controls:pass
        r.controls = Controls()
        def aim(point,viewport):
            self.aims.append(point)
            self.shifted = True
        def click(point,viewport,valid):
            self.assertTrue(valid())
            self.clicks.append(point)
            return True
        r.controls.aim,r.controls.click = aim,click
        return r,button('NPC','ButtonOverlay')

    def test_hover_is_inside_button_then_click_uses_updated_layout(self):
        r,button = self.runner()
        r.click(button)
        self.assertTrue(100 < self.aims[0][0] < 200)
        self.assertTrue(200 < self.aims[0][1] < 250)
        self.assertEqual(self.clicks,[[190,225]])

    def test_disappeared_button_after_hover_is_never_clicked(self):
        r,button = self.runner()
        def disappear(*args):self.hidden=True
        r.controls.aim = disappear
        with self.assertRaises(ObservationError):
            r.click(button)
        self.assertFalse(self.clicks)


if __name__ == '__main__':
    unittest.main()
