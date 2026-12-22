import random
import unittest
from datetime import timedelta
from unittest import mock

from src import topics, visual_memes


class AngleTests(unittest.TestCase):
    def test_every_pillar_but_viral_has_several_angles(self):
        self.assertEqual(topics.ANGLES['viral_trend'], [])
        self.assertGreaterEqual(sum(len(v) for v in topics.ANGLES.values()), 60)

    def test_angle_cooldown_and_monthly_first(self):
        used = {a: '2026-12-20' for a in topics.ANGLES['office'][:-1]}
        self.assertEqual(topics.choose_angle('office', used, today='2026-12-22'), topics.ANGLES['office'][-1])
        monthly = [{'pillar': 'office', 'angle': 'year-end leave planning'}]
        self.assertEqual(topics.choose_angle('office', {}, monthly, today='2026-12-22', rng=random.Random(1)), 'year-end leave planning')
        old = {a: '2026-11-01' for a in topics.ANGLES['office']}
        self.assertIn(topics.choose_angle('office', old, today='2026-12-22'), topics.ANGLES['office'])  # 21 days passed

    def test_all_on_cooldown_reuses_the_oldest_and_bans_are_respected(self):
        used = {a: '2026-12-' + str(10 + i) for i, a in enumerate(topics.ANGLES['food'])}
        self.assertEqual(topics.choose_angle('food', used, today='2026-12-22'), topics.ANGLES['food'][0])
        self.assertEqual(topics.choose_angle('food', used, banned=[topics.ANGLES['food'][0]], today='2026-12-22'), topics.ANGLES['food'][1])
        self.assertIsNone(topics.choose_angle('viral_trend', {}))

    def test_near_duplicates_are_caught(self):
        recent = ['India vs Australia last over fans praying', 'Mummy ka khana vs hostel food']
        self.assertTrue(topics.too_similar({'topic': 'Fans praying in India vs Australia last over', 'panel_text': []}, recent))
        self.assertIsNone(topics.too_similar({'topic': 'Appraisal season HR emails', 'panel_text': ['hike']}, recent))

    def test_monthly_angles_are_cleaned(self):
        payload = {'angles': [{'pillar': 'office', 'angle': 'Secret Santa gifts'}, {'pillar': 'office', 'angle': 'secret santa gifts'},
                              {'pillar': 'politics', 'angle': 'x'}, {'pillar': 'viral_trend', 'angle': 'y'}, {'pillar': 'food', 'angle': ''}]}
        self.assertEqual(topics.clean_monthly(payload, '2027-01'), [{'pillar': 'office', 'angle': 'Secret Santa gifts', 'month': '2027-01'}])
        self.assertEqual(len(topics.calendar_fallback(1, '2027-01')), len(topics.CALENDAR[1]))
        self.assertIn('January 2027', topics.monthly_prompt('January 2027', topics.CALENDAR[1], ['budget']))


class ConceptRepeatTests(unittest.TestCase):
    def test_near_repeat_is_sent_back_for_a_new_angle(self):
        templates = [{'id': 't1', 'name': 'Drake', 'panels': 2, 'image_url': 'https://i.imgflip.com/x.jpg'}]
        answers = [
            {'topic': 'Fans praying India vs Australia last over', 'source_id': 'evergreen', 'template_id': 't1', 'panel_text': ['a b', 'c d'],
             'caption': 'cap', 'hashtags': ['#a', '#b', '#c'], 'safety_score': 9, 'relatability_score': 9},
            {'topic': 'Office Secret Santa budget', 'source_id': 'evergreen', 'template_id': 't1', 'panel_text': ['a b', 'c d'],
             'caption': 'cap', 'hashtags': ['#a', '#b', '#c'], 'safety_score': 9, 'relatability_score': 9},
        ]
        prompts = []

        def request(prompt):
            prompts.append(prompt)
            return answers[len(prompts) - 1]
        recent = {'recent_subjects': ['India vs Australia last over fans praying'], 'topics': [], 'template_ids': []}
        idea = visual_memes.concept({}, [], request, recent=recent, pillar=('office', 'Office life', (), True), templates=templates, sources=[], angle='Secret Santa')
        self.assertEqual(idea['topic'], 'Office Secret Santa budget')
        self.assertIn('ANGLE for this meme: Secret Santa', prompts[0])
        self.assertIn('nearly repeats a recent meme', prompts[1])
