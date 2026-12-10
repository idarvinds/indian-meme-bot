import unittest
from unittest import mock

import requests

from src import bot, telegram as tg


class Ok:
    def json(self):
        return {'ok': True, 'result': {'url': 'https://w.example/telegram'}}


class TelegramRetryTests(unittest.TestCase):
    def setUp(self):
        self.p = mock.patch.object(tg, 'TELEGRAM_BOT_TOKEN', 'tok')
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_blip_is_retried(self):
        waits = []
        with mock.patch.object(tg.requests, 'post', side_effect=[requests.ConnectionError(), Ok()]):
            self.assertEqual(tg.call('getWebhookInfo', {}, sleep=waits.append)['url'], 'https://w.example/telegram')
        self.assertEqual(waits, [2])

    def test_gives_up_after_retries(self):
        waits = []
        with mock.patch.object(tg.requests, 'post', side_effect=requests.ConnectionError()):
            with self.assertRaisesRegex(RuntimeError, 'network request failed'):
                tg.call('getWebhookInfo', {}, sleep=waits.append)
        self.assertEqual(waits, [2, 6])

    def test_worker_url_falls_back_to_config_when_telegram_unreachable(self):
        with mock.patch.object(bot.tg, 'call', side_effect=RuntimeError('Telegram network request failed: getWebhookInfo')):
            self.assertEqual(bot.worker_url(), bot.configured_worker_url())
        self.assertTrue(bot.configured_worker_url().startswith('https://'))

    def test_worker_url_from_webhook(self):
        with mock.patch.object(bot.tg, 'call', return_value={'url': 'https://w.example/telegram'}):
            self.assertEqual(bot.worker_url(), 'https://w.example')
