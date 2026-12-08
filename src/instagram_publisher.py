"""Instagram Graph API: publish images and Reels, read per-post insights.

Two routes reach the account:
* the Facebook Page token on graph.facebook.com (never expires; needs the Instagram account
  linked to the Page and the instagram_basic + instagram_content_publish permissions), and
* the Instagram-login token on graph.instagram.com (expires, and Meta can revoke it).
The Page route is tried first; if it is unavailable or refused, the Instagram token is used.
"""
import os
import time

import requests

from src.config import GRAPH_API, INSTAGRAM_ACCESS_TOKEN, INSTAGRAM_USER_ID

FB_GRAPH = 'https://graph.facebook.com/v26.0'
_page_ig_cache = {}

INSIGHT_METRIC_SETS = (
    ('reach', 'likes', 'comments', 'shares', 'saved', 'views'),
    ('reach', 'likes', 'comments', 'shares', 'saved'),
    ('reach', 'likes', 'comments', 'saved'),
)


def _env(name):
    return os.getenv(name, '').strip()


def _secrets():
    return [t for t in (INSTAGRAM_ACCESS_TOKEN, _env('FACEBOOK_PAGE_ACCESS_TOKEN')) if t]


def _page_instagram_id(page, token):
    """The Instagram business account linked to the Facebook Page, or None."""
    key = (page, token)
    if key not in _page_ig_cache:
        try:
            payload = requests.get(f'{FB_GRAPH}/{page}', params={'fields': 'instagram_business_account', 'access_token': token}, timeout=30).json()
            _page_ig_cache[key] = (payload.get('instagram_business_account') or {}).get('id')
        except (requests.RequestException, ValueError):
            _page_ig_cache[key] = None
    return _page_ig_cache[key]


def routes():
    """[(label, api, instagram_user_id, token)] in the order to try them."""
    found = []
    page, page_token = _env('FACEBOOK_PAGE_ID'), _env('FACEBOOK_PAGE_ACCESS_TOKEN')
    if page and page_token and _env('INSTAGRAM_VIA_PAGE').lower() != 'false':
        ig_id = _page_instagram_id(page, page_token)
        if ig_id:
            found.append(('page token', FB_GRAPH, ig_id, page_token))
    if INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID:
        found.append(('Instagram token', GRAPH_API, INSTAGRAM_USER_ID, INSTAGRAM_ACCESS_TOKEN))
    return found


def available():
    return bool(routes())


def _check(response, what):
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not response.ok:
        message = str(payload.get('error', {}).get('message', response.text[:200]))
        for secret in _secrets():
            message = message.replace(secret, '[REDACTED]')
        raise RuntimeError('Instagram ' + what + ' failed (HTTP ' + str(response.status_code) + '): ' + message)
    return payload


def publish(candidate, media_url, sleep=time.sleep):
    """Create a container, wait until Instagram has processed it, publish. Returns the media ID."""
    options = routes()
    if not options:
        raise RuntimeError('Missing Instagram credentials: link Instagram to the Facebook Page token or set INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID')
    errors = []
    for label, api, user, token in options:
        try:
            return _publish(candidate, media_url, api, user, token, sleep)
        except RuntimeError as error:
            errors.append(f'{label}: {error}' if len(options) > 1 else str(error))
    raise RuntimeError(' | '.join(errors))


def _publish(candidate, media_url, api, user, token, sleep):
    data = {'caption': candidate['caption'], 'access_token': token}
    is_reel = candidate.get('kind') == 'reel'
    if is_reel:
        data.update(media_type='REELS', video_url=media_url, share_to_feed='true')
    else:
        data['image_url'] = media_url
    container = _check(requests.post(f'{api}/{user}/media', data=data, timeout=60), 'container')['id']
    attempts, wait = (40, 15) if is_reel else (12, 5)
    for _ in range(attempts):
        status = _check(requests.get(f'{api}/{container}', params={'fields': 'status_code,status', 'access_token': token}, timeout=30), 'status')
        code = status.get('status_code')
        if code == 'FINISHED':
            break
        if code in ('ERROR', 'EXPIRED'):
            raise RuntimeError('Instagram could not process the media: ' + str(status.get('status', code)))
        sleep(wait)
    else:
        raise TimeoutError('Instagram media container did not become ready')
    published = _check(requests.post(f'{api}/{user}/media_publish', data={'creation_id': container, 'access_token': token}, timeout=60), 'publish')
    return published.get('id')


def insights(media_id):
    """Per-post metrics; tries smaller metric sets if the account/API version rejects one."""
    last_error = None
    attempts = [(api, token, metrics) for _, api, _, token in routes() for metrics in INSIGHT_METRIC_SETS]
    for api, token, metrics in attempts:
        response = requests.get(f'{api}/{media_id}/insights', params={'metric': ','.join(metrics), 'access_token': token}, timeout=30)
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
