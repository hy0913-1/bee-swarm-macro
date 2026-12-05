import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bss_compat import text_offset
from bss_pc_setup import save_input_settings,enable_recovery
from package_bss_friend import friend_config,update_archive
import zipfile
from kl_ui import client_to_screen, normalized_mouse
import kl_compat_updates as compat


class PortableSharingTests(unittest.TestCase):
    def test_update_zip_contains_code_but_preserves_local_configuration_license_and_pending_payment(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'new';source.mkdir()
            for name in ('bss_macro.py','bss_config.json','bss_ui_profiles.json','license.json','license.key'):
                (source/name).write_text('NEW',encoding='utf-8')
            (source/'artifacts').mkdir();(source/'artifacts'/'purchase.json').write_text('NEW',encoding='utf-8')
            target=Path(tmp)/'old';target.mkdir()
            for name in ('bss_config.json','bss_ui_profiles.json','license.json','license.key'):
                (target/name).write_text('OLD',encoding='utf-8')
            (target/'artifacts').mkdir();(target/'artifacts'/'purchase.json').write_text('PENDING',encoding='utf-8')
            archive=update_archive(source)
            with zipfile.ZipFile(archive) as z:z.extractall(target)
            self.assertEqual((target/'bss_macro.py').read_text(),'NEW')
            for name in ('bss_config.json','bss_ui_profiles.json','license.json','license.key'):
                self.assertEqual((target/name).read_text(),'OLD')
            self.assertEqual((target/'artifacts'/'purchase.json').read_text(),'PENDING')

    def test_recovery_upgrade_backs_up_config_and_preserves_all_other_values(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'bss_config.json'
            original={'account':'friend','private_server_job_id':'private-job','license_key':'private-license',
                      'auto_buy':False,'ui_click_delay_ms':99,'custom_setting':17}
            p.write_text(json.dumps(original),encoding='utf-8')
            backup=enable_recovery(p)
            self.assertEqual(json.loads(backup.read_text(encoding='utf-8')),original)
            updated=json.loads(p.read_text(encoding='utf-8'))
            for key,value in original.items():self.assertEqual(updated[key],value)
            self.assertTrue(updated['auto_recover_enabled']);self.assertTrue(updated['prevent_system_sleep'])

    def test_owner_identity_links_session_and_extra_secrets_are_excluded(self):
        cfg=friend_config(dict(account='PRIVATE-OWNER',private_server_url='SECRET-LINK',
                               private_server_job_id='SECRET-JOB',phone_url='SECRET-PHONE',
                               license_key='SECRET-LICENSE',custom_token='SECRET-TOKEN',
                               purchase_goals=[{'enabled':True}],full_ratio=.95))
        self.assertEqual(cfg['account'],'')
        self.assertTrue(cfg['private_server_only'])
        self.assertFalse(cfg['auto_buy'])
        self.assertEqual(cfg['purchase_goals'],[])
        self.assertNotIn('SECRET',json.dumps(cfg))
        self.assertNotIn('PRIVATE-OWNER',json.dumps(cfg))

    def test_portable_profile_loads_without_owner_appdata_cache_or_remote_fetch(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(compat,'LOCAL',Path(folder)),patch.object(compat,'download',side_effect=AssertionError('network not allowed')):
            p=compat.load_profile('version-2c6fd5e09aaf4cfa',fetch=False)
            self.assertEqual(p['build'],'version-2c6fd5e09aaf4cfa')
            self.assertIn('PlaceId',p['leveling']['DataModel'])

    def test_exact_ui_build_is_editable_but_unknown_or_invalid_values_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'ui.json'
            p.write_text(json.dumps({'schema':1,'builds':{'version-new':{'TextButton':1234}}}),encoding='utf-8')
            self.assertEqual(text_offset('version-new','TextButton',path=p),1234)
            with self.assertRaises(ValueError):text_offset('other','TextButton',path=p)
            p.write_text(json.dumps({'schema':1,'builds':{'version-new':{'TextButton':True}}}),encoding='utf-8')
            with self.assertRaises(ValueError):text_offset('version-new','TextButton',path=p)

    def test_input_settings_save_preserves_session_and_purchase_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'config.json';original={'account':'friend','private_server_job_id':'job','auto_buy':False}
            p.write_text(json.dumps(original),encoding='utf-8')
            save_input_settings(dict(ui_click_delay_ms='100',npc_hover_delay_ms='90',gather_click_interval='.4'),p)
            saved=json.loads(p.read_text(encoding='utf-8'))
            for key,value in original.items():self.assertEqual(saved[key],value)
            before=p.read_bytes()
            with self.assertRaises(ValueError):save_input_settings(dict(ui_click_delay_ms='0',npc_hover_delay_ms='90',gather_click_interval='.4'),p)
            self.assertEqual(p.read_bytes(),before)


class DisplayMappingTests(unittest.TestCase):
    def test_center_mapping_at_common_resolutions_and_scales_with_window_offset(self):
        for resolution in [(1280,720),(1366,768),(1920,1080),(2560,1440),(3840,2160)]:
            for scale in (1,1.25,1.5,2):
                with self.subTest(resolution=resolution,scale=scale):
                    width,height=resolution
                    viewport=(width/scale,height/scale)
                    point=(viewport[0]/2,viewport[1]/2)
                    mapped=client_to_screen(point,viewport,(91,43),(width,height))
                    self.assertEqual(mapped,(91+width/2,43+height/2))

    def test_secondary_monitor_with_negative_origin_is_not_clamped_to_primary(self):
        mapped=client_to_screen((480,270),(960,540),(-1920,0),(1920,1080))
        self.assertEqual(mapped,(-960,540))
        mx,my=normalized_mouse(mapped,(-1920,0,3840,1080))
        self.assertLess(mx,32768)
        self.assertGreater(my,32700)

    def test_point_outside_observed_viewport_is_rejected(self):
        with self.assertRaises(ValueError):client_to_screen((1920,50),(1920,1080),(0,0),(1920,1080))


if __name__=='__main__':unittest.main()
