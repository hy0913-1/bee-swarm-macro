"""Behavioral regressions: no Roblox connection, coordinate write, or input."""
from dataclasses import replace
import json
from pathlib import Path
import unittest

from bss_progression import Planner, Quest, Task, amount, has_equipment, honey_price, parse_task, purchase_allowed, upgrades
from bss_macro import Runner, validate_target, verify_arrival
from bss_reader import ObservationError


FIELDS = {'Pine Tree Forest': {'colors': {'Blue': 70, 'White': 30, 'Red': 0}},
          'Cactus Field': {'colors': {'Blue': 20, 'White': 60, 'Red': 20}},
          'Spider Field': {'colors': {'White': 100, 'Red': 0, 'Blue': 0}}}


def settings():
    return {'quest_npcs': ['Black Bear', 'Brown Bear'], 'auto_buy': False, 'shop_check_seconds': 1200,
            'hunt_monsters': True, 'monster_fields': {'Spiders': ['Spider Field']}, 'fallback_field': 'Spider Field'}


def state(**changes):
    result = dict(health=100, quest_panel_ready=True, dialogue=None, capacity=1000, pollen=0,
                  honey=200000, fields=FIELDS, quests=(), alerts=[])
    result.update(changes)
    return result


class QuestTests(unittest.TestCase):
    def test_live_two_field_quest_is_not_complete_after_only_one_field(self):
        first = parse_task('Collect 180,000 Pollen from the Pine Tree Forest.\nComplete!', FIELDS)
        second = parse_task('Collect 180,000 Pollen from the Cactus Field. 18,521/180,000', FIELDS)
        q = Quest('Bouncing Around Biomes', (first, second))
        self.assertFalse(q.done)
        self.assertEqual(second.current, 18521)
        planner = Planner()
        self.assertEqual(planner.choose(state(quests=(q,)), 10, settings()).target, 'Cactus Field')

    def test_completion_requires_all_tasks_and_finds_actual_reward_npc(self):
        tasks = tuple(parse_task(f'Collect 180,000 Pollen from the {name}. Complete! Talk to Black Bear.', FIELDS)
                      for name in ('Pine Tree Forest', 'Cactus Field'))
        q = Quest('Bouncing Around Biomes', tasks)
        self.assertTrue(q.done)
        self.assertEqual(q.giver, 'Black Bear')

    def test_no_empty_quest_false_positive(self):
        self.assertFalse(Quest('Loading', ()).done)

    def test_color_goal_chooses_field_containing_that_color(self):
        q = Quest('Blue', (parse_task('Collect 120,000 Blue Pollen. 0/120,000', FIELDS),))
        self.assertEqual(Planner().choose(state(quests=(q,)), 10, settings()).target, 'Pine Tree Forest')

    def test_shared_objectives_outweigh_single_objective(self):
        quests = (Quest('A', (parse_task('Collect 10 Pollen from the Cactus Field. 0/10', FIELDS),)),
                  Quest('B', (parse_task('Collect 10 Pollen from the Cactus Field. 0/10', FIELDS),)),
                  Quest('C', (parse_task('Collect 10 Pollen from the Pine Tree Forest. 0/10', FIELDS),)))
        self.assertEqual(Planner().choose(state(quests=quests), 10, settings()).target, 'Cactus Field')

    def test_feed_and_level_requirements_remain_unfinished(self):
        task = parse_task('Feed 500 Treats to your Bees.\n0/500', FIELDS)
        self.assertEqual(task.kind, 'manual')
        self.assertFalse(task.done)
        self.assertFalse(Quest('Seven To Seven', (task,)).done)

    def test_monster_progress_maps_to_spawn_field(self):
        q = Quest('Spider Study', (parse_task('Defeat 4 Spiders.\n2/4', FIELDS),))
        self.assertEqual(Planner().choose(state(quests=(q,)), 10, settings()).target, 'Spider Field')

    def test_rich_text_and_fraction_completion(self):
        task = parse_task('<b>Collect 10 White Pollen.</b>\n10/10', FIELDS)
        self.assertTrue(task.done)
        self.assertEqual(task.target, 'White')

    def test_completed_quest_goes_to_named_npc_and_respects_retry_delay(self):
        p = Planner()
        s = state(alerts=['Black Bear'])
        self.assertEqual(p.choose(s, 1000, settings()).kind, 'npc')
        p.visited['Black Bear'] = 1000
        self.assertEqual(p.choose(s, 1001, settings()).kind, 'gather')

    def test_hidden_quest_menu_must_be_opened_before_planning(self):
        self.assertEqual(Planner().choose(state(quest_panel_ready=False), 10, settings()).kind, 'open_quests')

    def test_locked_and_excluded_fields_are_not_used_for_color_goal(self):
        cfg = settings()
        cfg['minimum_bees'] = {'Pine Tree Forest': 15, 'Cactus Field': 15}
        q = Quest('Blue', (parse_task('Collect 120,000 Blue Pollen. 0/120,000', FIELDS),))
        decision = Planner().choose(state(quests=(q,), hive={'bees': 5}), 10, cfg)
        self.assertEqual(decision.kind, 'wait')
        self.assertIn('Blue',decision.reason)

    def test_startup_accepts_main_quest_once(self):
        cfg = settings()
        cfg['initial_quest_npc'] = 'Black Bear'
        planner = Planner()
        self.assertEqual(planner.choose(state(), 10, cfg).target, 'Black Bear')
        planner.initial_npc_checked = True
        self.assertEqual(planner.choose(state(), 11, cfg).kind, 'gather')

    def test_dialogue_blocks_clicks_even_with_missing_quest_menu(self):
        self.assertEqual(Planner().choose(state(quest_panel_ready=False, dialogue={'name': 'Black Bear'}), 10, settings()).kind, 'dialogue')


class ConversionTests(unittest.TestCase):
    def test_full_bag_returns_and_stays_until_empty_then_resumes_quest(self):
        p = Planner()
        q = Quest('Pine', (parse_task('Collect 10 Pollen from the Pine Tree Forest. 0/10', FIELDS),))
        self.assertEqual(p.choose(state(pollen=950, quests=(q,)), 10, settings()).kind, 'convert')
        self.assertEqual(p.choose(state(pollen=400, quests=(q,)), 11, settings()).kind, 'convert')
        decision = p.choose(state(pollen=0, quests=(q,)), 12, settings())
        self.assertEqual((decision.kind, decision.target), ('gather', 'Pine Tree Forest'))

    def test_death_blocks_converting_and_quest_inputs(self):
        self.assertEqual(Planner().choose(state(health=0, pollen=1000, alerts=['Black Bear']), 10, settings()).kind, 'wait')

    def test_reward_waits_for_full_bag_conversion(self):
        self.assertEqual(Planner().choose(state(pollen=1000, alerts=['Black Bear']), 10, settings()).kind, 'convert')

    def test_shop_checks_are_spaced_out(self):
        cfg = settings()
        cfg['auto_buy'] = True
        p = Planner()
        self.assertEqual(p.choose(state(), 1500, cfg).kind, 'shop')
        p.last_shop = 1500
        self.assertEqual(p.choose(state(), 1501, cfg).kind, 'gather')


class PurchaseTests(unittest.TestCase):
    def setUp(self):
        self.shop = dict(name='Hiking Boots', cost='2,000 Honey', ingredients_visible=False, can_buy=True)
        self.state = {'honey': 102000}

    def allowed(self, **overrides):
        return purchase_allowed(dict(self.shop, **overrides), self.state, ['Hiking Boots'], 100000)

    def test_reserve_is_preserved_at_exact_threshold(self):
        self.assertTrue(self.allowed())
        self.state['honey'] -= 1
        self.assertFalse(self.allowed())

    def test_crafting_materials_block_even_affordable_purchase(self):
        self.assertFalse(self.allowed(ingredients_visible=True))

    def test_tickets_robux_and_mixed_costs_are_rejected(self):
        for cost in ['20 Tickets', '100 Robux', '1,000 Honey + 5 Oil', 'Free', '0 Honey']:
            with self.subTest(cost=cost):
                self.assertFalse(self.allowed(cost=cost))

    def test_locked_and_nonwhitelisted_items_are_rejected(self):
        self.assertFalse(self.allowed(can_buy=False))
        self.assertFalse(self.allowed(name='Basic Egg'))

    def test_specialized_wand_does_not_trigger_early_tool_downgrade(self):
        choices = upgrades(['Bubble Wand', 'Port-O-Hive'])
        self.assertNotIn('Honey Dipper', choices)
        self.assertNotIn('Scissors', choices)
        self.assertIn('Golden Rake', choices)
        self.assertNotIn('Elite Barrel', choices)

    def test_split_boot_accessories_are_recognized(self):
        equipment = ['Left Basic Boot', 'Right Basic Boot']
        self.assertIn('Hiking Boots', upgrades(equipment))
        self.assertTrue(has_equipment(['Left Hiking Boot', 'Right Hiking Boot'], 'Hiking Boots'))

    def test_display_amounts_support_commas_and_suffixes(self):
        self.assertEqual(amount('1,234,567'), 1234567)
        self.assertEqual(honey_price('1.5M Honey'), 1500000)
        with self.assertRaises(ValueError):
            amount('loading')


class MovementTests(unittest.TestCase):
    def test_arrival_requires_three_stable_samples(self):
        goal = (10, 20, 30)
        self.assertFalse(verify_arrival([goal], goal))
        self.assertTrue(verify_arrival([goal]*3, goal))

    def test_late_rubberband_is_detected(self):
        goal = (10, 20, 30)
        self.assertFalse(verify_arrival([goal, goal, (100,20,30)], goal))

    def test_dropping_onto_ground_is_permitted_but_not_far_below(self):
        goal = (10,20,30)
        self.assertTrue(verify_arrival([(10,17,30)]*3, goal))
        self.assertFalse(verify_arrival([(10,0,30)]*3, goal))

    def test_off_map_brick_and_hub_targets_are_rejected(self):
        validate_target((-328,68,-187))
        for target in [(-47000,289,90), (0,0,-10000), (0,float('nan'),0)]:
            with self.subTest(target=target):
                with self.assertRaises(Exception):
                    validate_target(target)


class DialogueTests(unittest.TestCase):
    def runner(self, states):
        r = Runner.__new__(Runner)
        r.settings = settings()
        r.state = lambda: states.pop(0) if len(states)>1 else states[0]
        r.clicks = []
        r.click = r.clicks.append
        r.notify = lambda *args:None
        r.wait = lambda *args:None
        return r

    def test_clicking_stops_as_soon_as_dialogue_disappears(self):
        d = dict(name='Black Bear', text='Good job.', options=None, yes=None, no=None, **{'continue': 'overlay'})
        r = self.runner([state(dialogue=d), state(dialogue=None)])
        r.dialogue('Black Bear')
        self.assertEqual(r.clicks, ['overlay'])

    def test_stuck_dialogue_is_bounded(self):
        d = dict(name='Black Bear', text='Good job.', options=None, yes=None, no=None, **{'continue': 'overlay'})
        r = self.runner([state(dialogue=d)])
        with self.assertRaises(ObservationError):
            r.dialogue('Black Bear')
        self.assertEqual(len(r.clicks), 3)

    def test_unexpected_npc_never_gets_a_click(self):
        r = self.runner([state(dialogue={'name': 'Robo Bear'})])
        with self.assertRaises(ObservationError):
            r.dialogue('Black Bear')
        self.assertFalse(r.clicks)

    def test_spending_confirmation_is_not_accepted(self):
        d = dict(name='Black Bear', text='Start a quest? Spend 50 Tickets.', options=None, yes='yes', no='no', **{'continue': None})
        r = self.runner([state(dialogue=d)])
        with self.assertRaises(ObservationError):
            r.dialogue('Black Bear')
        self.assertFalse(r.clicks)


if __name__ == '__main__':
    unittest.main()
