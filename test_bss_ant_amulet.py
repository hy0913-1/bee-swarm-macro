"""Observed reward fixtures and bounded selection, with no game connection/input."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

from bss_ant_amulet import compare_amulets,parse_stats,read_ant_reward,RewardNeedsAttention
from bss_advanced import AdvancedJobs
from bss_progression import Decision

OLD='+68% Convert Rate\n+20% Critical Power\n+13% Blue Pollen\n+14% Red Pollen'
NEW='+68% Convert Rate\n+1 Player Movespeed\n+12% White Pollen\n+12% Red Pollen'


def offer(old=OLD,new=NEW):
    return {'signature':old+'|'+new,'title':'Gold Ant Amulet','header':'Score: 72, Reward:',
            'old_text':old,'new_text':new,'error':'','buttons':{
             'keep':{'path':['RewardsPopUp','NoButton'],'point':(10,10),'viewport':(1000,800)},
             'replace':{'path':['RewardsPopUp','YesButton'],'point':(20,10),'viewport':(1000,800)}}}


class ComparisonTests(unittest.TestCase):
    def test_actual_offer_keeps_old_for_mixed_gathering(self):
        r=compare_amulets(OLD,NEW)
        self.assertEqual(r['choice'],'keep');self.assertAlmostEqual(r['old_score'],37.8)
        self.assertAlmostEqual(r['new_score'],32.3)

    def test_all_stats_better_wins_even_zero_weights(self):
        r=compare_amulets('+60% Convert Rate','+70% Convert Rate',{'ant_amulet_stat_weights':{'Convert Rate':0}})
        self.assertEqual(r['choice'],'replace')

    def test_ties_keep_old(self):self.assertEqual(compare_amulets(OLD,OLD)['choice'],'keep')

    def test_unknown_stat_preserves_old(self):
        r=compare_amulets(OLD,NEW+'\n+500 Unknown Power')
        self.assertEqual(r['choice'],'keep');self.assertFalse(r['new']['valid'])

    def test_missing_percent_or_duplicate_stat_is_not_compared(self):
        self.assertFalse(parse_stats('+50 Convert Rate')['valid'])
        self.assertFalse(parse_stats('+1% Player Movespeed')['valid'])
        self.assertFalse(parse_stats('+50% Convert Rate\n+60% Convert Rate')['valid'])

    def test_initial_amulet_can_be_equipped_but_unknown_old_is_not_none(self):
        self.assertEqual(compare_amulets('None',NEW)['choice'],'replace')
        self.assertEqual(compare_amulets('Loading...',NEW)['choice'],'keep')
        self.assertEqual(compare_amulets('',NEW)['choice'],'keep')
        self.assertEqual(compare_amulets(OLD,'')['choice'],'keep')

    def test_custom_priority_can_change_tradeoff_but_bad_weights_are_ignored(self):
        r=compare_amulets(OLD,NEW,{'ant_amulet_stat_weights':{'White Pollen':4}})
        self.assertEqual(r['choice'],'replace')
        r=compare_amulets(OLD,NEW,{'ant_amulet_stat_weights':{'White Pollen':float('nan'),'Blue Pollen':-10}})
        self.assertEqual(r['choice'],'keep')

    def test_rich_text_and_decimals(self):
        r=parse_stats('<b>+68.5% Convert Rate</b>\n+1 Bee Attack')
        self.assertTrue(r['valid']);self.assertEqual(r['stats']['Convert Rate'],68.5)


class RewardFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.r=SimpleNamespace(settings={'account':'A'},reader=SimpleNamespace(),controls=SimpleNamespace(aim=Mock(),release=Mock()),
                               wait=Mock(),click=Mock(),notify=Mock(),inventory_scan_at=999)
        self.jobs=AdvancedJobs(self.r,self.tmp.name)
        self.s={'ant_reward':offer()};self.r.state=lambda:self.s
        modal=patch('bss_advanced.reward_modal_visible',return_value=False)
        modal.start();self.addCleanup(modal.stop)

    def test_delayed_reward_overrides_disabled_automation_and_other_work(self):
        self.r.settings['advanced_progression_enabled']=False
        self.jobs.update('ant',phase='timeout',started_at=time.time()-3600)
        d=self.jobs.choose(self.s,Decision('item_action','anything'),time.time())
        self.assertEqual(d.target,'ant_reward')

    def test_better_offer_uses_replace_and_closure_must_be_observed(self):
        self.s={'ant_reward':offer('+60% Convert Rate','+70% Convert Rate')}
        with patch('bss_advanced.read_ant_reward',return_value=None):self.jobs.ant_reward_step(self.s)
        self.r.click.assert_called_once_with(self.s['ant_reward']['buttons']['replace'])
        self.assertEqual(self.jobs.record['ant']['reward']['phase'],'closed')
        self.assertEqual(self.jobs.record['ant']['last_score'],72)

    def test_actual_offer_clicks_keep_and_saves_comparison(self):
        with patch('bss_advanced.read_ant_reward',return_value=None):self.jobs.ant_reward_step(self.s)
        self.r.click.assert_called_once_with(self.s['ant_reward']['buttons']['keep'])
        journal=json.loads(Path(self.tmp.name,'advanced_jobs.json').read_text(encoding='utf8'))
        self.assertEqual(journal['A']['ant']['reward']['comparison']['choice'],'keep')

    def test_changed_offer_after_hover_is_not_clicked(self):
        self.r.state=lambda:{'ant_reward':offer(NEW,OLD)}
        self.jobs.ant_reward_step(self.s);self.r.click.assert_not_called()

    def test_unreadable_button_pauses_without_guess_click(self):
        self.s['ant_reward']['error']='button not observed'
        with self.assertRaises(RewardNeedsAttention):self.jobs.ant_reward_step(self.s)
        self.r.click.assert_not_called();self.r.controls.release.assert_called_once()

    def test_restart_cannot_reset_exhausted_click_budget(self):
        with patch('bss_advanced.read_ant_reward',return_value=self.s['ant_reward']):
            for _ in range(3):self.jobs.ant_reward_step(self.s)
        self.jobs=AdvancedJobs(self.r,self.tmp.name)
        with self.assertRaises(RewardNeedsAttention):self.jobs.ant_reward_step(self.s)
        self.assertEqual(self.r.click.call_count,3)

    def test_temporarily_missing_title_is_not_successful_modal_close(self):
        with patch('bss_advanced.read_ant_reward',return_value=None),patch('bss_advanced.reward_modal_visible',return_value=True):
            self.jobs.ant_reward_step(self.s)
        self.assertEqual(self.jobs.record['ant']['reward']['phase'],'unconfirmed')


class ReaderTests(unittest.TestCase):
    def test_unrelated_amulet_is_never_selected(self):
        r=SimpleNamespace(sg='sg',child=lambda *a:'root',visible=lambda o:True,path=lambda *a,**k:'title',text=lambda o:'Moon Amulet')
        self.assertIsNone(read_ant_reward(r))

    def test_invisible_popup_is_not_an_offer(self):
        r=SimpleNamespace(sg='sg',child=lambda *a:'root',visible=lambda o:False)
        self.assertIsNone(read_ant_reward(r))


if __name__=='__main__':unittest.main()
