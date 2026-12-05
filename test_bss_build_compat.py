"""Real profile validation and fake-memory regressions; never opens Roblox."""
import copy
import ctypes
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock,patch

import bss_version_manager as manager
import kl_compat_updates as compat
import kl_coordinates as coord
from kl_combat import IDENTITY

BUILD='version-a6be0dc9d0dd480e'


def profile():
    return json.loads((Path(__file__).parent/'compat_profiles'/(BUILD+'.json')).read_text(encoding='utf-8'))


class CurrentBuildCompatibilityTests(unittest.TestCase):
    def test_profile_passes_and_reports_validation_limits(self):
        data=manager.validate_bundle(profile(),BUILD)
        self.assertEqual(data['coordinates']['FakeDataModel']['Pointer'],150501000)
        self.assertEqual(data['coordinates']['Player']['ModelInstance'],704)
        self.assertEqual(data['coordinates']['Model']['PrimaryPart'],584)
        self.assertEqual(data['leveling']['GuiObject']['Visible'],837)
        self.assertTrue(data['verification']['engine_and_ui_read_checked'])
        self.assertFalse(data['verification']['bss_end_to_end_checked'])
        self.assertFalse(data['verification']['movement_write_checked'])

    def test_physics_layout_is_bound_to_the_exact_build(self):
        data=profile()
        data['build']='version-0123456789abcdef'
        with self.assertRaises(compat.UpdateError):compat.validate_profile(data,data['build'])
        data=profile();data['coordinates']['PhysicsState']={'Pose0':116,'Pose1':188,'Pose2':260}
        with self.assertRaises(compat.UpdateError):compat.validate_profile(data,BUILD)
        self.assertEqual(compat.physics_state_offsets(coord.BUILD),(116,188,260))

    def make_fake(self):
        process=object.__new__(coord.Process)
        process.writable,process.handle,process.build,process.k=True,1,BUILD,Mock()
        root,body=0x50000,0x90000
        pv=(*IDENTITY,10.,20.,30.,1.,-2.,3.,0.,0.,0.)
        physical=(*IDENTITY,11.,19.5,32.,1.,-2.,3.,0.,0.,0.)
        memory={root+176:struct.pack('<36f',*(pv*2)),body+124:struct.pack('<54f',*(physical*3))}
        process.ptr=Mock(return_value=body)
        process.read=Mock(side_effect=lambda address,size:memory[address][:size])
        writes=[]
        def fake_write(handle,address,data,length,count):
            memory[address]=bytes(data)[:length];writes.append((address,length));count._obj.value=length;return True
        process.k.WriteProcessMemory.side_effect=fake_write
        return process,root,body,memory,writes

    def test_current_layout_targets_new_span_and_updates_all_three_fake_states(self):
        process,root,body,memory,writes=self.make_fake()
        with patch.object(coord,'load_build_offsets',return_value=profile()['coordinates']):
            process.write_physics_hold(root+212,(100,200,300),IDENTITY)
        self.assertEqual(writes,[(body+124,216),(root+176,144)])
        self.assertNotIn(body+116,memory)
        values=struct.unpack('<54f',memory[body+124])
        for start in (0,18,36):
            self.assertEqual(values[start+9:start+12],(101.,199.5,302.))
            self.assertEqual(values[start+12:start+18],(0.,)*6)

    def test_bad_secondary_state_blocks_all_fake_writes(self):
        process,root,body,memory,writes=self.make_fake()
        values=list(struct.unpack('<54f',memory[body+124]));values[18]=2.
        memory[body+124]=struct.pack('<54f',*values)
        with patch.object(coord,'load_build_offsets',return_value=profile()['coordinates']):
            with self.assertRaises(coord.CoordinateError):process.write_physics_hold(root+212,(1,2,3),IDENTITY)
        self.assertEqual(writes,[])

    def test_unknown_layout_fails_before_any_memory_read_or_write(self):
        process,root,body,memory,writes=self.make_fake()
        data=profile()['coordinates'];data['PhysicsState']['Pose0']=120
        with patch.object(coord,'load_build_offsets',return_value=data):
            with self.assertRaises(coord.UnsupportedBuild):process.write_physics_hold(root+212,(1,2,3),IDENTITY)
        process.read.assert_not_called();self.assertEqual(writes,[])

    def test_read_only_connection_cannot_write_even_when_layout_is_known(self):
        process,root,body,memory,writes=self.make_fake();process.writable=False
        with self.assertRaises(coord.CoordinateError):process.write_physics_hold(root+212,(1,2,3),IDENTITY)
        process.read.assert_not_called();self.assertEqual(writes,[])


if __name__=='__main__':unittest.main()
