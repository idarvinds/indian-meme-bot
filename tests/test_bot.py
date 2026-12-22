import os
import random
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from src import bot, store
from src.store import PILLARS
from src import telegram as tg

CFG = dict(store.DEFAULT_SETTINGS, pillars={p: 1.0 for p in store.PILLARS}, post_slots_ist=['13:00', '19:30', '21:30'])


class Recorder:
    def __init__(self):
        self.calls = []

    def ui(self, method, data):
        self.calls.append((method, data))
        return True

    def notify(self, text, chat_id=None):
        self.calls.append(('notify', text))

    def labels(self):
        return [d['reply_markup']['inline_keyboard'][0][0]['text'] for m, d in self.calls if m == 'editMessageReplyMarkup']


def candidate(cid, status='pending', kind='image', pillar='cricket', hours_old=1, **extra):
    c = {'id': cid, 'date': store.today(), 'created_at': store.iso(store.utc_now() - timedelta(hours=hours_old)), 'kind': kind, 'pillar': pillar,
         'status': status, 'topic': 'T ' + cid, 'caption': 'cap', 'panel_text': ['p'], 'template': {'id': 'tpl-' + cid, 'name': 'Tpl', 'panels': 1},
         'telegram_message_id': 100 + int(cid.split('_')[-1]), 'timely': True, 'media_path': 'generated/' + cid + '.jpg', 'public_url': 'https://x/' + cid}
    c.update(extra)
    return c


def tap(update_id, code, cid, message_id, user='42', chat='-100'):
    return {'update_id': update_id, 'callback_query': {'id': 'cb' + str(update_id), 'data': code + ':' + cid, 'from': {'id': int(user)},
                                                       'message': {'message_id': message_id, 'chat': {'id': int(chat)}}}}


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.rec = Recorder()
        self.patches = [
            mock.patch.object(store, 'CANDIDATES_FILE', d / 'candidates.json'),
            mock.patch.object(store, 'META_FILE', d / 'meta.json'),
            mock.patch.object(store, 'STATE_DIR', d),
            mock.patch.object(bot.library, 'LIBRARY_FILE', d / 'library.json'),
            mock.patch.object(bot, 'TELEGRAM_CHAT_ID', '-100'),
            mock.patch.object(tg, 'ui', self.rec.ui),
            mock.patch.object(tg, 'notify', self.rec.notify),
            mock.patch.dict(os.environ, {'TELEGRAM_MODERATOR_USER_ID': '42', 'INSTAGRAM_PUBLISH_ENABLED': 'true'}),
        ]
        for p in self.patches:
            p.start()
        self.st = store.Store()
        self.st.candidates = [candidate('meme_x_1'), candidate('meme_x_2', kind='reel', pillar='office')]
        self.engine = bot.Engine(self.st, CFG, random.Random(1))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_templates_stay_blocked_for_thirty_days(self):
        day = lambda n: (store.now_ist() - timedelta(days=n)).strftime('%Y-%m-%d')
        self.st.candidates = [
            dict(candidate('m_90'), date=day(31), template={'id': 'T-old'}),
            dict(candidate('m_91'), date=day(29), template={'id': 'T-a'}),
            dict(candidate('m_92'), date=day(10), template={'id': 'T-b'}, status='rejected'),
            dict(candidate('m_93'), date=day(2), template={'id': 'T-a'}),
            dict(candidate('m_94'), date=day(0), template={'id': 'T-d'}),
        ]
        self.assertEqual(self.st.recent_context()['template_ids'], ['T-b', 'T-a', 'T-d'])

    def test_save_keeps_a_month_of_history(self):
        day = lambda n: (store.now_ist() - timedelta(days=n)).strftime('%Y-%m-%d')
        self.st.candidates = [dict(candidate('m_' + str(i)), date=day(20)) for i in range(700)]
        self.st.save()
        self.assertEqual(len(store.Store().candidates), 700)

    def test_approve_queues_and_labels(self):
        self.engine.handle_updates([tap(1, 'a', 'meme_x_1', 101)])
        self.assertEqual(self.st.get('meme_x_1')['status'], 'approved')
        self.assertEqual(self.rec.labels(), ['✅ Approved · #1 in queue'])

    def test_reject_generates_replacement_in_same_pillar_and_kind_without_that_template(self):
        with mock.patch.object(self.engine, 'generate') as gen:
            self.engine.handle_updates([tap(1, 'r', 'meme_x_2', 102)])
        gen.assert_called_once_with('office', 'reel', exclude=['tpl-meme_x_2'])
        self.assertEqual(self.st.get('meme_x_2')['status'], 'rejected')

    def test_new_caption_keeps_template_and_source(self):
        self.st.get('meme_x_1')['source'] = {'title': 'IND win', 'link': 'https://n/1', 'feed': 'cricket_news'}
        with mock.patch.object(self.engine, 'generate') as gen:
            self.engine.handle_updates([tap(1, 'c', 'meme_x_1', 101)])
        args, kwargs = gen.call_args
        self.assertEqual(kwargs['templates'][0]['id'], 'tpl-meme_x_1')
        self.assertEqual(kwargs['sources'][0]['link'], 'https://n/1')
        self.assertIn('cap', kwargs['avoid_captions'])

    def test_legacy_buttons_still_work_and_duplicates_are_ignored(self):
        with mock.patch.object(self.engine, 'generate') as gen:
            self.engine.handle_updates([tap(7, 'reject', 'meme_x_1', 101), tap(7, 'reject', 'meme_x_1', 101)])
        self.assertEqual(gen.call_count, 1)

    def test_other_users_and_wrong_message_are_ignored(self):
        self.engine.handle_updates([tap(1, 'a', 'meme_x_1', 101, user='99'), tap(2, 'a', 'meme_x_1', 999)])
        self.assertEqual(self.st.get('meme_x_1')['status'], 'pending')

    def test_unreachable_media_requests_a_pages_redeploy_and_stays_queued(self):
        c = self.st.get('meme_x_1')
        c['status'] = 'approved'
        flag = store.STATE_DIR / 'redeploy'
        with mock.patch.object(self.engine, 'media_url', return_value=None), mock.patch.object(bot, 'ig_publish') as pub, \
                mock.patch.object(bot, 'publishing_enabled', return_value=True):
            self.assertFalse(self.engine.publish(c))
            self.assertTrue(flag.exists())
            flag.unlink()
            self.assertFalse(self.engine.publish(c))
            self.assertFalse(flag.exists())  # attempt 2: no redeploy
            self.assertFalse(self.engine.publish(c))
            self.assertTrue(flag.exists())  # attempt 3: again
        pub.assert_not_called()
        self.assertEqual(c['status'], 'approved')

    def test_post_now_publishes_immediately(self):
        with mock.patch.object(self.engine, 'media_url', return_value='https://x/1.jpg'), mock.patch.object(bot, 'ig_publish', return_value='IG1') as pub, \
                mock.patch.object(bot, 'crosspost', return_value={}):
            self.engine.handle_updates([tap(1, 'n', 'meme_x_1', 101)])
        pub.assert_called_once()
        self.assertEqual(self.st.get('meme_x_1')['status'], 'posted')
        self.assertEqual(self.st.get('meme_x_1')['ig_media_id'], 'IG1')

    def test_crosspost_runs_after_instagram_and_labels_results(self):
        with mock.patch.object(self.engine, 'media_url', return_value='https://x/1.jpg'), mock.patch.object(bot, 'ig_publish', return_value='IG1'), \
                mock.patch.object(bot, 'crosspost', return_value={'facebook': {'id': 'F1'}, 'x': {'error': 'no credits'}}) as cross:
            self.assertTrue(self.engine.publish(self.st.get('meme_x_1')))
        c = self.st.get('meme_x_1')
        self.assertEqual(c['status'], 'posted')
        self.assertEqual(c['crossposts']['facebook'], {'id': 'F1'})
        self.assertTrue(cross.call_args.args[1] == 'https://x/1.jpg')
        self.assertTrue(any('X failed' in str(d) and 'no credits' in str(d) for m, d in self.rec.calls if m == 'notify'))
        self.assertIn('IG ✓ · FB ✓ · X ✗', self.rec.labels()[-1])

    def test_instagram_failure_means_no_crosspost(self):
        with mock.patch.object(self.engine, 'media_url', return_value='https://x/1.jpg'), mock.patch.object(bot, 'ig_publish', side_effect=RuntimeError('ig down')), \
                mock.patch.object(bot, 'crosspost') as cross:
            self.assertFalse(self.engine.publish(self.st.get('meme_x_1')))
        cross.assert_not_called()

    def test_queue_order_urgent_then_timely_then_evergreen_and_alternates_kind(self):
        self.st.candidates = [
            candidate('meme_x_1', 'approved', timely=False, approved_at='1'),
            candidate('meme_x_2', 'approved', approved_at='2'),
            candidate('meme_x_3', 'approved', kind='reel', approved_at='3'),
            candidate('meme_x_4', 'posted', posted_at='z'),
        ]
        self.assertEqual([c['id'] for c in self.st.queue()], ['meme_x_2', 'meme_x_3', 'meme_x_1'])
        self.assertEqual(self.engine.pick_next()['id'], 'meme_x_3')  # last post was an image
        self.st.get('meme_x_1')['urgent'] = True
        self.assertEqual(self.engine.pick_next()['id'], 'meme_x_1')

    def test_slot_publishes_once_and_only_inside_its_window(self):
        self.st.candidates = [candidate('meme_x_1', 'approved'), candidate('meme_x_2', 'approved')]
        fake_now = store.now_ist().replace(hour=19, minute=40)
        with mock.patch.object(bot, 'now_ist', return_value=fake_now), mock.patch.object(self.engine, 'publish', return_value=True) as pub:
            self.engine.publish_due_slot()
            self.engine.publish_due_slot()
        self.assertEqual(pub.call_count, 1)  # 13:00 is >3h old so skipped; 21:30 isn't due yet
        self.assertEqual(self.st.day()['slots_done'], ['19:30'])

    def test_missed_slots_are_not_posted_in_a_burst(self):
        self.st.candidates = [candidate('meme_x_' + str(i), 'approved') for i in range(1, 4)]
        fake_now = store.now_ist().replace(hour=23, minute=59)
        with mock.patch.object(bot, 'now_ist', return_value=fake_now), mock.patch.object(self.engine, 'publish', return_value=True) as pub:
            for _ in range(3):
                self.engine.publish_due_slot()
        self.assertEqual(pub.call_count, 1)  # only 21:30 is within the 3-hour grace window

    def test_late_slot_keeps_its_window_after_midnight(self):
        self.st.candidates = [candidate('meme_x_1', 'approved'), candidate('meme_x_2', 'approved')]
        now = store.now_ist()
        self.st.meta['previous_day'] = {'date': (now - timedelta(days=1)).strftime('%Y-%m-%d'), 'slots_done': ['13:00', '19:30'], 'notices': []}
        with mock.patch.object(bot, 'now_ist', return_value=now.replace(hour=0, minute=20)), mock.patch.object(self.engine, 'publish', return_value=True) as pub:
            self.engine.publish_due_slot()
            self.engine.publish_due_slot()
        self.assertEqual(pub.call_count, 1)
        self.assertIn('21:30', self.st.meta['previous_day']['slots_done'])
        with mock.patch.object(bot, 'now_ist', return_value=now.replace(hour=1, minute=0)), mock.patch.object(self.engine, 'publish', return_value=True) as pub:
            self.st.meta['previous_day']['slots_done'].remove('21:30')
            self.engine.publish_due_slot()
        pub.assert_not_called()  # 21:30 + 3h has passed

    def test_posting_queue_mixes_topics(self):
        now = store.iso()
        self.st.candidates = [
            candidate('meme_x_1', 'posted', pillar='cricket', posted_at=now),
            candidate('meme_x_2', 'posted', pillar='family', posted_at=store.iso(store.utc_now() - timedelta(days=3))),
            candidate('meme_x_3', 'approved', pillar='cricket', approved_at='1'),
            candidate('meme_x_4', 'approved', pillar='family', approved_at='2'),
            candidate('meme_x_5', 'approved', pillar='food', approved_at='3'),
        ]
        self.assertEqual(self.engine.pick_next()['id'], 'meme_x_5')  # never posted food beats family (3 days ago) and cricket (just posted)
        self.st.get('meme_x_5')['status'] = 'rejected'
        self.assertEqual(self.engine.pick_next()['id'], 'meme_x_4')
        self.st.get('meme_x_4')['status'] = 'rejected'
        self.assertEqual(self.engine.pick_next()['id'], 'meme_x_3')  # only cricket left: still posts
        self.st.get('meme_x_3')['urgent'] = True
        self.assertEqual(self.engine.pick_next()['id'], 'meme_x_3')

    def test_batch_reserves_a_slot_for_the_least_used_topic_and_respects_bans(self):
        self.st.candidates = [candidate('meme_x_' + str(i), pillar=p) for i, p in enumerate(PILLARS) if p != 'regional']
        self.engine.topic_prefs()['banned'].append('cricket')
        for _ in range(20):
            chosen = self.engine.choose_pillars(6)
            self.assertEqual(chosen[0], 'regional')
            self.assertNotIn('cricket', chosen)
            self.assertEqual(len(set(chosen)), 6)

    def test_learned_weights_are_kept_between_half_and_double(self):
        self.st.meta['learned_pillars'] = {'family': 5.0, 'food': 0.1}
        self.engine.topic_prefs()['boosted'].append('family')
        w = self.engine.pillar_weights()
        self.assertAlmostEqual(w['family'], CFG['pillars']['family'] * 2.0)
        self.assertAlmostEqual(w['food'], CFG['pillars']['food'] * 0.5)

    def test_topic_commands(self):
        said = []
        with mock.patch.object(bot.tg, 'notify', side_effect=lambda text, chat=None: said.append(text)):
            self.engine.handle_message({'from': {'id': 42}, 'chat': {'id': 42}, 'text': '/ban food'})
            self.engine.handle_message({'from': {'id': 42}, 'chat': {'id': 42}, 'text': '/boost office'})
            self.engine.handle_message({'from': {'id': 42}, 'chat': {'id': 42}, 'text': '/ban wedding buffets'})
            self.engine.handle_message({'from': {'id': 42}, 'chat': {'id': 42}, 'text': '/topics'})
            self.engine.handle_message({'from': {'id': 42}, 'chat': {'id': 42}, 'text': '/unban food'})
            self.engine.handle_message({'from': {'id': 42}, 'chat': {'id': 42}, 'text': '/ban politics'})
        prefs = self.engine.topic_prefs()
        self.assertEqual(prefs['banned'], [])
        self.assertEqual(prefs['boosted'], ['office'])
        self.assertEqual(prefs['banned_angles'], ['wedding buffets'])
        self.assertIn('Topics, last 7 days', said[3])
        self.assertIn('Unknown topic', said[-1])

    def test_monthly_angles_fall_back_to_the_calendar(self):
        now = store.now_ist().replace(month=12, day=31)
        with mock.patch.object(bot.generator, 'ask_json', side_effect=RuntimeError('quota')):
            angles = self.engine.write_monthly_angles(now, ['x'])
        self.assertTrue(angles)
        self.assertTrue(all(a['month'] == str(now.year + 1) + '-01' for a in angles))
        with mock.patch.object(bot.generator, 'ask_json', return_value={'angles': [{'pillar': 'office', 'angle': 'Budget day at work'}]}):
            self.assertEqual(self.engine.write_monthly_angles(now.replace(day=5), [])[0]['month'], now.strftime('%Y-%m'))

    def test_generate_writes_around_a_fresh_angle_and_records_it(self):
        idea = {'topic': 'Notice period', 'caption': 'cap', 'panel_text': ['a'], 'hashtags': [], 'template': {'id': 't', 'name': 'T', 'panels': 1}, 'timely': False}
        self.st.candidates = [candidate('meme_x_1', pillar='office', angle=bot.topics.ANGLES['office'][0])]
        with mock.patch.object(bot.generator, 'ask_gemini', return_value=idea) as ask, mock.patch.object(bot.generator, 'render_meme'), \
                mock.patch.object(bot.tg, 'send_candidate', return_value=500), mock.patch.object(bot.library, 'load', return_value={}), \
                mock.patch.object(self.engine, 'signals', return_value={}):
            c = self.engine.generate('office')
        angle = ask.call_args.kwargs['angle']
        self.assertIn(angle, bot.topics.ANGLES['office'][1:])
        self.assertEqual(c['angle'], angle)

    def test_video_to_picture_ratio_is_seventy_thirty(self):
        self.st.candidates = []
        self.assertEqual(self.engine.gif_count(6), 4)  # 4.2 rounds to 4 videos, 2 pictures
        made = []
        for n in (6, 3, 2, 1, 6, 3):
            gifs_n = self.engine.gif_count(n)
            for i in range(n):
                self.st.candidates.append(candidate('meme_y_' + str(len(self.st.candidates)), kind='reel' if i < gifs_n else 'image'))
            made.append(gifs_n)
        share = sum(1 for c in self.st.candidates if c['kind'] == 'reel') / len(self.st.candidates)
        self.assertAlmostEqual(share, 0.7, delta=0.05)

    def test_posting_keeps_seventy_percent_videos(self):
        t = lambda d: store.iso(store.utc_now() - timedelta(days=d))
        self.st.candidates = [candidate('meme_z_' + str(i), 'posted', kind='reel' if i < 6 else 'image', pillar='office', posted_at=t(5 + i)) for i in range(10)]
        self.st.candidates += [candidate('meme_z_20', 'approved', kind='image', pillar='food', approved_at='1'),
                               candidate('meme_z_21', 'approved', kind='reel', pillar='college', approved_at='2')]
        self.assertEqual(self.engine.pick_next()['id'], 'meme_z_21')  # 6/10 videos < 70%: post the video
        for i in range(3):
            self.st.candidates[i]['kind'] = 'reel'
        self.st.candidates[6]['kind'] = 'reel'
        self.assertEqual(self.engine.pick_next()['id'], 'meme_z_20')  # 7/10 already videos: picture

    def test_stale_memes_expire(self):
        self.st.candidates = [candidate('meme_x_1', hours_old=40), candidate('meme_x_2', 'approved', hours_old=50), candidate('meme_x_3', 'approved', hours_old=50, timely=False)]
        self.engine.expire()
        self.assertEqual([c['status'] for c in self.st.candidates], ['expired', 'expired', 'approved'])

    def test_learning_boosts_pillars_that_get_shared(self):
        posted = []
        for i in range(8):
            pillar = 'cricket' if i % 2 else 'office'
            likes = 10 if pillar == 'cricket' else 2
            posted.append(candidate('meme_x_' + str(i + 1), 'posted', pillar=pillar, posted_at=store.iso(), insights_72h={'score': 1, 'reach': 100, 'likes': likes}))
        self.st.candidates = posted
        self.engine.learn()
        learned = self.st.meta['learned_pillars']
        self.assertGreater(learned['cricket'], 1.0)
        self.assertLess(learned['office'], 1.0)

    def test_learning_ignores_posts_almost_nobody_saw(self):
        posted = [candidate('meme_x_' + str(i + 1), 'posted', pillar='family' if i == 0 else 'office', posted_at=store.iso(),
                            insights_72h={'score': 1000, 'reach': 1, 'likes': 1} if i == 0 else {'score': 1, 'reach': 120, 'likes': 2}) for i in range(6)]
        self.st.candidates = posted
        self.engine.learn()
        self.assertNotIn('family', self.st.meta['learned_pillars'])

    def test_batch_mixes_pillars_and_kinds(self):
        self.st.candidates = []
        made = []
        with mock.patch.object(self.engine, 'generate', side_effect=lambda p, k: made.append((p, k)) or True):
            self.engine.batch(6, announce=False)
        self.assertEqual(len({p for p, _ in made}), 6)
        self.assertEqual(sum(k == 'reel' for _, k in made), 4)  # 70:30 video:picture (4.2 rounds to 4)

    def test_commands(self):
        msg = lambda text: {'update_id': hash(text) % 10000, 'message': {'from': {'id': 42}, 'chat': {'id': 42}, 'text': text}}
        with mock.patch.object(self.engine, 'batch') as batch:
            self.engine.handle_updates([msg('/more 2')])
        batch.assert_called_once_with(2, announce=False)
        self.engine.handle_updates([msg('/pause')])
        self.assertTrue(self.st.meta['paused'])
        with mock.patch.object(self.engine, 'batch') as batch:
            self.engine.duties()
        batch.assert_not_called()

    def test_commands_posted_in_own_channel_work_and_other_channels_are_ignored(self):
        post = lambda uid, chat, text: {'update_id': uid, 'channel_post': {'chat': {'id': chat, 'type': 'channel'}, 'sender_chat': {'id': chat}, 'text': text}}
        with mock.patch.object(bot.tg, 'TELEGRAM_CHAT_ID', '-1001'), mock.patch.object(self.engine, 'batch') as batch:
            self.engine.handle_updates([post(901, -1002, '/more 2')])
            batch.assert_not_called()
            self.engine.handle_updates([post(902, -1001, '/more 2')])
        batch.assert_called_once_with(2, announce=False)

    def test_generation_failure_is_counted_and_reported(self):
        with mock.patch.object(bot.generator, 'collect_signals', side_effect=RuntimeError('feeds down')):
            self.assertIsNone(self.engine.generate('cricket', 'image'))
        self.assertEqual(self.st.day()['errors'], 1)
        self.assertTrue(any('feeds down' in str(d) for m, d in self.rec.calls if m == 'notify'))


class MigrationTests(unittest.TestCase):
    def test_pending_legacy_candidate_keeps_working(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            store.save_json(d / 'state.json', {'date': store.today(), 'status': 'pending', 'current_candidate': {'id': 'meme_old_3', 'topic': 'x', 'telegram_message_id': 55, 'template': {'id': '1', 'name': 'Change My Mind'}}})
            store.save_json(d / 'history.json', [{'id': 'meme_old_1', 'date': '2026-11-01', 'topic': 'a', 'template_id': '181913649', 'template_name': 'Drake', 'status': 'expired'}])
            with mock.patch.object(store, 'STATE_DIR', d), mock.patch.object(store, 'CANDIDATES_FILE', d / 'c.json'), mock.patch.object(store, 'META_FILE', d / 'm.json'):
                st = store.Store()
                self.assertEqual(st.get('meme_old_3')['status'], 'pending')
                self.assertEqual(st.get('meme_old_1')['template']['id'], '181913649')
                st.save()
                self.assertFalse((d / 'state.json').exists())


if __name__ == '__main__':
    unittest.main()
