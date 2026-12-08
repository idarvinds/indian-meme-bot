import unittest
from unittest import mock

from src import gifs, instagram_publisher as ig, reels


class FakeResponse:
    def __init__(self, payload, ok=True, status=200):
        self.payload, self.ok, self.status_code, self.text = payload, ok, status, ''

    def json(self):
        return self.payload


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.p = [mock.patch.object(ig, 'INSTAGRAM_ACCESS_TOKEN', 'tok'), mock.patch.object(ig, 'INSTAGRAM_USER_ID', '17')]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def test_reel_is_published_as_reels_after_processing(self):
        posts = []

        def post(url, data=None, timeout=None):
            posts.append((url, dict(data)))
            return FakeResponse({'id': 'C1'} if url.endswith('/media') else {'id': 'M1'})
        statuses = iter([{'status_code': 'IN_PROGRESS'}, {'status_code': 'FINISHED'}])
        with mock.patch.object(ig.requests, 'post', side_effect=post), mock.patch.object(ig.requests, 'get', side_effect=lambda *a, **k: FakeResponse(next(statuses))):
            media_id = ig.publish({'kind': 'reel', 'caption': 'hi'}, 'https://x/v.mp4', sleep=lambda s: None)
        self.assertEqual(media_id, 'M1')
        self.assertEqual(posts[0][1]['media_type'], 'REELS')
        self.assertEqual(posts[0][1]['video_url'], 'https://x/v.mp4')
        self.assertEqual(posts[1][1]['creation_id'], 'C1')

    def test_processing_error_is_raised_and_token_redacted(self):
        with mock.patch.object(ig.requests, 'post', return_value=FakeResponse({'error': {'message': 'bad tok'}}, ok=False, status=400)):
            with self.assertRaisesRegex(RuntimeError, r'\[REDACTED\]'):
                ig.publish({'kind': 'image', 'caption': 'x'}, 'https://x/i.jpg')

    def test_engagement_score_favours_shares_and_saves(self):
        self.assertGreater(ig.engagement_score({'reach': 1000, 'shares': 10}), ig.engagement_score({'reach': 1000, 'likes': 30}))


class GifTests(unittest.TestCase):
    def test_parse_keeps_safe_reasonable_clips(self):
        payload = {'data': [
            {'id': 'a', 'title': 'Shah Rukh Khan GIF', 'rating': 'g', 'images': {'original': {'mp4': 'https://media2.giphy.com/a.mp4?cid=1', 'width': '480', 'height': '270', 'frames': '40'}}},
            {'id': 'b', 'title': 'Spicy', 'rating': 'r', 'images': {'original': {'mp4': 'https://media.giphy.com/b.mp4', 'width': '480', 'height': '270'}}},
            {'id': 'c', 'title': 'Tiny', 'rating': 'g', 'images': {'original': {'mp4': 'https://media.giphy.com/c.mp4', 'width': '100', 'height': '80'}}},
        ]}
        parsed = gifs.parse_results(payload)
        self.assertEqual([t['id'] for t in parsed], ['giphy-a'])
        self.assertEqual(parsed[0]['name'], 'Shah Rukh Khan')
        self.assertEqual(parsed[0]['video_url'], 'https://media2.giphy.com/a.mp4')

    def test_no_key_means_no_gifs(self):
        with mock.patch.dict('os.environ', {'GIPHY_API_KEY': ''}):
            self.assertEqual(gifs.search('cricket'), [])


class ReelLayoutTests(unittest.TestCase):
    def test_clip_fits_band_and_loops_to_target(self):
        w, h, x, y = reels.clip_box(480, 270)
        self.assertEqual((w, x), (1080, 0))
        self.assertTrue(reels.CLIP_TOP <= y and y + h <= reels.CLIP_BOTTOM)
        self.assertEqual(reels.loop_seconds(2.0, 7), 8.0)
        self.assertEqual(reels.loop_seconds(30, 7), reels.MAX_SECONDS)

    def test_clip_from_unknown_host_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'not allowed'):
            reels.download_clip('https://evil.example/x.mp4', '/tmp/x.mp4')


if __name__ == '__main__':
    unittest.main()


class RouteTests(unittest.TestCase):
    def setUp(self):
        ig._page_ig_cache.clear()
        self.p = [mock.patch.object(ig, 'INSTAGRAM_ACCESS_TOKEN', 'igtok'), mock.patch.object(ig, 'INSTAGRAM_USER_ID', '17'),
                  mock.patch.dict(ig.os.environ, {'FACEBOOK_PAGE_ID': 'P1', 'FACEBOOK_PAGE_ACCESS_TOKEN': 'pagetok'})]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def test_page_token_route_is_used_first(self):
        posts = []

        def get(url, params=None, timeout=None):
            if url.endswith('/P1'):
                return FakeResponse({'instagram_business_account': {'id': '99'}})
            return FakeResponse({'status_code': 'FINISHED'})

        def post(url, data=None, timeout=None):
            posts.append((url, dict(data)))
            return FakeResponse({'id': 'C1'} if url.endswith('/media') else {'id': 'M1'})
        with mock.patch.object(ig.requests, 'get', side_effect=get), mock.patch.object(ig.requests, 'post', side_effect=post):
            self.assertEqual(ig.publish({'kind': 'image', 'caption': 'x'}, 'https://x/i.jpg'), 'M1')
        self.assertTrue(posts[0][0].startswith(ig.FB_GRAPH + '/99/media'))
        self.assertEqual(posts[0][1]['access_token'], 'pagetok')

    def test_falls_back_to_instagram_token_and_redacts_both(self):
        posts = []

        def get(url, params=None, timeout=None):
            if url.endswith('/P1'):
                return FakeResponse({'instagram_business_account': {'id': '99'}})
            return FakeResponse({'status_code': 'FINISHED'})

        def post(url, data=None, timeout=None):
            posts.append(url)
            if url.startswith(ig.FB_GRAPH):
                return FakeResponse({'error': {'message': 'no permission for pagetok'}}, ok=False, status=403)
            return FakeResponse({'id': 'C1'} if url.endswith('/media') else {'id': 'M2'})
        with mock.patch.object(ig.requests, 'get', side_effect=get), mock.patch.object(ig.requests, 'post', side_effect=post):
            self.assertEqual(ig.publish({'kind': 'image', 'caption': 'x'}, 'https://x/i.jpg'), 'M2')
        self.assertTrue(posts[-1].startswith(ig.GRAPH_API + '/17/media_publish'))

        def fail(url, data=None, timeout=None):
            return FakeResponse({'error': {'message': 'bad pagetok igtok'}}, ok=False, status=400)
        with mock.patch.object(ig.requests, 'get', side_effect=get), mock.patch.object(ig.requests, 'post', side_effect=fail):
            with self.assertRaises(RuntimeError) as caught:
                ig.publish({'kind': 'image', 'caption': 'x'}, 'https://x/i.jpg')
        self.assertNotIn('pagetok', str(caught.exception))
        self.assertNotIn('igtok', str(caught.exception))
        self.assertIn('page token', str(caught.exception))

    def test_page_without_linked_instagram_uses_instagram_token_only(self):
        with mock.patch.object(ig.requests, 'get', return_value=FakeResponse({'id': 'P1'})):
            self.assertEqual([r[0] for r in ig.routes()], ['Instagram token'])
