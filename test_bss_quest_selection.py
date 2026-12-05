"""User-selected objectives and hand-in state replays; never sends game input."""
import unittest
from copy import deepcopy
from bss_progression import Quest,Task,Planner,required_pollen_fields
from bss_quest_selection import apply_selection,selection_spec,quest_choices
from bss_quest_balance import QuestBalance
from bss_repeat import RepeatQuests
from bss_reader import ObservationError
import test_bss_color_routing as routing
import test_bss_progression as progression
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from bss_advanced import AdvancedJobs
from bss_progression import Decision
from package_bss_friend import friend_config


def setup(mode='quest',npc='',title='Brown Bear: Current'):
    state,settings=routing.setup()
    black=Quest('Black Goal',(Task('Collect Blue Pollen',False,'pollen','Blue',0,1000),Task('Talk to Black Bear.',True,'manual')))
    brown=Quest('Brown Bear: Current',(Task('Collect Bamboo Field Pollen',False,'pollen','Bamboo Field',0,1000),))
    state.update(account='A',quests=(black,brown),npcs={'Black Bear':(0,0,0),'Brown Bear':(5,0,0),'Polar Bear':(10,0,0)},alerts=[])
    settings.update(account='A',quest_npcs=['Black Bear','Brown Bear'],priority_quest_npc='Black Bear',
                    quest_balance_enabled=True,quest_balance_mode='black_primary',mythic_priority_enabled=True,
                    initial_quest_npc='Black Bear',repeat_quest_npcs=['Brown Bear'],
                    quest_selection={'mode':mode,'account':'A','npc':npc,'title':title})
    return state,settings


class SelectionTests(unittest.TestCase):
    def test_manual_title_wins_over_black_primary_and_quest_balance_without_mutation(self):
        s,cfg=setup();original=deepcopy(cfg);p=Planner()
        self.assertEqual(p.choose(s,0,cfg).target,'Bamboo Field')
        self.assertEqual(cfg,original)
        self.assertIsNone(p.quest_balance.focus)
        self.assertEqual(p.quest_selection_report['titles'],['Brown Bear: Current'])

    def test_npc_mode_only_progresses_quests_from_chosen_giver(self):
        s,cfg=setup(mode='npc',npc='Brown Bear')
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_auto_restores_original_selection_behavior(self):
        s,cfg=setup(mode='auto')
        original=dict(cfg);original.pop('quest_selection')
        self.assertEqual(Planner().choose(s,0,cfg),Planner().choose(s,0,original))

    def test_missing_title_never_falls_back_to_another_quest_or_field(self):
        s,cfg=setup(title='No longer accepted')
        result=Planner().choose(s,0,cfg)
        self.assertEqual(result.kind,'wait');self.assertIn('목록',result.reason)

    def test_exact_quest_hands_in_then_waits_after_removal(self):
        s,cfg=setup();q=s['quests'][1]
        s['quests']=(s['quests'][0],Quest(q.title,(Task('Complete',True,'pollen','Bamboo Field'),)))
        p=Planner();first=p.choose(s,0,cfg)
        self.assertEqual((first.kind,first.target),('npc','Brown Bear'))
        p.visited['Brown Bear']=0
        self.assertEqual(p.choose(s,1,cfg).kind,'wait')
        s['quests']=s['quests'][:1]
        self.assertEqual(p.choose(s,2,cfg).kind,'wait')

    def test_talk_to_npc_is_a_hand_in_step_not_an_unsupported_deadlock(self):
        s,cfg=setup(title='Custom quest')
        s['quests']=(Quest('Custom quest',(Task('Pollen done',True,'pollen','Bamboo Field'),Task('Talk to Brown Bear.',False,'manual'))),)
        result=Planner().choose(s,0,cfg)
        self.assertEqual((result.kind,result.target),('npc','Brown Bear'))

    def test_npc_mode_continues_newly_learned_quest_and_survives_restart(self):
        s,cfg=setup(mode='npc',npc='Polar Bear');p=Planner()
        self.assertEqual(p.choose(s,0,cfg).target,'Polar Bear')
        after=(Quest('Unprefixed newly accepted',(Task('Rose pollen',False,'pollen','Rose Field'),)),)
        p.quest_balance.remember('Polar Bear',s['quests'],after)
        s['quests']=after
        self.assertEqual(p.choose(s,1,cfg).target,'Rose Field')
        p2=Planner();p2.quest_balance=QuestBalance(p.quest_balance.record())
        self.assertEqual(p2.choose(s,2,cfg).target,'Rose Field')

    def test_unknown_npc_quest_after_one_visit_waits_instead_of_repeated_interaction(self):
        s,cfg=setup(mode='npc',npc='Polar Bear');p=Planner();p.visited['Polar Bear']=0
        result=p.choose(s,500,cfg)
        self.assertEqual(result.kind,'wait');self.assertIn('이름',result.reason)

    def test_different_account_does_not_inherit_a_saved_manual_selection(self):
        s,cfg=setup();s['account']='B'
        self.assertEqual(selection_spec(cfg,'B')['mode'],'auto')
        original=dict(cfg);original.pop('quest_selection')
        self.assertEqual(Planner().choose(s,0,cfg),Planner().choose(s,0,original))

    def test_unrelated_npc_rewards_and_repeat_checks_do_not_override_exact_selection(self):
        s,cfg=setup(title='Black Goal');s['alerts']=['Brown Bear']
        filtered,work,report=apply_selection(s,cfg)
        self.assertEqual(filtered['alerts'],[])
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(RepeatQuests('A',Path(root)/'repeat.json').due(filtered,1000,work))
        self.assertEqual(Planner().choose(s,0,cfg).target,'Pine Tree Forest')

    def test_wrong_npc_or_duplicate_title_is_not_accepted(self):
        s,cfg=setup(npc='Black Bear');self.assertEqual(Planner().choose(s,0,cfg).kind,'wait')
        s,cfg=setup();s['quests']+=(s['quests'][1],)
        p=Planner();self.assertEqual(p.choose(s,0,cfg).kind,'wait')
        self.assertEqual(p.quest_selection_report['phase'],'ambiguous')

    def test_unsupported_objective_waits_instead_of_farming_random_fallback(self):
        s,cfg=setup();s['quests']=(Quest('Brown Bear: Current',(Task('Feed 50 Treats',False,'manual'),)),)
        self.assertEqual(Planner().choose(s,0,cfg).kind,'wait')

    def test_token_objective_can_use_fallback_field_to_make_real_progress(self):
        s,cfg=setup();s['quests']=(Quest('Brown Bear: Current',(Task('Collect Honey Tokens',False,'tokens','Honey',0,100),)),)
        self.assertEqual(Planner().choose(s,0,cfg).target,cfg['fallback_field'])

    def test_blocked_field_does_not_switch_to_unselected_quest(self):
        s,cfg=setup();p=Planner();p.blocked['Bamboo Field']=100
        self.assertEqual(p.choose(s,0,cfg).kind,'wait')
        self.assertEqual(p.choose(s,101,cfg).target,'Bamboo Field')

    def test_safety_dialogues_and_full_bag_preempt_selection(self):
        s,cfg=setup(title='Missing')
        s['pollen']=1000;self.assertEqual(Planner().choose(s,0,cfg).kind,'convert')
        s['health']=20;self.assertEqual(Planner().choose(s,0,cfg).kind,'recover')
        s['health']=100;s['dialogue']={'name':'Black Bear'}
        self.assertEqual(Planner().choose(s,0,cfg).kind,'dialogue')
        s['dialogue']=None;s['quest_panel_ready']=False
        self.assertEqual(Planner().choose(s,0,cfg).kind,'open_quests')

    def test_required_fields_and_list_choices_follow_exact_selection(self):
        s,cfg=setup()
        self.assertEqual(required_pollen_fields(s['quests'],cfg),{'Bamboo Field'})
        choices=quest_choices(s)
        self.assertEqual(choices[1],{'title':'Brown Bear: Current','npc':'Brown Bear','done':False})

    def test_manual_mode_does_not_trigger_auto_purchase_before_the_selected_goal(self):
        s,cfg=setup();cfg['auto_buy']=True;cfg['shop_check_seconds']=0
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_unselected_dialogue_gets_no_click_even_when_allowed_by_old_auto_settings(self):
        s,cfg=setup(title='Black Goal')
        s['dialogue']={'name':'Brown Bear','text':'Quest?', 'options':None,'yes':None,'no':None,'continue':'button'}
        r=progression.DialogueTests().runner([s]);r.settings=cfg;r.planner=Planner()
        with self.assertRaises(ObservationError):r.dialogue()
        self.assertFalse(r.clicks)

    def test_friend_source_does_not_copy_owner_account_selection(self):
        _,cfg=setup()
        shared=friend_config(cfg)
        self.assertNotIn('quest_selection',shared)
        self.assertEqual(shared['account'],'')


class AdvancedSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.state,self.cfg=setup(title='Black Goal')
        self.r=SimpleNamespace(settings=self.cfg,reader=SimpleNamespace(last_state=self.state),
                               planner=SimpleNamespace(quest_balance=QuestBalance()),
                               activity=SimpleNamespace(record={},save=Mock()))
        self.jobs=AdvancedJobs(self.r,self.tmp.name)

    def test_unselected_token_quest_does_not_change_token_priority(self):
        self.state['quests']+=(Quest('Other token quest',(Task('Collect 10 Melody Tokens',False,'tokens'),)),)
        self.jobs.observer.assets.token=lambda _: {'type':'Melody'}
        self.assertFalse(self.jobs.enrich_token(1)['quest_required'])

    def test_old_ant_job_does_not_resume_when_another_quest_is_selected(self):
        self.jobs.update('ant',phase='fighting')
        selected,_,_=apply_selection(self.state,self.cfg)
        base=Decision('gather','Pine Tree Forest')
        self.assertEqual(self.jobs.choose(selected,base,1000),base)
        self.assertEqual(self.jobs.record['ant']['phase'],'interrupted')

    def test_selected_ant_objective_can_continue_its_active_job(self):
        self.cfg['quest_selection']['title']='Wanted Ant'
        self.state['quests']=(Quest('Wanted Ant',(Task('Collect Ant Field Pollen',False,'pollen','Ant Field'),)),)
        self.jobs.update('ant',phase='fighting')
        selected,_,_=apply_selection(self.state,self.cfg)
        self.assertEqual(self.jobs.choose(selected,Decision('gather','Ant Field'),1000).target,'ant')


if __name__=='__main__':unittest.main()
