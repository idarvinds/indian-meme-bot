"""Collect what India is talking about *today*.

Sources (all free, no keys, every one fail-soft):
- Google Trends daily trending searches for India (with search volume + linked news)
- Google News India: top stories plus focused feeds for cricket, entertainment/OTT,
  viral/social, and tech/money
- Hot posts from Indian meme subreddits (humour/slang signal only, never copied)
"""
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests

from .config import ROOT

UA = {'User-Agent': 'Mozilla/5.0 (compatible; indian-meme-bot/2.0; +https://github.com/idarvinds/indian-meme-bot)'}
HT = '{https://trends.google.com/trending/rss}'
GOOGLE_TRENDS_RSS = 'https://trends.google.com/trending/rss?geo=IN'


def news_search(query):
    return 'https://news.google.com/rss/search?q=' + quote_plus(query + ' when:1d') + '&hl=en-IN&gl=IN&ceid=IN:en'


NEWS_FEEDS = {
    'india_news': 'https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en',
    'cricket_news': news_search('India cricket'),
    'entertainment_news': news_search('Bollywood OR OTT release OR web series OR box office'),
    'viral_news': news_search('viral video India OR trending on social media India OR internet reacts'),
    'tech_money_news': news_search('India smartphone launch OR UPI OR startup OR Sensex OR salary'),
}
MEME_SUBREDDITS = ('IndianDankMemes', 'indiameme', 'IndianMeme', 'dankinindia', 'desimemes')


def parse_date(text):
    try:
        date = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if date is None:
        return None
    return date if date.tzinfo else date.replace(tzinfo=timezone.utc)


def parse_rss(xml_text, limit=20):
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter('item'):
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or '').strip()
        if not title or not link:
            continue
        items.append({'title': title, 'link': link, 'published': (item.findtext('pubDate') or '').strip(), 'source': (item.findtext('source') or '').strip()})
        if len(items) >= limit:
            break
    return items


def parse_traffic(text):
    match = re.match(r'\s*([\d,.]+)\s*([KkMmLl]?)', text or '')
    if not match:
        return 0
    value = float(match.group(1).replace(',', ''))
    return int(value * {'k': 1e3, 'm': 1e6, 'l': 1e5}.get(match.group(2).lower(), 1))


def parse_google_trends(xml_text, limit=25):
    root = ET.fromstring(xml_text)
    trends = []
    for item in root.iter('item'):
        term = (item.findtext('title') or '').strip()
        if not term:
            continue
        news = []
        for node in item.findall(HT + 'news_item'):
            title = (node.findtext(HT + 'news_item_title') or '').strip()
            url = (node.findtext(HT + 'news_item_url') or '').strip()
            if title and url.startswith('http'):
                news.append({'title': title, 'link': url, 'source': (node.findtext(HT + 'news_item_source') or '').strip()})
        trends.append({'term': term, 'traffic': parse_traffic(item.findtext(HT + 'approx_traffic')), 'published': (item.findtext('pubDate') or '').strip(), 'news': news[:3]})
    trends.sort(key=lambda t: t['traffic'], reverse=True)
    return trends[:limit]


def parse_reddit(payload, subreddit, now=None, max_age_hours=48):
    now = now or datetime.now(timezone.utc)
    posts = []
    for child in payload.get('data', {}).get('children', []):
        post = child.get('data', {})
        if post.get('stickied') or post.get('over_18') or not post.get('title'):
            continue
        created = datetime.fromtimestamp(float(post.get('created_utc', 0)), timezone.utc)
        if (now - created).total_seconds() > max_age_hours * 3600:
            continue
        posts.append({'title': post['title'].strip()[:140], 'score': int(post.get('score', 0)), 'subreddit': subreddit})
    return posts


def _get(url, timeout=20):
    response = requests.get(url, headers=UA, timeout=timeout)
    response.raise_for_status()
    return response


def _safe(name, fetch, default):
    try:
        return fetch()
    except Exception as error:  # every source is optional
        print('Trend source unavailable:', name, '-', type(error).__name__)
        return default


def fetch_meme_chatter(limit=15):
    posts = []
    for sub in MEME_SUBREDDITS:
        posts.extend(_safe('reddit/' + sub, lambda sub=sub: parse_reddit(_get('https://www.reddit.com/r/' + sub + '/hot.json?limit=30&raw_json=1').json(), sub), []))
    posts.sort(key=lambda p: p['score'], reverse=True)
    seen, unique = set(), []
    for post in posts:
        key = post['title'].lower()
        if key not in seen:
            seen.add(key)
            unique.append(post)
    return unique[:limit]


def load_priority_topics():
    path = ROOT / 'config' / 'priority_topics.json'
    with path.open(encoding='utf-8') as f:
        return json.load(f)


def collect_signals():
    signals = {'collected_at': datetime.now(timezone.utc).isoformat(), 'priority_topics': load_priority_topics()}
    for key, url in NEWS_FEEDS.items():
        signals[key] = _safe(key, lambda url=url: parse_rss(_get(url).text, 20), [])
    signals['google_trends'] = _safe('google_trends', lambda: parse_google_trends(_get(GOOGLE_TRENDS_RSS).text), [])
    # Reddit blocks GitHub's servers (HTTP 403), so meme-community chatter is opt-in.
    signals['meme_chatter'] = fetch_meme_chatter() if os.getenv('REDDIT_CHATTER') == 'true' else []
    print('Signals:', {k: len(v) for k, v in signals.items() if isinstance(v, list)})
    return signals
