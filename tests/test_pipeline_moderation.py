import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import pipeline


class FakeTelegram:
    """Scripted Telegram: hands out queued updates and records every call."""

    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = []

    def __call__(self, method, data, timeout=35):
        self.calls.append((method, dict(data)))
        if method == 'getWebhookInfo':
            return {}
        if method == 'getUpdates':
            if data.get('limit') == 1:
                return []
            return self.batches.pop(0) if self.batches else []
        return True


def callback(update_id, action, candidate_id, message_id, user='42', chat='-100'):
    return {'update_id': update_id, 'callback_query': {'id': 'cb' + str(update_id), 'data': action + ':' + candidate_id, 'from': {'id': int(user)}, 'message': {'message_id': message_id, 'chat': {'id': int(chat)}}}}


class ModerationLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(pipeline, 'STATE', d / 'state.json'),
            mock.patch.object(pipeline, 'REJECTED', d / 'rejected.json'),
            mock.patch.object(pipeline, 'HISTORY', d / 'history.json'),
            mock.patch.object(pipeline, 'TELEGRAM_CHAT_ID', '-100'),
            mock.patch.object(pipeline, 'TELEGRAM_BOT_TOKEN', 'token'),
            mock.patch.dict(os.environ, {'TELEGRAM_MODERATOR_USER_ID': '42'}),
        ]
        for p in self.patches:
            p.start()
        self.candidate = {'id': 'meme_x_1', 'topic': 'Old topic', 'telegram_message_id': 38, 'template': {'id': '181913649', 'name': 'Drake Hotline Bling'}}
        pipeline.save_json(pipeline.STATE, {'date': pipeline.today(), 'attempts': 1, 'rejected': [], 'status': 'pending', 'current_candidate': self.candidate})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def fake_generate(self):
        state = pipeline.load_json(pipeline.STATE, {})
        self.generate_inputs.append(list(state.get('rejected', [])))
        n = state['attempts'] + 1
        state.update(status='pending', attempts=n, current_candidate={'id': 'meme_x_' + str(n), 'topic': 'New', 'telegram_message_id': 100 + n, 'template': {'id': 'in-paisa-laya', 'name': 'Paisa laya'}})
        pipeline.save_json(pipeline.STATE, state)
        return state

    def test_reject_regenerates_immediately_then_approve_ends_loop(self):
        # Update IDs far BELOW the old stored offset (711578781): Telegram re-randomises
        # IDs after a quiet week. These must still be seen.
        fake = FakeTelegram([[callback(5000, 'reject', 'meme_x_1', 38)], [callback(5001, 'approve', 'meme_x_2', 102)]])
        self.generate_inputs = []
        with mock.patch.object(pipeline, 'telegram', fake), mock.patch.object(pipeline, 'generate', side_effect=self.fake_generate):
            state = pipeline.run(listen_seconds=600)
        self.assertEqual(state['status'], 'approved_pending_instagram')
        self.assertEqual(state['approved_candidate']['id'], 'meme_x_2')
        self.assertEqual(self.generate_inputs[0][0]['template_name'], 'Drake Hotline Bling')  # rejected template passed on
        polls = [d for m, d in fake.calls if m == 'getUpdates' and d.get('limit') != 1]
        self.assertNotIn('offset', polls[0])  # never trusts a stale stored offset
        self.assertEqual(polls[1]['offset'], 5001)
        self.assertIn(('getUpdates', {'offset': 5002, 'timeout': 0, 'limit': 1}), fake.calls)  # confirmed
        answers = [d['text'] for m, d in fake.calls if m == 'answerCallbackQuery']
        self.assertTrue(answers[0].startswith('Rejected'))
        history = pipeline.load_json(pipeline.HISTORY, [])
        self.assertEqual([h['status'] for h in history], ['rejected', 'approved'])

    def test_click_from_other_user_is_ignored(self):
        fake = FakeTelegram([[callback(7, 'reject', 'meme_x_1', 38, user='99')]])
        with mock.patch.object(pipeline, 'telegram', fake), mock.patch.object(pipeline, 'generate') as gen:
            state = pipeline.run(listen_seconds=0)
        gen.assert_not_called()
        self.assertEqual(state['status'], 'pending')

    def test_generation_failure_is_reported_and_retried_not_fatal(self):
        state = pipeline.load_json(pipeline.STATE, {})
        state.update(status='rejected', current_candidate=None)
        pipeline.save_json(pipeline.STATE, state)
        fake = FakeTelegram([])
        with mock.patch.object(pipeline, 'telegram', fake), mock.patch.object(pipeline.generator, 'collect_signals', side_effect=RuntimeError('feeds down')):
            result = pipeline.generate()
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(result['errors'], 1)
        self.assertTrue(any(m == 'sendMessage' and 'feeds down' in d['text'] for m, d in fake.calls))
        self.assertTrue(pipeline.should_continue())


class RecentContextTests(unittest.TestCase):
    def test_recent_templates_and_topics(self):
        today = pipeline.today()
        history = [{'template_id': str(i), 'topic': 'old', 'date': '2020-01-01'} for i in range(20)] + [{'template_id': 'drake', 'topic': 'Stock market rally', 'date': today}]
        context = pipeline.recent_context(history)
        self.assertEqual(len(context['template_ids']), pipeline.RECENT_TEMPLATE_WINDOW)
        self.assertIn('drake', context['template_ids'])
        self.assertEqual(context['topics'], ['Stock market rally'])


if __name__ == '__main__':
    unittest.main()
