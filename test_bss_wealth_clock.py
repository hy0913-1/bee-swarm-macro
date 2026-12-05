"""Free clock claims, session cooldowns, ticket evidence and stop boundaries."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from bss_wealth_clock import WealthClock,clock_action
from bss_progression import Decision
from bss_reader import TransientObservation
from bss_macro import Stopped


def view(text='Use the Wealth Clock E',matches=True):
    return {'activation':text,'target_matches':matches,'position':(330,48,192),'cooldown':3600}


class ClockParsingTests(unittest.TestCase):
    def test_observed_ready_prompt_and_hour_countdowns(self):
        self.assertEqual(clock_action(view()),('ready',0))
        for text,seconds in [('Use the Wealth Clock (1:00:00) E',3600),
                             ('Wealth Clock (59:59)',3599),('Wealth Clock (0:00)',0)]:
            self.assertEqual(clock_action(view(text)),('cooldown' if seconds else 'ready',seconds))

    def test_other_target_missing_prompt_and_spending_text_are_rejected(self):
        for value in (None,view(matches=False),view('Use Royal Jelly Dispenser'),
                      view('Purchase Wealth Clock for 6 Tickets'),view('Wealth Clock costs Robux')):
            self.assertEqual(clock_action(value)[0],'unknown')

    def test_bee_requirement_is_not_mistaken_for_available_reward(self):
        self.assertEqual(clock_action(view('Discover 5 Types of Bees to use the Wealth Clock'))[0],'locked')


class ClockControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.data=Path(self.tmp.name)
        self.r=SimpleNamespace(settings={'account':'A','wealth_clock_enabled':True},notify=Mock(),
            stop_walking=Mock(),teleport=Mock(),wait=Mock(),tap=Mock(),check=Mock(),
            state=Mock(return_value={'dialogue':None}),walker=SimpleNamespace(reset=Mock()),
            controls=SimpleNamespace(release=Mock()))
        self.r.reader=SimpleNamespace(wealth_clock=Mock(side_effect=[view(),view(),view(),view('Wealth Clock (1:00:00)')]))
        self.clock=WealthClock(self.r,self.data,session_key='game-session')
        self.clock.tickets=Mock(side_effect=[422,423])

    def test_claim_saves_intent_before_only_e_and_confirms_actual_ticket_increase(self):
        def tap(key):
            saved=json.loads(self.clock.path.read_text(encoding='utf-8'))['A']
            self.assertEqual(key,'e');self.assertEqual(saved['intent']['tickets_before'],422)
            self.assertEqual(saved['phase'],'claiming')
        self.r.tap.side_effect=tap
        with patch('bss_wealth_clock.time.time',return_value=1000):self.clock.collect()
        self.r.tap.assert_called_once_with('e')
        claim=self.clock.record['last_claim'];self.assertTrue(claim['confirmed']);self.assertEqual(claim['ticket_increase'],1)
        self.assertEqual(self.clock.next_check,4603);self.assertNotIn('intent',self.clock.record)

    def test_existing_cooldown_never_sends_e_or_reads_inventory(self):
        self.r.reader.wealth_clock.side_effect=None;self.r.reader.wealth_clock.return_value=view('Wealth Clock (12:34)')
        with patch('bss_wealth_clock.time.time',return_value=1000):self.clock.collect()
        self.r.tap.assert_not_called();self.clock.tickets.assert_not_called();self.assertEqual(self.clock.next_check,1757)

    def test_unknown_prompt_is_skipped_without_interrupting_gathering(self):
        self.r.reader.wealth_clock.side_effect=None;self.r.reader.wealth_clock.return_value=view(matches=False)
        with patch('bss_wealth_clock.time.time',return_value=1000):self.clock.collect()
        self.r.tap.assert_not_called();self.assertEqual(self.clock.next_check,1300)

    def test_no_ticket_increase_is_not_reported_as_reward_success(self):
        self.clock.tickets.side_effect=[422,422]
        self.clock.collect()
        self.assertFalse(self.clock.record['last_claim']['confirmed'])
        self.assertEqual(self.clock.record['phase'],'reward_unverified')
        self.r.tap.assert_called_once()

    def test_manual_stop_is_never_swallowed_as_optional_feature_failure(self):
        self.r.tap.side_effect=Stopped('F6')
        with self.assertRaises(Stopped):self.clock.collect()
        self.assertIn('intent',self.clock.record)

    def test_temporary_read_failure_is_backed_off_without_stopping_main_macro(self):
        self.r.reader.wealth_clock.side_effect=TransientObservation('rebuilding')
        with patch('bss_wealth_clock.time.time',return_value=1000):self.clock.collect()
        self.r.controls.release.assert_called_once();self.r.check.assert_called_once()
        self.assertEqual(self.clock.next_check,1300);self.r.tap.assert_not_called()

    def test_waits_until_due_and_does_not_preempt_survival_dialogue_or_boss(self):
        self.clock.next_check=1000
        state={'health':100,'max_health':100,'quest_panel_ready':True}
        base=Decision('gather','Rose Field')
        self.assertIs(self.clock.choose(state,base,999),base)
        self.assertEqual(self.clock.choose(state,base,1001).kind,'wealth_clock')
        for kind in ('npc','convert','recover','mondo_fight','mondo_walk','gear_blender','gear_purchase'):
            d=Decision(kind);self.assertIs(self.clock.choose(state,d,1001),d)
        for extra in ({'health':20},{'quest_panel_ready':False},{'dialogue':{'name':'Bear'}},{'shop':{'name':'shop'}}):
            self.assertIs(self.clock.choose(dict(state,**extra),base,1001),base)

    def test_macro_restart_same_game_preserves_due_but_new_game_rechecks_clock(self):
        self.clock.record.update(session_key='game-session',next_check=5000);self.clock.save()
        same=WealthClock(self.r,self.data,session_key='game-session');self.assertEqual(same.next_check,5000)
        new=WealthClock(self.r,self.data,session_key='new-game');self.assertEqual(new.next_check,0)

    def test_account_records_are_not_shared(self):
        self.clock.record['last_claim']={'ticket_increase':5};self.clock.save()
        other=WealthClock(SimpleNamespace(settings={'account':'B'}),self.data,session_key='other')
        self.assertNotIn('last_claim',other.record)

    def test_inventory_tab_is_closed_via_verified_quest_open_after_reading(self):
        del self.clock.tickets
        self.r.reader.inventory_counts=Mock(side_effect=[None,{'Ticket':423}])
        self.r.reader.button=Mock(return_value='inventory-tab');self.r.click=Mock();self.r.open_quests=Mock()
        self.assertEqual(self.clock.tickets(),423)
        self.r.click.assert_called_once_with('inventory-tab');self.r.open_quests.assert_called_once()


if __name__=='__main__':unittest.main()
