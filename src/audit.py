"""One-off profile audit: pulls Instagram + Facebook numbers and stores them privately.

Run with the bot workflow's task input set to "audit". The repository is public, so the report is
never committed or printed: it goes to the Cloudflare worker's private KV store (7-day expiry).
"""
import json
import os
from datetime import datetime, timedelta, timezone

import requests

from src import instagram_publisher as ig

FB = ig.FB_GRAPH


def _get(url, token, **params):
    try:
        response = requests.get(url, params=dict(params, access_token=token), timeout=40)
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        return {'error': type(error).__name__}
    if 'error' in payload:
        message = str(payload['error'].get('message', ''))
        for secret in ig._secrets():
            message = message.replace(secret, '[REDACTED]')
        return {'error': message[:300], 'code': payload['error'].get('code')}
    return payload


def _series(api, user, token, metric, period, **extra):
    data = _get(f'{api}/{user}/insights', token, metric=metric, period=period, **extra)
    return data.get('data', data) if isinstance(data, dict) else data


def run():
    report = {'generated_at': datetime.now(timezone.utc).isoformat(timespec='minutes')}
    routes = ig.routes()
    if not routes:
        report['error'] = 'no Instagram credentials'
        return store(report)
    label, api, user, token = routes[0]
    report['route'] = label
    report['profile'] = _get(f'{api}/{user}', token, fields='username,name,biography,website,followers_count,follows_count,media_count,profile_picture_url')

    now = datetime.now(timezone.utc)
    since, until = int((now - timedelta(days=28)).timestamp()), int(now.timestamp())
    report['account_28d'] = _series(api, user, token, 'reach,views,profile_views,accounts_engaged,total_interactions,likes,comments,shares,saves,follows_and_unfollows,website_clicks',
                                    'day', metric_type='total_value', since=since, until=until)
    report['reach_daily'] = _series(api, user, token, 'reach', 'day', since=since, until=until)
    report['follower_count_daily'] = _series(api, user, token, 'follower_count', 'day', since=int((now - timedelta(days=29)).timestamp()), until=until)
    demographics = {}
    for metric in ('follower_demographics', 'engaged_audience_demographics'):
        for breakdown in ('age', 'gender', 'city', 'country'):
            demographics[metric + ':' + breakdown] = _series(api, user, token, metric, 'lifetime', metric_type='total_value', timeframe='this_month', breakdown=breakdown)
    report['demographics'] = demographics
    report['online_followers'] = _series(api, user, token, 'online_followers', 'lifetime')

    media, params = [], {'fields': 'id,caption,media_type,media_product_type,timestamp,like_count,comments_count,permalink', 'limit': 50}
    while len(media) < 200:
        page = _get(f'{api}/{user}/media', token, **params)
        media += page.get('data', [])
        after = ((page.get('paging') or {}).get('cursors') or {}).get('after')
        if not after or not (page.get('paging') or {}).get('next'):
            break
        params['after'] = after
    for m in media:
        metrics = 'reach,views,likes,comments,shares,saved,total_interactions' + (',ig_reels_avg_watch_time,ig_reels_video_view_total_time' if m.get('media_product_type') == 'REELS' else '')
        data = _get(f"{api}/{m['id']}/insights", token, metric=metrics)
        if 'error' in data:
            data = _get(f"{api}/{m['id']}/insights", token, metric='reach,likes,comments,shares,saved')
        m['insights'] = {d['name']: (d.get('values') or [{}])[0].get('value', d.get('total_value', {}).get('value')) for d in data.get('data', [])} if 'data' in data else data
    report['media'] = media

    page_id, page_token = os.getenv('FACEBOOK_PAGE_ID', '').strip(), os.getenv('FACEBOOK_PAGE_ACCESS_TOKEN', '').strip()
    if page_id and page_token:
        report['facebook'] = {
            'token_identity': _get(f'{FB}/me', page_token, fields='id,name'),
            'page': _get(f'{FB}/{page_id}', page_token, fields='name,followers_count,fan_count,link,instagram_business_account'),
            'permissions': _get(f'{FB}/me/permissions', page_token),
            'posts': _get(f'{FB}/{page_id}/posts', page_token, fields='id,created_time,message', limit=10),
        }
    store(report)
    print('Audit collected:', len(media), 'posts')
    return report


def store(report):
    from src import bot
    base = bot.worker_url()
    if not base:
        raise RuntimeError('Audit needs the Cloudflare worker to keep the report private')
    response = requests.post(base + '/audit', data=json.dumps(report), timeout=30,
                             headers={'Authorization': 'Bearer ' + bot.derived_secret('inbox'), 'content-type': 'application/json'})
    response.raise_for_status()
    print('Audit stored privately in the worker (expires in 7 days)')
    return report
