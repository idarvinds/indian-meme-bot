"""Animated reaction GIFs from GIPHY (optional; free beta key = 100 calls/hour).

Without GIPHY_API_KEY the Reels pipeline animates the latest Indian still templates instead.
"""
import os
import random

import requests

GIPHY_SEARCH = 'https://api.giphy.com/v1/gifs/search'
VIDEO_HOSTS = ('media.giphy.com', 'i.giphy.com') + tuple('media' + str(i) + '.giphy.com' for i in range(5))

# What to search per pillar: desi reactions first, so clips feel Indian.
PILLAR_QUERIES = {
    'viral_trend': ['bollywood reaction', 'desi reaction', 'indian reaction', 'shocked bollywood'],
    'cricket': ['indian cricket fans', 'cricket celebration india', 'virat kohli', 'cricket reaction'],
    'bollywood_ott': ['bollywood', 'shah rukh khan', 'bollywood dance', 'hera pheri'],
    'tech_money': ['paisa', 'money bollywood', 'broke reaction', 'counting money desi'],
    'office': ['office bollywood', 'work stress reaction', 'meeting bored', 'monday mood'],
    'college': ['exam stress', 'bollywood student', 'studying reaction', 'results day'],
    'family': ['indian mom', 'desi family', 'indian wedding', 'bollywood family drama'],
    'food': ['chai', 'indian food', 'samosa', 'hungry bollywood'],
    'regional': ['tamil reaction', 'punjabi dance', 'bengali', 'mumbai'],
    'festivals_seasons': ['diwali', 'holi', 'winter cold reaction', 'rain india'],
}


def enabled():
    return bool(os.getenv('GIPHY_API_KEY', '').strip())


def parse_results(payload, max_seconds=12):
    templates = []
    for gif in payload.get('data', []):
        images = gif.get('images') or {}
        original = images.get('original') or {}
        mp4 = original.get('mp4') or (images.get('original_mp4') or {}).get('mp4')
        if not mp4 or gif.get('rating') not in ('g', 'pg', 'pg-13'):
            continue
        try:
            width, height = int(original.get('width', 0)), int(original.get('height', 0))
            frames = int(original.get('frames', 0) or 0)
        except ValueError:
            continue
        if width < 200 or height < 150 or (frames and frames > max_seconds * 30):
            continue
        title = (gif.get('title') or '').replace(' GIF', '').strip() or 'Reaction GIF'
        templates.append({'id': 'giphy-' + str(gif['id']), 'name': title[:90], 'video_url': mp4.split('?')[0], 'panels': 1,
                          'group': 'gif', 'width': width, 'height': height, 'source': 'GIPHY'})
    return templates


def search(pillar, avoid=(), k=8, rng=random):
    if not enabled():
        return []
    queries = list(PILLAR_QUERIES.get(pillar, PILLAR_QUERIES['viral_trend']))
    rng.shuffle(queries)
    found, avoid = [], {str(a) for a in avoid}
    for query in queries[:2]:
        try:
            response = requests.get(GIPHY_SEARCH, timeout=20, params={'api_key': os.environ['GIPHY_API_KEY'].strip(), 'q': query, 'limit': 25,
                                                                     'offset': rng.randint(0, 50), 'rating': 'pg-13', 'lang': 'en', 'country_code': 'IN'})
            response.raise_for_status()
            found += [t for t in parse_results(response.json()) if t['id'] not in avoid]
        except (requests.RequestException, ValueError) as error:
            print('GIPHY unavailable:', type(error).__name__)
    unique = list({t['id']: t for t in found}.values())
    rng.shuffle(unique)
    return unique[:k]
