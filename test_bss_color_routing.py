import unittest
from copy import deepcopy
from bss_progression import Planner, Quest, parse_task


FIELDS={
    'Rose Field':{'colors':{'Red':.85,'Blue':0,'White':.15}},
    'Pine Tree Forest':{'colors':{'Red':0,'Blue':.85,'White':.15}},
    'Bamboo Field':{'colors':{'Red':0,'Blue':.75,'White':.25}},
    'Cactus Field':{'colors':{'Red':.333,'Blue':.333,'White':.05}},
}


def setup(fields=None):
    fields=deepcopy(fields or FIELDS)
    quests=(Quest('Tasting The Sky',(parse_task('Collect 6,000,000 Blue Pollen.\n2,029,287/6,000,000',fields),)),
            Quest('Skirmish With Scorpions',(parse_task('Defeat 15 Scorpions.\n10/15',fields),)),
            Quest('Costs Of Computation',(parse_task('Defeat 8 Scorpions.\n2/8',fields),
                                          parse_task('Defeat 2 Werewolves.\n1/2',fields))))
    state=dict(health=100,max_health=100,pollen=0,capacity=1000,honey=0,quests=quests,
               quest_panel_ready=True,dialogue=None,alerts=[],fields=fields,hive={'bees':25})
    settings=dict(quest_npcs=[],auto_buy=False,hunt_monsters=True,fallback_field='Rose Field',
                  monster_fields={'Scorpions':['Rose Field'],'Werewolves':['Cactus Field']},excluded_fields=[])
    return state,settings


class ColorRoutingTests(unittest.TestCase):
    def test_live_six_million_blue_goal_cannot_lose_to_two_scorpion_quests(self):
        s,cfg=setup();d=Planner().choose(s,0,cfg)
        self.assertEqual(d.target,'Pine Tree Forest')
        self.assertIn('Tasting The Sky',d.reason)
        self.assertIn('파란 꽃가루',d.reason)

    def test_higher_color_concentration_beats_incidental_monsters_in_mixed_field(self):
        s,cfg=setup();cfg['monster_fields']['Scorpions']=['Cactus Field']
        self.assertEqual(Planner().choose(s,0,cfg).target,'Pine Tree Forest')

    def test_percent_and_fraction_metadata_have_same_choice(self):
        s,cfg=setup()
        for data in s['fields'].values():
            data['colors']={color:value*100 for color,value in data['colors'].items()}
        self.assertEqual(Planner().choose(s,0,cfg).target,'Pine Tree Forest')

    def test_monsters_can_break_a_tie_between_equally_good_color_fields(self):
        s,cfg=setup();s['fields']['Bamboo Field']['colors']['Blue']=.85
        cfg['monster_fields']['Scorpions']=['Bamboo Field']
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')

    def test_missing_or_locked_color_fields_wait_instead_of_farming_red_fallback(self):
        s,cfg=setup();cfg['excluded_fields']=['Pine Tree Forest','Bamboo Field','Cactus Field']
        d=Planner().choose(s,0,cfg)
        self.assertEqual(d.kind,'wait');self.assertIn('Blue',d.reason)
        s,cfg=setup()
        for data in s['fields'].values():data['colors']={}
        self.assertEqual(Planner().choose(s,0,cfg).kind,'wait')

    def test_finished_blue_goal_allows_remaining_monster_quests(self):
        s,cfg=setup();s['quests']=s['quests'][1:]
        self.assertEqual(Planner().choose(s,0,cfg).target,'Rose Field')

    def test_explicit_required_field_keeps_priority_over_general_color(self):
        s,cfg=setup()
        q=Quest('Specific Field',(parse_task('Collect 100 Pollen from the Bamboo Field. 0/100',s['fields']),))
        s['quests']=(q,)+s['quests']
        self.assertEqual(Planner().choose(s,0,cfg).target,'Bamboo Field')


if __name__=='__main__':unittest.main()
