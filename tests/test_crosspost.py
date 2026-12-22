import os
import tempfile
import unittest
from unittest import mock

from src import crosspost as cp

FB_ENV = {'FACEBOOK_PUBLISH_ENABLED': 'true', 'FACEBOOK_PAGE_ID': '123', 'FACEBOOK_PAGE_ACCESS_TOKEN': 'fbtok'}
X_ENV = {'X_PUBLISH_ENABLED': 'true', 'X_API_KEY': 'ck', 'X_API_SECRET': 'cs', 'X_ACCESS_TOKEN': 'at', 'X_ACCESS_TOKEN_SECRET': 'ats'}


class Resp:
    def __init__(self, payload, ok=True, status=200):
        self.payload, self.ok, self.status_code, self.text = payload, ok, status, str(payload)

    def json(self):
        return self.payload


class OAuthTests(unittest.TestCase):
    def test_matches_twitters_published_signature_example(self):
        header = cp.oauth1_header(
            'POST', 'https://api.twitter.com/1.1/statuses/update.json?include_entities=true',
            'xvz1evFS4wEEPTGEFPHBog', 'kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw',
            '370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb', 'LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE',
            form={'status': 'Hello Ladies + Gentlemen, a signed OAuth request!'},
            nonce='kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg', timestamp=1318622958)
        self.assertIn('oauth_signature="hCtSmYh%2BiHYCEqBWrE7C7hYmtUk%3D"', header)

    def test_long_caption_keeps_joke_and_as_many_hashtags_as_fit(self):
        caption = ('Joke line ' * 25).strip() + '\n\n#desimemes #cricket #relatable'
        text = cp.x_text(caption)
        self.assertLessEqual(len(text), 280)
        self.assertTrue(text.startswith('Joke line'))
        self.assertEqual(cp.x_text('short\n\n#a'), 'short\n\n#a')


class FacebookTests(unittest.TestCase):
    def setUp(self):
        cp._PAGE_TOKENS.clear()
        self.p = mock.patch.object(cp, 'page_token', side_effect=lambda page=None, token=None: token)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_photo_posts_url_and_caption(self):
        with mock.patch.dict(os.environ, FB_ENV), mock.patch.object(cp.requests, 'post', return_value=Resp({'id': 'p1', 'post_id': '123_9'})) as post:
            self.assertEqual(cp.facebook_publish({'kind': 'image', 'caption': 'hi'}, 'https://x/i.jpg'), '123_9')
        url, = post.call_args.args
        self.assertTrue(url.endswith('/123/photos'))
        self.assertEqual(post.call_args.kwargs['data']['url'], 'https://x/i.jpg')
        self.assertEqual(post.call_args.kwargs['data']['message'], 'hi')

    def test_reel_runs_start_upload_finish(self):
        calls = []

        def post(url, data=None, headers=None, timeout=None):
            calls.append((url, data, headers))
            if data and data.get('upload_phase') == 'start':
                return Resp({'video_id': 'v9', 'upload_url': 'https://rupload.facebook.com/video-upload/v9'})
            return Resp({'success': True})
        with mock.patch.dict(os.environ, FB_ENV), mock.patch.object(cp.requests, 'post', side_effect=post), \
                mock.patch.object(cp.requests, 'get', return_value=Resp({'status': {'video_status': 'ready'}})):
            self.assertEqual(cp.facebook_publish({'kind': 'reel', 'caption': 'hi'}, 'https://x/v.mp4', sleep=lambda s: None), 'v9')
        self.assertEqual(calls[1][2]['file_url'], 'https://x/v.mp4')
        self.assertEqual(calls[2][1]['video_state'], 'PUBLISHED')

    def test_error_text_never_contains_the_token(self):
        with mock.patch.dict(os.environ, FB_ENV), mock.patch.object(cp.requests, 'post', return_value=Resp({'error': {'message': 'bad fbtok'}}, ok=False, status=400)):
            result = cp.crosspost({'kind': 'image', 'caption': 'x'}, 'https://x/i.jpg', '')
        self.assertNotIn('fbtok', result['facebook']['error'])


class XTests(unittest.TestCase):
    def test_video_chunked_upload_then_post(self):
        seen = []

        def request(method, url, headers=None, timeout=None, **kw):
            seen.append((method, url.split('/2/')[1]))
            self.assertTrue(headers['Authorization'].startswith('OAuth '))
            if url.endswith('/initialize'):
                return Resp({'data': {'id': 'm1'}})
            if url.endswith('/finalize'):
                return Resp({'data': {'id': 'm1', 'processing_info': {'state': 'pending', 'check_after_secs': 1}}})
            if 'command=STATUS' in url:
                return Resp({'data': {'processing_info': {'state': 'succeeded'}}})
            if url.endswith('/tweets'):
                self.assertEqual(kw['json']['media']['media_ids'], ['m1'])
                return Resp({'data': {'id': 't1'}})
            return Resp({})
        with tempfile.NamedTemporaryFile(suffix='.mp4') as f:
            f.write(b'x' * (cp.X_CHUNK + 10))
            f.flush()
            with mock.patch.dict(os.environ, X_ENV), mock.patch.object(cp.requests, 'request', side_effect=request):
                self.assertEqual(cp.x_publish({'kind': 'reel', 'caption': 'lol'}, f.name, sleep=lambda s: None), 't1')
        self.assertEqual([u for _, u in seen], ['media/upload/initialize', 'media/upload/m1/append', 'media/upload/m1/append',
                                                'media/upload/m1/finalize', 'media/upload?command=STATUS&media_id=m1', 'tweets'])

    def test_disabled_without_variable_or_keys(self):
        with mock.patch.dict(os.environ, dict(X_ENV, X_PUBLISH_ENABLED='')):
            self.assertFalse(cp.x_enabled())
        with mock.patch.dict(os.environ, dict(X_ENV, X_API_SECRET='')):
            self.assertFalse(cp.x_enabled())


class IsolationTests(unittest.TestCase):
    def test_one_platform_failing_does_not_stop_the_other(self):
        with mock.patch.dict(os.environ, dict(FB_ENV, **X_ENV)), \
                mock.patch.object(cp, 'facebook_publish', side_effect=RuntimeError('fb down')), \
                mock.patch.object(cp, 'x_publish', return_value='t1'), tempfile.NamedTemporaryFile() as f:
            result = cp.crosspost({'kind': 'image', 'caption': 'x'}, 'https://x/i.jpg', f.name)
        self.assertEqual(result, {'facebook': {'error': 'fb down'}, 'x': {'id': 't1'}})


if __name__ == '__main__':
    unittest.main()


class PageTokenTests(unittest.TestCase):
    def setUp(self):
        cp._PAGE_TOKENS.clear()

    def test_user_token_is_exchanged_for_the_page_token(self):
        def get(url, params=None, timeout=None):
            if url.endswith('/me'):
                return Resp({'id': '555'})
            return Resp({'access_token': 'PAGETOKEN', 'id': '123'})
        with mock.patch.object(cp.requests, 'get', side_effect=get) as call:
            self.assertEqual(cp.page_token('123', 'usertoken'), 'PAGETOKEN')
            self.assertEqual(cp.page_token('123', 'usertoken'), 'PAGETOKEN')
        self.assertEqual(call.call_count, 2)  # cached
        self.assertNotIn('PAGETOKEN', cp._redact('oops PAGETOKEN'))

    def test_page_token_is_kept(self):
        with mock.patch.object(cp.requests, 'get', return_value=Resp({'id': '123'})):
            self.assertEqual(cp.page_token('123', 'pagetoken'), 'pagetoken')
