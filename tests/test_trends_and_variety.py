import random
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from src.trends import parse_google_trends, parse_reddit, parse_rss, parse_traffic
from src.visual_memes import ranked_sources, shortlist_templates, validate

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


def rfc(hours_ago):
    return format_datetime(NOW - timedelta(hours=hours_ago))


TRENDS_XML = '''<?xml version="1.0"?><rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>
<item><title>odisha vs bengaluru</title><ht:approx_traffic>200+</ht:approx_traffic><pubDate>{a}</pubDate>
 <ht:news_item><ht:news_item_title>Blues travel to Odisha</ht:news_item_title><ht:news_item_url>https://isl.example/a</ht:news_item_url><ht:news_item_source>ISL</ht:news_item_source></ht:news_item></item>
<item><title>sa vs ban</title><ht:approx_traffic>5,000+</ht:approx_traffic><pubDate>{a}</pubDate>
 <ht:news_item><ht:news_item_title>SA vs BAN 2nd ODI preview</ht:news_item_title><ht:news_item_url>https://cricinfo.example/x</ht:news_item_url><ht:news_item_source>Cricinfo</ht:news_item_source></ht:news_item>
 <ht:news_item><ht:news_item_title>RSA vs BAN commentary</ht:news_item_title><ht:news_item_url>https://cricbuzz.example/y</ht:news_item_url></ht:news_item></item>
</channel></rss>'''.format(a=rfc(3))


class TrendParsingTests(unittest.TestCase):
    def test_google_trends_sorted_by_traffic_with_news(self):
        trends = parse_google_trends(TRENDS_XML)
        self.assertEqual([t['term'] for t in trends], ['sa vs ban', 'odisha vs bengaluru'])
        self.assertEqual(trends[0]['traffic'], 5000)
        self.assertEqual(trends[0]['news'][1]['link'], 'https://cricbuzz.example/y')

    def test_traffic_suffixes(self):
        self.assertEqual(parse_traffic('2K+'), 2000)
        self.assertEqual(parse_traffic('1M+'), 1000000)
        self.assertEqual(parse_traffic(''), 0)

    def test_news_rss(self):
        xml = '<rss><channel><item><title>Hello</title><link>https://n.example/1</link><pubDate>{}</pubDate><source>ET</source></item><item><title></title><link>x</link></item></channel></rss>'.format(rfc(1))
        self.assertEqual(parse_rss(xml), [{'title': 'Hello', 'link': 'https://n.example/1', 'published': rfc(1), 'source': 'ET'}])

    def test_reddit_skips_nsfw_sticky_and_old(self):
        ts = lambda h: (NOW - timedelta(hours=h)).timestamp()
        payload = {'data': {'children': [
            {'data': {'title': 'fresh', 'score': 10, 'created_utc': ts(2)}},
            {'data': {'title': 'old', 'score': 99, 'created_utc': ts(100)}},
            {'data': {'title': 'nsfw', 'score': 99, 'created_utc': ts(1), 'over_18': True}},
            {'data': {'title': 'pinned', 'score': 99, 'created_utc': ts(1), 'stickied': True}},
        ]}}
        self.assertEqual([p['title'] for p in parse_reddit(payload, 'x', now=NOW)], ['fresh'])


class SourceRankingTests(unittest.TestCase):
    def signals(self):
        return {
            'google_trends': parse_google_trends(TRENDS_XML),
            'india_news': [
                {'title': 'RBI keeps repo rate unchanged', 'link': 'https://n.example/rbi', 'published': rfc(2)},
                {'title': 'Stale story', 'link': 'https://n.example/old', 'published': rfc(30)},
            ],
            'entertainment_news': [{'title': 'New OTT thriller drops this weekend', 'link': 'https://n.example/ott', 'published': rfc(5)}],
        }

    def test_trending_searches_rank_first_and_stale_news_dropped(self):
        sources = ranked_sources(self.signals(), now=NOW)
        self.assertEqual(sources[0]['trend'], 'sa vs ban')
        links = [s['link'] for s in sources]
        self.assertNotIn('https://n.example/old', links)
        self.assertLess(links.index('https://n.example/ott'), links.index('https://n.example/rbi'))

    def test_recent_topic_is_pushed_down(self):
        sources = ranked_sources(self.signals(), recent_topics=['SA vs BAN preview jokes about the ODI'], now=NOW)
        self.assertNotEqual(sources[0]['link'], 'https://cricinfo.example/x')


class TemplateVarietyTests(unittest.TestCase):
    templates = [{'id': 'drake', 'name': 'Drake', 'panels': 2, 'weight': 2.0}] + [{'id': str(i), 'name': 'T' + str(i), 'panels': 2, 'weight': 1.0} for i in range(30)] + [{'id': 'in-' + str(i), 'name': 'Desi' + str(i), 'panels': 2, 'weight': 3.0} for i in range(10)]

    def test_recently_used_template_is_not_offered(self):
        rng = random.Random(1)
        for _ in range(200):
            self.assertNotIn('drake', [t['id'] for t in shortlist_templates(self.templates, avoid=['drake'], rng=rng)])

    def test_excluded_never_offered_even_when_pool_is_small(self):
        small = self.templates[:5]
        picked = shortlist_templates(small, avoid=['1', '2'], exclude=['drake'], rng=random.Random(2))
        self.assertEqual(sorted(t['id'] for t in picked), ['0', '1', '2', '3'])

    def test_cooldown_holds_even_when_fewer_than_eight_unused_remain(self):
        used = [t['id'] for t in self.templates[:-4]]
        for seed in range(50):
            picked = [t['id'] for t in shortlist_templates(self.templates, avoid=used, rng=random.Random(seed))]
            self.assertEqual(sorted(picked), sorted(t['id'] for t in self.templates[-4:]))

    def test_when_catalog_runs_dry_the_longest_unused_come_back_first(self):
        used = [t['id'] for t in self.templates]  # oldest first
        picked = {t['id'] for t in shortlist_templates(self.templates, avoid=used, rng=random.Random(5))}
        self.assertEqual(picked, set(used[:8]))

    def test_shortlists_rotate_and_favour_desi_templates(self):
        rng = random.Random(3)
        counts = Counter(t['id'] for _ in range(300) for t in shortlist_templates(self.templates, rng=rng))
        self.assertGreater(len(counts), 35)
        desi = sum(v for k, v in counts.items() if k.startswith('in-')) / 10
        plain = sum(v for k, v in counts.items() if k.isdigit()) / 30
        self.assertGreater(desi, plain)


class ValidationTests(unittest.TestCase):
    templates = [{'id': 'a', 'name': 'A', 'panels': 2}]
    sources = {'news_1': 'https://n.example/1'}

    def idea(self, **overrides):
        base = {'source_id': 'news_1', 'template_id': 'a', 'topic': 'T', 'panel_text': ['Setup', 'Punch'], 'caption': 'Kya scene hai', 'hashtags': ['desimemes', '#cricket fever'], 'safety_score': 9}
        base.update(overrides)
        return base

    def test_valid_idea_normalises_hashtags(self):
        idea = validate(self.idea(), self.templates, self.sources)
        self.assertEqual(idea['hashtags'], ['#desimemes', '#cricketfever'])
        self.assertEqual(idea['source_url'], 'https://n.example/1')

    def test_problems_raise_value_error_for_a_retry(self):
        for bad in (self.idea(panel_text=['one']), self.idea(caption='Score 5'), self.idea(template_id='zzz'), self.idea(safety_score=3), self.idea(source_id='news_9')):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate(bad, self.templates, self.sources)


if __name__ == '__main__':
    unittest.main()


class LatestIndianTemplateTests(unittest.TestCase):
    def post(self, pid, days_ago, title, image, categories=(27,)):
        date = (NOW - timedelta(days=days_ago)).astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None).isoformat()
        return {'id': pid, 'date': date, 'title': {'rendered': title}, 'categories': list(categories), 'jetpack_featured_media_url': 'https://indianmemetemplates.com/wp-content/uploads/' + image}

    def test_parse_filters_and_weights_newest_and_trending(self):
        from src.visual_memes import parse_latest_templates
        posts = [
            self.post(1, 5, 'Chalo Rangeela Ji Chalo', 'chalo.webp', (822,)),
            self.post(2, 2, 'Amitabh Awkward Wave &amp; Ranveer', 'wave.webp'),
            self.post(3, 90, 'Old but fine', 'old.jpg'),
            self.post(4, 200, 'Too old', 'ancient.jpg'),
            self.post(5, 1, 'Fahh Sound Audio Meme Download', 'fahh.webp'),
            self.post(6, 1, 'Thank you friends', 'thank-you-friends-modi.webp'),
            self.post(7, 1, 'No image', 'clip.mp4'),
        ]
        templates = parse_latest_templates(posts, now=NOW)
        self.assertEqual([t['id'] for t in templates], ['imt-1', 'imt-2', 'imt-3'])
        by_id = {t['id']: t for t in templates}
        self.assertEqual(by_id['imt-2']['name'], 'Amitabh Awkward Wave & Ranveer')
        self.assertTrue(by_id['imt-1']['trending'])
        self.assertGreater(by_id['imt-1']['weight'], by_id['imt-2']['weight'])
        self.assertGreater(by_id['imt-2']['weight'], by_id['imt-3']['weight'])
        self.assertEqual(by_id['imt-1']['panels'], 1)
        archive = {t['id']: t for t in parse_latest_templates(posts, now=NOW, include_archive=True)}
        self.assertEqual(sorted(archive), ['imt-1', 'imt-2', 'imt-3', 'imt-4'])
        self.assertEqual(archive['imt-4']['group'], 'desi')
        self.assertEqual(archive['imt-1']['group'], 'latest')

    def test_shortlist_gives_latest_templates_at_least_five_of_eight_slots(self):
        latest = [{'id': 'imt-' + str(i), 'name': 'L' + str(i), 'panels': 1, 'group': 'latest', 'weight': 5.0} for i in range(20)]
        others = [{'id': str(i), 'name': 'G' + str(i), 'panels': 2, 'group': 'global', 'weight': 50.0} for i in range(50)]
        rng = random.Random(4)
        for _ in range(50):
            picked = shortlist_templates(latest + others, rng=rng)
            self.assertEqual(len(picked), 8)
            self.assertGreaterEqual(sum(t['group'] == 'latest' for t in picked), 5)
