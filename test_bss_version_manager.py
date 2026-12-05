import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bss_version_manager as manager
import bss_compat
import kl_compat_updates as compat
import kl_coordinates as coord

BUILD='version-0123456789abcdef'


def example():
    data=manager.read_json(manager.REFERENCE)
    data['build']=BUILD
    data['ui']={'TextLabel':2608,'TextButton':3248,'TextBox':2600}
    return data


class VersionManagerTests(unittest.TestCase):
    def test_unknown_build_metadata_does_not_load_offsets_or_open_reader(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(coord,'find_pid',return_value=123),\
                patch.object(coord,'process_build',return_value=BUILD),\
                patch.object(coord,'load_build_offsets',side_effect=AssertionError('no memory layout reads')):
            result=manager.status(Path(tmp))
            self.assertEqual(result['build'],BUILD)
            self.assertFalse(result['profile_present'])
            self.assertFalse(result['input_sent']);self.assertFalse(result['memory_written'])

    def test_closed_or_ambiguous_game_is_reported_without_guessing_a_build(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(coord,'find_pid',side_effect=ValueError('Roblox 2개')):
            self.assertIsNone(manager.status(Path(tmp))['build'])

    def test_template_is_empty_and_cannot_be_installed(self):
        data=manager.make_template(BUILD)
        for section in ('coordinates','leveling'):
            self.assertTrue(all(v is None for group in data[section].values() for v in group.values()))
        with self.assertRaises(ValueError):manager.validate_bundle(data,BUILD)

    def test_reject_bad_build_missing_fields_booleans_and_incompatible_physics(self):
        variants=[]
        data=example();data['build']='version-ffffffffffffffff';variants.append(data)
        data=example();del data['coordinates']['Primitive']['SimBody'];variants.append(data)
        data=example();data['leveling']['DataModel']['PlaceId']=True;variants.append(data)
        data=example();data['coordinates']['Primitive']['Rotation']+=1;variants.append(data)
        data=example();data['ui']['TextButton']='3248';variants.append(data)
        data=example();data['ui']['TextLabel']+=1;variants.append(data)
        data=example();data['coordinates']['Unexpected']=[];variants.append(data)
        for data in variants:
            with self.subTest(data=data),self.assertRaises(ValueError):manager.validate_bundle(data,BUILD)
        for bad in ('../version-0123456789abcdef','VERSION-0123456789abcdef','version-abcd',None):
            with self.assertRaises(ValueError):manager.make_template(bad)

    def test_duplicate_json_keys_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'x.json';source.write_text('{"build":"a","build":"b"}')
            with self.assertRaises(ValueError):manager.read_json(source)

    def test_install_preserves_settings_license_ui_and_records_and_backs_up_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'new.json';source.write_text(json.dumps(example()),encoding='utf-8')
            for name in ('bss_config.json','license.key','artifacts/bss/purchase.json'):
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'UNCHANGED')
            (root/'bss_ui_profiles.json').write_text('{"schema":1,"builds":{}}')
            previous=(root/'bss_ui_profiles.json').read_bytes()
            target=root/'compat_profiles'/(BUILD+'.json');target.parent.mkdir();target.write_bytes(b'OLD PROFILE')
            result=manager.install_file(source,BUILD,root)
            self.assertEqual(Path(result['backup']).read_bytes(),b'OLD PROFILE')
            self.assertEqual(json.loads(target.read_text(encoding='utf-8')),example())
            for name in ('bss_config.json','license.key','artifacts/bss/purchase.json'):
                self.assertEqual((root/name).read_bytes(),b'UNCHANGED')
            self.assertEqual((root/'bss_ui_profiles.json').read_bytes(),previous)
            self.assertFalse(manager.install_file(source,BUILD,root)['changed'])

    def test_invalid_bundle_or_ui_conflict_leaves_all_files_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'new.json';source.write_text(json.dumps(example()))
            ui=root/'bss_ui_profiles.json'
            ui.write_text(json.dumps({'schema':1,'builds':{BUILD:{'TextButton':111}}}))
            with self.assertRaisesRegex(ValueError,'충돌'):manager.install_file(source,BUILD,root)
            self.assertFalse((root/'compat_profiles').exists())
            self.assertEqual(json.loads(ui.read_text())['builds'][BUILD]['TextButton'],111)

    def test_imported_ui_reaches_runtime_without_replacing_overrides_or_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'compat_profiles').mkdir()
            (root/'compat_profiles'/(BUILD+'.json')).write_text(json.dumps(example()))
            (root/'kl_offsets_4ea8e85481e34f46.json').write_bytes((manager.ROOT/'kl_offsets_4ea8e85481e34f46.json').read_bytes())
            ui=root/'bss_ui_profiles.json';ui.write_text('{"schema":1,"builds":{}}')
            with patch.object(compat,'ROOT',root),patch.object(compat,'LOCAL',root/'no-cache'),\
                    patch.object(compat,'download',side_effect=AssertionError('network forbidden')):
                self.assertEqual(bss_compat.text_offset(BUILD,'TextButton',path=ui),3248)
                ui.write_text(json.dumps({'schema':1,'builds':{BUILD:{'TextButton':222}}}))
                self.assertEqual(bss_compat.text_offset(BUILD,'TextButton',path=ui),222)
                with self.assertRaises(ValueError):bss_compat.text_offset('version-ffffffffffffffff','TextButton',path=ui)


if __name__=='__main__':unittest.main()
