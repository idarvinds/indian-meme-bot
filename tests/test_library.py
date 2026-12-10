import os
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from src import gifs, library, visual_memes

IST = datetime(2026, 12, 31, 22, 5)


def gif(i, **extra):
    return dict({'id': 'giphy-' + str(i), 'name': 'G' + str(i), 'video_url': 'https://media.giphy.com/' + str(i) + '.mp4', 'panels': 1, 'group': 'gif'}, **extra)


class Resp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def giphy_payload(ids):
    return {'data': [{'id': i, 'title': 'Desi ' + i + ' GIF', 'rating': 'g',
                      'images': {'original': {'mp4': 'https://media.giphy.com/' + i + '.mp4', 'width': '480', 'height': '270', 'frames': '40'}}} for i in ids]}


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(library, 'LIBRARY_FILE', Path(self.tmp.name) / 'library.json')
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_due_only_on_last_evening_of_month_once(self):
        self.assertTrue(library.due(IST, {}))
        done = {'refreshed': '2026-11', 'refreshed_at': '2026-11-30T22:00', 'gifs': [gif(1)]}
        self.assertTrue(library.due(IST, done))
        self.assertFalse(library.due(IST.replace(hour=12), done))
        self.assertFalse(library.due(IST.replace(day=30), done))
        self.assertFalse(library.due(IST, dict(done, refreshed='2026-12')))

    def test_new_giphy_key_triggers_a_refresh_the_same_day(self):
        lib = {'refreshed': '2026-12', 'refreshed_at': '2026-12-09T10:00', 'gifs': []}
        self.assertTrue(library.due(IST.replace(day=10), lib, gifs_enabled=True))
        self.assertFalse(library.due(IST.replace(day=10), lib, gifs_enabled=False))
        self.assertTrue(library.due(IST.replace(day=9), lib, gifs_enabled=True))  # key added after today's refresh
        self.assertFalse(library.due(IST.replace(day=9), dict(lib, gif_key=True), gifs_enabled=True))

    def test_build_marks_what_is_new_since_last_month(self):
        previous = {'refreshed': '2026-11', 'templates': [{'id': 'a'}], 'gifs': [gif(1)]}
        lib = library.build([{'id': 'a', 'name': 'A'}, {'id': 'b', 'name': 'B'}], [gif(1), gif(2)], previous, IST)
        self.assertEqual({t['id']: t['new'] for t in lib['templates']}, {'a': False, 'b': True})
        self.assertEqual({g['id']: g['new'] for g in lib['gifs']}, {'giphy-1': False, 'giphy-2': True})
        self.assertIn('1 new', library.summary(lib))

    def test_failed_gif_fetch_keeps_last_months_gifs(self):
        lib = library.build([{'id': 'a'}], [], {'refreshed': '2026-11', 'gifs': [gif(1, new=True)]}, IST)
        self.assertEqual([g['id'] for g in lib['gifs']], ['giphy-1'])
        self.assertFalse(lib['gifs'][0]['new'])

    def test_new_templates_are_weighted_up_in_the_catalog(self):
        library.build  # noqa
        from src.config import save_json
        save_json(library.LIBRARY_FILE, {'refreshed': '2026-12', 'templates': [{'id': 'x', 'name': 'X', 'weight': 2.0, 'new': True}, {'id': 'y', 'name': 'Y', 'weight': 2.0}]})
        visual_memes.reset_cache()
        with mock.patch.object(visual_memes, 'live_catalog', return_value=[{'id': 'x', 'name': 'X live', 'weight': 2.0}]):
            catalog = {t['id']: t for t in visual_memes.catalog()}
        visual_memes.reset_cache()
        self.assertEqual(catalog['x']['weight'], 3.0)
        self.assertEqual(catalog['x']['name'], 'X live')
        self.assertIn('y', catalog)  # library fills in what the live feeds missed


class GifTests(unittest.TestCase):
    def test_library_gifs_are_used_first_trending_first_and_cooldown_respected(self):
        lib = [gif(1, pillars=['cricket']), gif(2, pillars=['food']), gif(3, pillars=['cricket'], trending=True), gif(4, pillars=['cricket']), gif(5, pillars=['cricket'], new=True)]
        with mock.patch.dict(os.environ, {'GIPHY_API_KEY': ''}):
            picked = gifs.search('cricket', avoid=['giphy-4'], rng=random.Random(1), library_gifs=lib)
        ids = [g['id'] for g in picked]
        self.assertEqual(ids[0], 'giphy-3')
        self.assertEqual(sorted(ids), ['giphy-1', 'giphy-3', 'giphy-5'])

    def test_collect_trending_merges_trending_and_pillar_searches(self):
        def get(url, timeout=None, params=None):
            return Resp(giphy_payload(['t1', 's1'] if url == gifs.GIPHY_TRENDING else ['s1', 'q-' + params['q'][:3]]))
        with mock.patch.dict(os.environ, {'GIPHY_API_KEY': 'k'}), mock.patch.object(gifs.requests, 'get', side_effect=get) as call:
            found = {g['id']: g for g in gifs.collect_trending(['World Cup final'])}
        self.assertLess(call.call_count, 40)
        self.assertTrue(found['giphy-t1']['trending'])
        self.assertTrue(found['giphy-s1']['trending'])
        self.assertIn('cricket', found['giphy-s1']['pillars'])

    def test_no_key_means_no_library_gifs(self):
        with mock.patch.dict(os.environ, {'GIPHY_API_KEY': ''}):
            self.assertEqual(gifs.collect_trending(['x']), [])
