"""Cross-post a meme to a Facebook Page and to X right after it goes live on Instagram.

Facebook (free): Graph API with a long-lived Page access token.
  photos -> POST /{page-id}/photos (url + message)
  reels  -> POST /{page-id}/video_reels start -> rupload with file_url -> finish
X (paid per post since Feb 2026): API v2 with OAuth 1.0a user-context keys, which don't expire.
  images -> POST /2/media/upload (base64 JSON)
  videos -> /2/media/upload/initialize -> /{id}/append -> /{id}/finalize -> poll STATUS
  then   -> POST /2/tweets with the media id

Each platform is opt-in (a repository variable plus its secrets) and independent: a failure
on one never undoes or blocks the Instagram post or the other platform.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time
from urllib.parse import quote, urlparse, parse_qsl

import requests

FB_GRAPH = 'https://graph.facebook.com/v26.0'
X_API = 'https://api.x.com/2'
X_CHUNK = 4 * 1024 * 1024
X_TEXT_LIMIT = 280


def env(name):
    return os.getenv(name, '').strip()


def facebook_enabled():
    return env('FACEBOOK_PUBLISH_ENABLED').lower() == 'true' and bool(env('FACEBOOK_PAGE_ID') and env('FACEBOOK_PAGE_ACCESS_TOKEN'))


def x_enabled():
    keys = ('X_API_KEY', 'X_API_SECRET', 'X_ACCESS_TOKEN', 'X_ACCESS_TOKEN_SECRET')
    return env('X_PUBLISH_ENABLED').lower() == 'true' and all(env(k) for k in keys)


_PAGE_TOKENS = {}


def page_token(page=None, token=None):
    """The Page's own access token. FACEBOOK_PAGE_ACCESS_TOKEN may hold the admin's (user) token instead,
    which can't post to the Page ("publish_actions deprecated" / "no permission to post videos");
    in that case exchange it for the Page token, which inherits its never-expiring lifetime."""
    page, token = page or env('FACEBOOK_PAGE_ID'), token or env('FACEBOOK_PAGE_ACCESS_TOKEN')
    key = (page, token)
    if key not in _PAGE_TOKENS:
        resolved = token
        try:
            me = requests.get(f'{FB_GRAPH}/me', params={'fields': 'id', 'access_token': token}, timeout=30).json()
            if str(me.get('id', '')) and str(me.get('id')) != str(page):
                data = requests.get(f'{FB_GRAPH}/{page}', params={'fields': 'access_token', 'access_token': token}, timeout=30).json()
                resolved = data.get('access_token') or token
        except (requests.RequestException, ValueError):
            pass
        _PAGE_TOKENS[key] = resolved
    return _PAGE_TOKENS[key]


def _redact(text):
    secrets_ = [env(n) for n in ('FACEBOOK_PAGE_ACCESS_TOKEN', 'X_API_SECRET', 'X_ACCESS_TOKEN', 'X_ACCESS_TOKEN_SECRET', 'X_API_KEY')]
    secrets_ += list(_PAGE_TOKENS.values())
    for secret in filter(None, secrets_):
        text = text.replace(secret, '[REDACTED]')
    return text


def _check(response, what):
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not response.ok:
        error = payload.get('error') or payload.get('errors') or payload.get('detail') or payload.get('title') or response.text[:200]
        raise RuntimeError(_redact(what + ' failed (HTTP ' + str(response.status_code) + '): ' + str(error)[:300]))
    return payload


# ---------------------------------------------------------------- Facebook

def facebook_publish(candidate, media_url, sleep=time.sleep):
    page = env('FACEBOOK_PAGE_ID')
    token = page_token(page, env('FACEBOOK_PAGE_ACCESS_TOKEN'))
    caption = candidate['caption']
    if candidate.get('kind') != 'reel':
        result = _check(requests.post(f'{FB_GRAPH}/{page}/photos', data={'url': media_url, 'message': caption, 'published': 'true', 'access_token': token}, timeout=60), 'Facebook photo')
        return result.get('post_id') or result.get('id')
    start = _check(requests.post(f'{FB_GRAPH}/{page}/video_reels', data={'upload_phase': 'start', 'access_token': token}, timeout=60), 'Facebook reel start')
    video_id = start['video_id']
    upload_url = start.get('upload_url') or f'https://rupload.facebook.com/video-upload/{video_id}'
    if urlparse(upload_url).hostname != 'rupload.facebook.com':
        raise RuntimeError('Facebook returned an unexpected upload host')
    _check(requests.post(upload_url, headers={'Authorization': 'OAuth ' + token, 'file_url': media_url}, timeout=120), 'Facebook reel upload')
    _check(requests.post(f'{FB_GRAPH}/{page}/video_reels', data={'video_id': video_id, 'upload_phase': 'finish', 'video_state': 'PUBLISHED',
                                                                 'description': caption, 'access_token': token}, timeout=60), 'Facebook reel publish')
    for _ in range(20):  # publishing finishes asynchronously; confirm it did not error
        status = _check(requests.get(f'{FB_GRAPH}/{video_id}', params={'fields': 'status', 'access_token': token}, timeout=30), 'Facebook reel status').get('status', {})
        if status.get('video_status') in ('ready', 'published') or (status.get('publishing_phase') or {}).get('status') == 'complete':
            break
        if status.get('video_status') == 'error' or 'error' in str((status.get('processing_phase') or {}).get('status', '')):
            raise RuntimeError('Facebook could not process the reel: ' + str(status)[:200])
        sleep(15)
    return video_id


# ---------------------------------------------------------------- X (OAuth 1.0a)

def _pct(value):
    return quote(str(value), safe='~-._')


def oauth1_header(method, url, consumer_key, consumer_secret, token, token_secret, form=None, nonce=None, timestamp=None):
    """RFC 5849 HMAC-SHA1. JSON and multipart bodies are not signed; query and form params are."""
    parsed = urlparse(url)
    base_url = f'{parsed.scheme}://{parsed.netloc}{parsed.path}'
    oauth = {
        'oauth_consumer_key': consumer_key, 'oauth_nonce': nonce or secrets.token_hex(16),
        'oauth_signature_method': 'HMAC-SHA1', 'oauth_timestamp': str(timestamp or int(time.time())),
        'oauth_token': token, 'oauth_version': '1.0',
    }
    params = list(oauth.items()) + parse_qsl(parsed.query, keep_blank_values=True) + list((form or {}).items())
    normalized = '&'.join(f'{k}={v}' for k, v in sorted((_pct(k), _pct(v)) for k, v in params))
    base = '&'.join([method.upper(), _pct(base_url), _pct(normalized)])
    key = _pct(consumer_secret) + '&' + _pct(token_secret)
    oauth['oauth_signature'] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return 'OAuth ' + ', '.join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


def _x(method, url, **kwargs):
    auth = oauth1_header(method, url, env('X_API_KEY'), env('X_API_SECRET'), env('X_ACCESS_TOKEN'), env('X_ACCESS_TOKEN_SECRET'))
    headers = dict(kwargs.pop('headers', {}), Authorization=auth)
    return requests.request(method, url, headers=headers, timeout=kwargs.pop('timeout', 120), **kwargs)


def x_text(caption):
    if len(caption) <= X_TEXT_LIMIT:
        return caption
    body, _, tags = caption.partition('\n\n')
    kept = ''
    for tag in tags.split():
        if len(body) + len(kept) + len(tag) + 3 <= X_TEXT_LIMIT:
            kept += ' ' + tag
    text = (body + ('\n\n' + kept.strip() if kept else ''))
    return text if len(text) <= X_TEXT_LIMIT else body[:X_TEXT_LIMIT - 1] + '…'


def x_upload(path, is_video, sleep=time.sleep):
    data = open(path, 'rb').read()
    if not is_video:
        payload = _check(_x('POST', f'{X_API}/media/upload', json={'media': base64.b64encode(data).decode(), 'media_category': 'tweet_image',
                                                                  'media_type': 'image/jpeg'}), 'X image upload')
        return payload['data']['id']
    init = _check(_x('POST', f'{X_API}/media/upload/initialize', json={'media_type': 'video/mp4', 'total_bytes': len(data), 'media_category': 'tweet_video'}), 'X video init')
    media_id = init['data']['id']
    for index, offset in enumerate(range(0, len(data), X_CHUNK)):
        _check(_x('POST', f'{X_API}/media/upload/{media_id}/append', data={'segment_index': str(index)},
                  files={'media': ('chunk', data[offset:offset + X_CHUNK], 'application/octet-stream')}), 'X video append')
    info = _check(_x('POST', f'{X_API}/media/upload/{media_id}/finalize'), 'X video finalize')['data'].get('processing_info')
    for _ in range(40):
        if not info or info.get('state') == 'succeeded':
            return media_id
        if info.get('state') == 'failed':
            raise RuntimeError('X could not process the video: ' + str(info.get('error', ''))[:200])
        sleep(int(info.get('check_after_secs', 5)))
        info = _check(_x('GET', f'{X_API}/media/upload?command=STATUS&media_id={media_id}'), 'X video status')['data'].get('processing_info')
    raise TimeoutError('X video processing timed out')


def x_publish(candidate, path, sleep=time.sleep):
    media_id = x_upload(path, candidate.get('kind') == 'reel', sleep)
    tweet = _check(_x('POST', f'{X_API}/tweets', json={'text': x_text(candidate['caption']), 'media': {'media_ids': [media_id]}}), 'X post')
    return tweet['data']['id']


# ---------------------------------------------------------------- both

def crosspost(candidate, media_url, local_path, sleep=time.sleep):
    """Returns {platform: {'id': ...} | {'error': ...}} for each enabled platform."""
    results = {}
    if facebook_enabled():
        try:
            results['facebook'] = {'id': facebook_publish(candidate, media_url, sleep)}
        except Exception as error:
            results['facebook'] = {'error': _redact(str(error))[:300]}
    if x_enabled():
        try:
            if not local_path or not os.path.exists(local_path):
                raise RuntimeError('media file not found for upload')
            results['x'] = {'id': x_publish(candidate, local_path, sleep)}
        except Exception as error:
            results['x'] = {'error': _redact(str(error))[:300]}
    return results
