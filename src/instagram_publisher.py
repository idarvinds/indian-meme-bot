"""Instagram Graph API: publish images and Reels, read per-post insights."""
import time

import requests

from src.config import GRAPH_API, INSTAGRAM_ACCESS_TOKEN, INSTAGRAM_USER_ID

INSIGHT_METRIC_SETS = (
    ('reach', 'likes', 'comments', 'shares', 'saved', 'views'),
    ('reach', 'likes', 'comments', 'shares', 'saved'),
    ('reach', 'likes', 'comments', 'saved'),
)


def _check(response, what):
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not response.ok:
        message = str(payload.get('error', {}).get('message', response.text[:200]))
        if INSTAGRAM_ACCESS_TOKEN:
            message = message.replace(INSTAGRAM_ACCESS_TOKEN, '[REDACTED]')
        raise RuntimeError('Instagram ' + what + ' failed (HTTP ' + str(response.status_code) + '): ' + message)
    return payload


def publish(candidate, media_url, sleep=time.sleep):
    """Create a container, wait until Instagram has processed it, publish. Returns the media ID."""
    if not INSTAGRAM_ACCESS_TOKEN or not INSTAGRAM_USER_ID:
        raise RuntimeError('Missing INSTAGRAM_ACCESS_TOKEN or INSTAGRAM_USER_ID secret')
    data = {'caption': candidate['caption'], 'access_token': INSTAGRAM_ACCESS_TOKEN}
    is_reel = candidate.get('kind') == 'reel'
    if is_reel:
        data.update(media_type='REELS', video_url=media_url, share_to_feed='true')
    else:
        data['image_url'] = media_url
    container = _check(requests.post(f'{GRAPH_API}/{INSTAGRAM_USER_ID}/media', data=data, timeout=60), 'container')['id']
    attempts, wait = (40, 15) if is_reel else (12, 5)
    for _ in range(attempts):
        status = _check(requests.get(f'{GRAPH_API}/{container}', params={'fields': 'status_code,status', 'access_token': INSTAGRAM_ACCESS_TOKEN}, timeout=30), 'status')
        code = status.get('status_code')
        if code == 'FINISHED':
            break
        if code in ('ERROR', 'EXPIRED'):
            raise RuntimeError('Instagram could not process the media: ' + str(status.get('status', code)))
        sleep(wait)
    else:
        raise TimeoutError('Instagram media container did not become ready')
    published = _check(requests.post(f'{GRAPH_API}/{INSTAGRAM_USER_ID}/media_publish', data={'creation_id': container, 'access_token': INSTAGRAM_ACCESS_TOKEN}, timeout=60), 'publish')
    return published.get('id')


def insights(media_id):
    """Per-post metrics; tries smaller metric sets if the account/API version rejects one."""
    last_error = None
    for metrics in INSIGHT_METRIC_SETS:
        response = requests.get(f'{GRAPH_API}/{media_id}/insights', params={'metric': ','.join(metrics), 'access_token': INSTAGRAM_ACCESS_TOKEN}, timeout=30)
        try:
            payload = _check(response, 'insights')
        except RuntimeError as error:
            last_error = error
            continue
        result = {}
        for item in payload.get('data', []):
            values = item.get('values') or [{}]
            value = item.get('total_value', {}).get('value', values[0].get('value', 0))
            result[item.get('name')] = int(value or 0)
        return result
    raise last_error or RuntimeError('No insights available')


def engagement_score(stats):
    """Shares and saves are what grow a meme page; weight them highest, normalise by reach."""
    reach = max(int(stats.get('reach', 0)), 1)
    points = stats.get('shares', 0) * 4 + stats.get('saved', 0) * 3 + stats.get('comments', 0) * 2 + stats.get('likes', 0)
    return round(1000 * points / reach, 2)
