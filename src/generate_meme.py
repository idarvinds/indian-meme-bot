"""Gemini text generation with picture templates and source-ID grounding."""
import json
import os
import time

import requests

from src.config import GEMINI_API_KEY, PUBLIC_BASE_URL  # noqa: F401  (PUBLIC_BASE_URL used by pipeline)
from src.full_width_layout import render
from src.template_retry import concept
from src.trends import collect_signals  # noqa: F401  (used by pipeline)
from src.visual_memes import attach_source  # noqa: F401  (re-exported for tests)

API = 'https://generativelanguage.googleapis.com/v1beta'


def api_request(method, resource, **kwargs):
    """Gemini call with patient retries: the free tier often answers 503/429 under load."""
    for wait in (0, 15, 45, 90):
        if wait:
            print('Gemini busy; retrying in', wait, 'seconds')
            time.sleep(wait)
        try:
            return _api_request(method, resource, **kwargs)
        except RuntimeError as error:
            if not any(code in str(error) for code in ('HTTP 503', 'HTTP 429', 'HTTP 500', 'network request failed')):
                raise
            last = error
    raise last


def _api_request(method, resource, **kwargs):
    try:
        response = requests.request(method, API + '/' + resource, headers={'x-goog-api-key': GEMINI_API_KEY}, timeout=60, **kwargs)
    except requests.RequestException:
        raise RuntimeError('Gemini network request failed; retry later') from None
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError('Gemini returned a non-JSON response') from None
    if not response.ok:
        message = str(payload.get('error', {}).get('message', 'Unknown API error'))
        if GEMINI_API_KEY:
            message = message.replace(GEMINI_API_KEY, '[REDACTED]')
        raise RuntimeError('Gemini HTTP ' + str(response.status_code) + ': ' + message)
    return payload


def available_models():
    models, token = [], None
    while True:
        params = {'pageSize': 1000}
        if token:
            params['pageToken'] = token
        page = api_request('GET', 'models', params=params)
        models.extend(m['name'].removeprefix('models/') for m in page.get('models', []) if 'generateContent' in m.get('supportedGenerationMethods', []))
        token = page.get('nextPageToken')
        if not token:
            return models


def ask_gemini(signals, rejected, recent=None, **options):
    if not GEMINI_API_KEY:
        raise RuntimeError('Missing GEMINI_API_KEY secret')
    model = os.getenv('GEMINI_MODEL', '').strip().removeprefix('models/')
    if model not in available_models():
        raise RuntimeError('Configured Gemini model unavailable; no automatic paid-model switch attempted')

    def request(prompt):
        payload = api_request('POST', 'models/' + model + ':generateContent', json={
            'contents': [{'parts': [{'text': prompt}]}],
            'generationConfig': {'temperature': 1.0, 'responseMimeType': 'application/json'},
        })
        candidates = payload.get('candidates', [])
        if not candidates:
            raise RuntimeError('Gemini returned no concept')
        text = ''.join(p.get('text', '') for p in candidates[0].get('content', {}).get('parts', []) if not p.get('thought'))
        try:
            return json.loads(text)
        except ValueError:
            raise ValueError('response was not valid JSON') from None

    return concept(signals, rejected, request, recent=recent, **options)


def ask_json(prompt):
    """One JSON answer from the configured free Gemini model (used for monthly topic planning)."""
    if not GEMINI_API_KEY:
        raise RuntimeError('Missing GEMINI_API_KEY secret')
    model = os.getenv('GEMINI_MODEL', '').strip().removeprefix('models/')
    payload = api_request('POST', 'models/' + model + ':generateContent', json={
        'contents': [{'parts': [{'text': prompt}]}],
        'generationConfig': {'temperature': 0.9, 'responseMimeType': 'application/json'},
    })
    parts = (payload.get('candidates') or [{}])[0].get('content', {}).get('parts', [])
    return json.loads(''.join(p.get('text', '') for p in parts if not p.get('thought')))


def render_meme(idea, output_path, watermark_text=''):
    render(idea, output_path, watermark_text)
