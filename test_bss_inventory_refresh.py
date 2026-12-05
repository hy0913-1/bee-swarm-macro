"""Inventory menu shells can be visible while the actual rows are unloaded."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bss_activity import Activity
from bss_macro import Runner,Stopped
from bss_reader import TransientObservation


class InventoryRefreshTests(unittest.TestCase):
    def runner(self,reads):
        r=Runner.__new__(Runner)
        r.state=Mock(return_value={'quest_panel_ready':True});r.check=Mock();r.wait=Mock()
        r.click=Mock();r.open_quests=Mock();r.remember_inventory=Mock()
        r.reader=SimpleNamespace(inventory_counts=Mock(side_effect=reads),button=Mock(return_value={'path':['Eggs Tab']}),
                                 visible=Mock(return_value=True))
        return r

    def test_visible_but_empty_shell_opens_inventory_and_restores_quests(self):
        counts={'Ticket':231,'Pineapple':13}
        r=self.runner([None,None,counts,counts,None])
        self.assertEqual(r.capture_inventory(),counts)
        r.click.assert_called_once();r.open_quests.assert_called_once()
        r.remember_inventory.assert_called_once_with(counts)

    def test_populated_inventory_is_not_toggled_closed_before_reading(self):
        counts={'Ticket':231};r=self.runner([counts,counts,counts])
        self.assertEqual(r.capture_inventory(),counts)
        r.click.assert_not_called();r.open_quests.assert_not_called()

    def test_unstable_counts_keep_old_stock_and_restore_quests(self):
        r=self.runner([None]+[{'Ticket':i} for i in range(6)]+[None])
        self.assertIsNone(r.capture_inventory());r.remember_inventory.assert_not_called()
        r.open_quests.assert_called_once()

    def test_restore_failure_blocks_gathering(self):
        c={'Ticket':231};r=self.runner([None,c,c,c])
        with self.assertRaises(TransientObservation) as error:r.capture_inventory()
        self.assertEqual(error.exception.category,'ui_close')

    def test_stop_is_propagated_after_restoration_attempt(self):
        r=self.runner([None,None]);r.check.side_effect=Stopped('manual')
        with self.assertRaises(Stopped):r.capture_inventory()
        r.open_quests.assert_called_once()

    def test_success_replaces_cached_stock_clears_error_and_resets_interval(self):
        with tempfile.TemporaryDirectory() as d:
            r=Runner.__new__(Runner);r.activity=Activity(Path(d),'A','job')
            r.activity.record['inventory_error']='old failure'
            r.commando=SimpleNamespace(record={},active=False)
            r.remember_inventory({'Ticket':231,'Pineapple':13})
            self.assertEqual(r.activity.record['inventory']['items']['Ticket'],231)
            self.assertNotIn('inventory_error',r.activity.record)
            self.assertGreater(r.inventory_scan_at,0)


if __name__=='__main__':unittest.main()
