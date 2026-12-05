import unittest
from unittest.mock import Mock
import kl_coordinates as coord
from bss_reader import Reader,TransientObservation
from bss_resilience import RecoveryBudget
from bss_progression import Decision


class MonsterRefreshTests(unittest.TestCase):
    def test_destroyed_instance_discards_partial_scan_and_uses_bounded_recovery(self):
        r=Reader.__new__(Reader);r.assert_place=Mock()
        r.mondo_observation={'id':1,'alive':True};r.dead_monster_ids=[2]
        r._scan_monsters=Mock(side_effect=coord.CoordinateError('유효하지 않은 메모리 주소 또는 크기입니다.'))
        with self.assertRaises(TransientObservation) as error:r.monsters()
        self.assertIsNone(r.mondo_observation);self.assertEqual(r.dead_monster_ids,[])
        r.assert_place.assert_called_once()
        budget=RecoveryBudget();decision=Decision('mondo_fight')
        for tick in range(3):self.assertIsNotNone(budget.plan(error.exception,decision,tick))
        self.assertIsNone(budget.plan(error.exception,decision,3))

    def test_next_call_scans_again_instead_of_returning_an_empty_list(self):
        r=Reader.__new__(Reader);r.assert_place=Mock()
        fresh=[{'id':7,'name':'Mondo Chick'}]
        r._scan_monsters=Mock(side_effect=[coord.CoordinateError('유효하지 않은 메모리 주소 또는 크기입니다.'),fresh])
        with self.assertRaises(TransientObservation):r.monsters()
        self.assertEqual(r.monsters(),fresh);self.assertEqual(r._scan_monsters.call_count,2)

    def test_other_structure_and_build_errors_remain_fatal(self):
        for exc in [coord.CoordinateError('unexpected structure'),coord.UnsupportedBuild('unsupported')]:
            r=Reader.__new__(Reader);r._scan_monsters=Mock(side_effect=exc)
            with self.assertRaises(type(exc)) as error:r.monsters()
            self.assertIs(error.exception,exc)

    def test_session_change_is_not_treated_as_a_monster_refresh(self):
        r=Reader.__new__(Reader);r.assert_place=Mock(side_effect=coord.CoordinateError('session changed'))
        r._scan_monsters=Mock(side_effect=coord.CoordinateError('유효하지 않은 메모리 주소 또는 크기입니다.'))
        with self.assertRaisesRegex(coord.CoordinateError,'session changed'):r.monsters()


if __name__=='__main__':unittest.main()
