"""Daily generation, Telegram approval loop, and Instagram hand-off."""
import argparse
import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from src import generate_meme as generator
from src.config import ROOT, STATE_DIR, TELEGRAM_API, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, load_json, save_json

IST = ZoneInfo('Asia/Kolkata')
STATE = STATE_DIR / 'state.json'
REJECTED = STATE_DIR / 'rejected_topics.json'
HISTORY = STATE_DIR / 'history.json'
MAX_CANDIDATES_PER_DAY = 10
MAX_GENERATION_ERRORS_PER_DAY = 4
RETRY_DELAY_SECONDS = 45
RECENT_TEMPLATE_WINDOW = 12   # don't reuse a template seen in the last N candidates
RECENT_TOPIC_DAYS = 5
ACTIVE = ('pending', 'rejected', 'generating')


def now_ist():
    return datetime.now(IST)


def today():
    return now_ist().strftime('%Y-%m-%d')


# ---------------------------------------------------------------- telegram

def telegram(method, data, timeout=35):
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError('Missing TELEGRAM_BOT_TOKEN secret')
    try:
        result = requests.post(f'{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/{method}', json=data, timeout=timeout).json()
    except (requests.RequestException, ValueError):
        raise RuntimeError('Telegram network request failed: ' + method) from None
    if not result.get('ok'):
        raise RuntimeError('Telegram ' + method + ': ' + result.get('description', 'request failed'))
    return result['result']


def telegram_ui(method, data):
    """Best-effort UI call (button answers, notices). Never blocks the pipeline."""
    try:
        return telegram(method, data)
    except RuntimeError as error:
        print('Warning: Telegram UI call failed:', error)
        return None


def notify(text):
    if TELEGRAM_CHAT_ID:
        telegram_ui('sendMessage', {'chat_id': TELEGRAM_CHAT_ID, 'text': text[:4000]})


def send_candidate(candidate, image_path):
    if not TELEGRAM_CHAT_ID:
        raise RuntimeError('Missing TELEGRAM_CHAT_ID secret')
    buttons = {'inline_keyboard': [[{'text': '✅ Approve', 'callback_data': 'approve:' + candidate['id']}, {'text': '🔄 Reject & regenerate', 'callback_data': 'reject:' + candidate['id']}]]}
    text = '\n\n'.join(filter(None, [
        f"#{candidate['attempt']} · {candidate['topic']}",
        candidate['caption'],
        candidate.get('why_relevant', ''),
    ]))
    with image_path.open('rb') as photo:
        try:
            payload = requests.post(f'{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/sendPhoto', data={'chat_id': TELEGRAM_CHAT_ID, 'caption': text[:1020], 'reply_markup': json.dumps(buttons)}, files={'photo': photo}, timeout=60).json()
        except (requests.RequestException, ValueError):
            raise RuntimeError('Telegram photo upload failed') from None
    if not payload.get('ok'):
        raise RuntimeError('Telegram: ' + payload.get('description', 'photo upload failed'))
    return payload['result']['message_id']


# ---------------------------------------------------------------- history (variety)

def record_history(candidate, status):
    history = load_json(HISTORY, [])
    for entry in history:
        if entry.get('id') == candidate['id']:
            entry['status'] = status
            break
    else:
        history.append({'id': candidate['id'], 'date': candidate.get('date', today()), 'topic': candidate.get('topic', ''), 'template_id': str(candidate.get('template', {}).get('id', candidate.get('template_id', ''))), 'template_name': candidate.get('template', {}).get('name', ''), 'source_url': candidate.get('source_url', ''), 'status': status})
    save_json(HISTORY, history[-200:])


def recent_context(history=None):
    history = load_json(HISTORY, []) if history is None else history
    cutoff = (now_ist() - timedelta(days=RECENT_TOPIC_DAYS)).strftime('%Y-%m-%d')
    return {
        'template_ids': [h['template_id'] for h in history[-RECENT_TEMPLATE_WINDOW:] if h.get('template_id')],
        'topics': [h['topic'] for h in reversed(history) if h.get('date', '') >= cutoff and h.get('topic')][:15],
    }


# ---------------------------------------------------------------- generation

def fresh_state():
    return {'date': today(), 'attempts': 0, 'errors': 0, 'rejected': [], 'status': 'idle'}


def generate():
    """Build one candidate and send it to Telegram. Never raises for content problems:
    failures are counted, reported to Telegram, and retried by the listener loop."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError('Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets first')
    state = load_json(STATE, {})
    if state.get('date') != today():
        state = fresh_state()
    if state.get('status') not in ('idle', 'rejected', 'generating', None):
        print('No generation needed; status:', state.get('status'))
        return state
    if state.get('attempts', 0) >= MAX_CANDIDATES_PER_DAY:
        state['status'] = 'limit_reached'
        save_json(STATE, state)
        notify('Daily limit of ' + str(MAX_CANDIDATES_PER_DAY) + ' candidates reached. Nothing more will be generated today.')
        return state
    state['status'] = 'generating'
    save_json(STATE, state)
    rejected_today = [r for r in state.get('rejected', []) if isinstance(r, dict)]
    try:
        signals = generator.collect_signals()
        idea = generator.ask_gemini(signals, rejected_today, recent_context())
        attempt = state.get('attempts', 0) + 1
        candidate_id = 'meme_' + today().replace('-', '') + '_' + str(attempt)
        path = ROOT / 'generated' / (candidate_id + '.jpg')
        generator.render_meme(idea, path)
        caption = idea['caption'].strip()
        if idea.get('hashtags'):
            caption += '\n\n' + ' '.join(idea['hashtags'])
        candidate = dict(idea, caption=caption, id=candidate_id, date=today(), attempt=attempt, image_path=path.relative_to(ROOT).as_posix(), public_image_url=generator.PUBLIC_BASE_URL + '/generated/' + path.name)
        candidate['telegram_message_id'] = send_candidate(candidate, path)
    except Exception as error:
        state['errors'] = state.get('errors', 0) + 1
        state['last_error'] = str(error)[:300]
        give_up = state['errors'] >= MAX_GENERATION_ERRORS_PER_DAY
        state['status'] = 'generation_failed' if give_up else 'rejected'
        state['retry_after'] = time.time() + RETRY_DELAY_SECONDS
        save_json(STATE, state)
        print('Generation failed:', type(error).__name__, str(error)[:300])
        notify(('⚠️ Could not build a new meme: ' + str(error)[:300]) + ('\nGiving up for today.' if give_up else '\nRetrying automatically in a minute.'))
        return state
    state.update(status='pending', attempts=attempt, current_candidate=candidate, approved_candidate=None)
    state.pop('retry_after', None)
    save_json(STATE, state)
    record_history(candidate, 'pending')
    print('Candidate delivered to Telegram:', candidate_id, '| template:', candidate['template']['name'])
    return state


# ---------------------------------------------------------------- moderation

def handle_callback(callback, moderator):
    state = load_json(STATE, {})
    candidate = state.get('current_candidate') or {}
    message = callback.get('message', {})
    action, _, candidate_id = callback.get('data', '').partition(':')
    authorized = str(callback.get('from', {}).get('id', '')) == moderator and str(message.get('chat', {}).get('id', '')) == str(TELEGRAM_CHAT_ID).strip()
    active = state.get('status') == 'pending' and state.get('date') == today() and candidate_id == candidate.get('id') and message.get('message_id') == candidate.get('telegram_message_id')
    print('Callback:', action, candidate_id, '| authorized:', authorized, '| active:', active)
    if not authorized or not active or action not in ('approve', 'reject'):
        telegram_ui('answerCallbackQuery', {'callback_query_id': callback['id'], 'text': 'Unauthorized or expired decision'})
        return
    if action == 'approve':
        state.update(status='approved_pending_instagram', approved_candidate=candidate)
        record_history(candidate, 'approved')
    else:
        entry = {'id': candidate_id, 'topic': candidate.get('topic', ''), 'template_id': str(candidate.get('template', {}).get('id', '')), 'template_name': candidate.get('template', {}).get('name', ''), 'reason': 'rejected by moderator'}
        state['rejected'] = [r for r in state.get('rejected', []) if isinstance(r, dict)] + [entry]
        state.update(status='rejected', current_candidate=None)
        state.pop('retry_after', None)
        save_json(REJECTED, (load_json(REJECTED, []) + [dict(entry, date=today())])[-100:])
        record_history(candidate, 'rejected')
    save_json(STATE, state)
    telegram_ui('answerCallbackQuery', {'callback_query_id': callback['id'], 'text': 'Approved ✅ publishing shortly' if action == 'approve' else 'Rejected 🔄 making a new one now'})
    telegram_ui('editMessageReplyMarkup', {'chat_id': TELEGRAM_CHAT_ID, 'message_id': message['message_id'], 'reply_markup': {'inline_keyboard': []}})


def poll(offset, timeout, moderator):
    """Long-poll Telegram. No offset is stored between runs: Telegram keeps unconfirmed
    updates for 24h and re-numbers update IDs after a quiet week, so a saved offset can
    silently hide every future button press."""
    data = {'timeout': timeout, 'allowed_updates': ['callback_query']}
    if offset is not None:
        data['offset'] = offset
    updates = telegram('getUpdates', data, timeout=timeout + 15)
    for update in updates:
        if update.get('callback_query'):
            handle_callback(update['callback_query'], moderator)
        offset = update['update_id'] + 1
    return offset


def run(listen_seconds=0, generate_after_hour=9):
    moderator = os.getenv('TELEGRAM_MODERATOR_USER_ID', '').strip()
    if not moderator.isdigit():
        raise RuntimeError('Add TELEGRAM_MODERATOR_USER_ID as your numeric PERSONAL Telegram user ID in repository Actions secrets.')
    webhook = telegram('getWebhookInfo', {})
    if webhook.get('url'):
        raise RuntimeError('This bot has an active webhook, so polling cannot work. Remove the webhook (deleteWebhook) or use a dedicated bot.')
    state = load_json(STATE, {})
    print('State at start:', state.get('date'), state.get('status', 'idle'))
    if state.get('date') != today() and now_ist().hour >= generate_after_hour:
        print('Daily candidate due; generating')
        generate()
    deadline = time.monotonic() + listen_seconds
    offset = None
    try:
        while True:
            state = load_json(STATE, {})
            if state.get('date') != today() or state.get('status') not in ACTIVE:
                break
            if state['status'] in ('rejected', 'generating') and time.time() >= state.get('retry_after', 0):
                generate()
                continue
            remaining = deadline - time.monotonic()
            offset = poll(offset, int(min(50, max(0, remaining))), moderator)
            if remaining <= 0:
                break
    finally:
        if offset is not None:
            telegram_ui('getUpdates', {'offset': offset, 'timeout': 0, 'limit': 1})  # confirm processed updates
    state = load_json(STATE, {})
    print('State at end:', state.get('date'), state.get('status', 'idle'))
    return state


def should_continue():
    state = load_json(STATE, {})
    return state.get('date') == today() and state.get('status') in ACTIVE


# ---------------------------------------------------------------- publishing

def public_image_url(candidate):
    urls = [candidate.get('public_image_url')]
    repo = os.getenv('GITHUB_REPOSITORY', '').strip()
    if repo and candidate.get('image_path'):
        urls.append(f'https://raw.githubusercontent.com/{repo}/main/{candidate["image_path"]}')
    for url in filter(None, urls):
        try:
            response = requests.get(url, timeout=30)
        except requests.RequestException:
            continue
        if response.status_code == 200 and response.headers.get('Content-Type', '').startswith('image/'):
            return url
    return None


def publish_approved():
    state = load_json(STATE, {})
    if state.get('date') != today() or state.get('status') != 'approved_pending_instagram':
        print('No approved candidate waiting for publication')
        return
    if os.getenv('INSTAGRAM_PUBLISH_ENABLED', '').lower() != 'true':
        print('Approved candidate saved. Instagram publishing is disabled (set repo variable INSTAGRAM_PUBLISH_ENABLED=true).')
        return
    candidate = state['approved_candidate']
    url = public_image_url(candidate)
    if not url:
        raise RuntimeError('Approved image is not yet publicly available; the next run will retry')
    candidate['public_image_url'] = url
    state['approved_candidate'] = candidate
    save_json(STATE, state)
    try:
        from src.instagram_publisher import publish
        publish()
    except Exception:
        state['status'] = 'publish_needs_review'
        save_json(STATE, state)
        notify('⚠️ Instagram publishing failed for ' + candidate['id'] + '. Check Instagram before retrying to avoid duplicates.')
        raise RuntimeError('Publishing failed; inspect Instagram before retrying to avoid duplicates') from None
    record_history(candidate, 'posted')
    notify('📸 Approved meme published to Instagram: ' + candidate['id'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['generate', 'run', 'publish'])
    parser.add_argument('--listen', type=int, default=0, help='seconds to keep listening for Telegram decisions')
    args = parser.parse_args()
    if args.mode == 'generate':
        generate()
    elif args.mode == 'publish':
        publish_approved()
    else:
        run(args.listen)
