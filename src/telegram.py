"""Telegram Bot API helpers: candidate previews with buttons, status labels, notices."""
import json
import time

import requests

from src.config import TELEGRAM_API, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

ACTIONS = {'a': 'approve', 'r': 'reject', 'c': 'recaption', 'n': 'post_now', 'approve': 'approve', 'reject': 'reject'}
LABELS = {
    'approve': '✅ Approved · queued',
    'reject': '❌ Rejected · replacement coming',
    'recaption': '✍️ Writing a new caption…',
    'post_now': '⚡ Posting now…',
}


RETRY_WAITS = (2, 6)


def call(method, data, timeout=35, sleep=time.sleep):
    """Telegram API call; brief network blips are retried before giving up."""
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError('Missing TELEGRAM_BOT_TOKEN secret')
    for wait in RETRY_WAITS + (None,):
        try:
            result = requests.post(f'{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/{method}', json=data, timeout=timeout).json()
            break
        except (requests.RequestException, ValueError):
            if wait is None:
                raise RuntimeError('Telegram network request failed: ' + method) from None
            sleep(wait)
    if not result.get('ok'):
        raise RuntimeError('Telegram ' + method + ': ' + result.get('description', 'request failed'))
    return result['result']


def ui(method, data):
    """Best-effort call; a failed notice must never stop the pipeline."""
    try:
        return call(method, data)
    except RuntimeError as error:
        print('Warning: Telegram UI call failed:', error)
        return None


def notify(text, chat_id=None):
    chat = chat_id or TELEGRAM_CHAT_ID
    if chat:
        ui('sendMessage', {'chat_id': chat, 'text': text[:4000], 'disable_web_page_preview': True})


def buttons(candidate_id):
    return {'inline_keyboard': [
        [{'text': '✅ Approve', 'callback_data': 'a:' + candidate_id}, {'text': '❌ Reject', 'callback_data': 'r:' + candidate_id}],
        [{'text': '✍️ New caption', 'callback_data': 'c:' + candidate_id}, {'text': '⚡ Post now', 'callback_data': 'n:' + candidate_id}],
    ]}


def set_label(candidate, text):
    if candidate.get('telegram_message_id'):
        ui('editMessageReplyMarkup', {'chat_id': TELEGRAM_CHAT_ID, 'message_id': candidate['telegram_message_id'],
                                      'reply_markup': {'inline_keyboard': [[{'text': text, 'callback_data': 'x'}]]}})


def preview_text(candidate):
    is_gif = (candidate.get('template') or {}).get('group') == 'gif'
    kind = ('🎞 GIF meme' if is_gif else '🎬 Reel') if candidate.get('kind') == 'reel' else '🖼 Post'
    head = ('⚡ BREAKING · ' if candidate.get('urgent') else '') + kind + ' · ' + candidate.get('pillar', '').replace('_', ' ') + ' · ' + candidate.get('topic', '')
    return '\n\n'.join(filter(None, [head, candidate.get('caption', ''), candidate.get('why_relevant', '')]))[:1020]


def send_candidate(candidate, media_path, width=None, height=None):
    if not TELEGRAM_CHAT_ID:
        raise RuntimeError('Missing TELEGRAM_CHAT_ID secret')
    is_reel = candidate.get('kind') == 'reel'
    method, field = ('sendVideo', 'video') if is_reel else ('sendPhoto', 'photo')
    data = {'chat_id': TELEGRAM_CHAT_ID, 'caption': preview_text(candidate), 'reply_markup': json.dumps(buttons(candidate['id']))}
    if is_reel:
        data.update(supports_streaming='true', width=str(width or 1080), height=str(height or 1920))
    with open(media_path, 'rb') as media:
        try:
            payload = requests.post(f'{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/{method}', data=data, files={field: media}, timeout=120).json()
        except (requests.RequestException, ValueError):
            raise RuntimeError('Telegram upload failed') from None
    if not payload.get('ok'):
        raise RuntimeError('Telegram: ' + payload.get('description', 'upload failed'))
    return payload['result']['message_id']
