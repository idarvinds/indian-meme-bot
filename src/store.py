"""All bot state lives in two JSON files committed to the repo (free, diffable):

state/candidates.json  every meme ever generated, with its status and Instagram stats
state/meta.json        per-day counters, learned pillar weights, processed update IDs
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.config import ROOT, STATE_DIR, load_json, save_json

IST = ZoneInfo('Asia/Kolkata')
SETTINGS_FILE = ROOT / 'config' / 'settings.json'
CANDIDATES_FILE = STATE_DIR / 'candidates.json'
META_FILE = STATE_DIR / 'meta.json'
LEGACY_FILES = ('state.json', 'history.json', 'rejected_topics.json', 'telegram_offset.json')

DEFAULT_SETTINGS = {
    'watermark': '', 'posts_per_day': 3, 'post_slots_ist': ['13:00', '19:30', '21:30'], 'batch_hour_ist': 8,
    'batch_size': 6, 'reels_per_batch': 2, 'queue_target_days': 2, 'max_candidates_per_day': 24,
    'pending_expiry_hours': 30, 'timely_expiry_hours': 36, 'breaking_min_searches': 100000,
    'max_breaking_per_day': 2, 'reel_seconds': 7, 'reel_keep_audio': True, 'pillars': {},
}

# name: (what it covers, news feeds that feed it, evergreen = may be joked about without a headline)
PILLARS = {
    'viral_trend': ('Whatever India is searching for and talking about most today', ('google_trends', 'viral_news', 'india_news'), False),
    'cricket': ('Cricket: matches, players, selections, fan reactions', ('cricket_news', 'google_trends'), False),
    'bollywood_ott': ('Bollywood, OTT shows, celebrities, trailers, box office', ('entertainment_news', 'google_trends'), False),
    'tech_money': ('Phones, apps, UPI, salaries, EMIs, stock market, startups, prices', ('tech_money_news', 'google_trends', 'india_news'), False),
    'office': ('Office life: managers, meetings, appraisals, WFH, hikes, Monday blues', (), True),
    'college': ('Students: exams, results, hostel, placements, coaching, assignments', (), True),
    'family': ('Desi family: mummy-papa, relatives, siblings, shaadi season, rishtas', (), True),
    'food': ('Food: chai, street food, Swiggy/Zomato, diets, mummy ka khana', (), True),
    'regional': ('Regional India: city and state quirks, North vs South, languages; affectionate, never mocking', (), True),
    'festivals_seasons': ('Current festival, weather or season (winter, monsoon, wedding season, exam season)', ('india_news',), True),
}


TEMPLATE_COOLDOWN_DAYS = 30   # a template used once is not offered again for this long
HISTORY_DAYS = 35


def now_ist():
    return datetime.now(IST)


def today():
    return now_ist().strftime('%Y-%m-%d')


def utc_now():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or utc_now()).isoformat(timespec='seconds')


def parse_iso(text):
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def hours_since(text, now=None):
    dt = parse_iso(text)
    return None if dt is None else ((now or utc_now()) - dt).total_seconds() / 3600


def settings():
    merged = dict(DEFAULT_SETTINGS)
    merged.update(load_json(SETTINGS_FILE, {}))
    pillars = {name: 1.0 for name in PILLARS}
    pillars.update({k: float(v) for k, v in (merged.get('pillars') or {}).items() if k in PILLARS})
    merged['pillars'] = pillars
    return merged


class Store:
    def __init__(self):
        self.candidates = load_json(CANDIDATES_FILE, None)
        self.meta = load_json(META_FILE, {})
        if self.candidates is None:
            self.candidates = migrate_legacy()
        self.day()  # roll the per-day counters

    def save(self):
        # Keep at least the last HISTORY_DAYS of memes (the template cooldown reads them), and never fewer than 600.
        cutoff = (now_ist() - timedelta(days=HISTORY_DAYS)).strftime('%Y-%m-%d')
        keep = [c for i, c in enumerate(self.candidates) if i >= len(self.candidates) - 600 or c.get('date', '') >= cutoff]
        save_json(CANDIDATES_FILE, keep)
        self.meta['seen_updates'] = self.meta.get('seen_updates', [])[-400:]
        save_json(META_FILE, self.meta)
        for name in LEGACY_FILES:  # migrated; keep the repo tidy
            path = STATE_DIR / name
            if path.exists():
                path.unlink()

    def day(self):
        day = self.meta.get('day') or {}
        if day.get('date') != today():
            if day.get('date'):
                self.meta['previous_day'] = day  # a late slot's grace window can run past midnight
            day = {'date': today(), 'generated': 0, 'errors': 0, 'breaking': 0, 'slots_done': [], 'batch_done': False, 'notices': []}
            self.meta['day'] = day
        return day

    def get(self, candidate_id):
        return next((c for c in self.candidates if c.get('id') == candidate_id), None)

    def add(self, candidate):
        self.candidates.append(candidate)

    def by_status(self, *statuses):
        return [c for c in self.candidates if c.get('status') in statuses]

    def next_id(self):
        prefix = 'meme_' + today().replace('-', '') + '_'
        used = [int(c['id'][len(prefix):]) for c in self.candidates if str(c.get('id', '')).startswith(prefix) and c['id'][len(prefix):].isdigit()]
        return prefix + str(max(used, default=0) + 1)

    def seen(self, update_id):
        return update_id in self.meta.get('seen_updates', [])

    def mark_seen(self, update_id):
        self.meta.setdefault('seen_updates', []).append(update_id)

    def queue(self):
        """Approved, not yet posted. Urgent first, then timely (news) memes, then evergreen."""
        items = self.by_status('approved')
        return sorted(items, key=lambda c: (not c.get('urgent'), not c.get('timely'), c.get('approved_at') or ''))

    def recent_context(self, template_days=None, topic_days=5):
        """template_ids: every template used in the last TEMPLATE_COOLDOWN_DAYS, least recently used first."""
        recent = [c for c in self.candidates if c.get('status') not in ('expired_unseen',)]
        cutoff = (now_ist() - timedelta(days=topic_days)).strftime('%Y-%m-%d')
        template_cutoff = (now_ist() - timedelta(days=template_days or TEMPLATE_COOLDOWN_DAYS)).strftime('%Y-%m-%d')
        last_used = {}
        for c in recent:
            template_id = str((c.get('template') or {}).get('id', ''))
            if template_id and c.get('date', '') >= template_cutoff:
                last_used.pop(template_id, None)
                last_used[template_id] = c['date']
        from src.topics import ANGLE_COOLDOWN_DAYS, SIMILAR_DAYS, subject
        angle_cutoff = (now_ist() - timedelta(days=ANGLE_COOLDOWN_DAYS)).strftime('%Y-%m-%d')
        similar_cutoff = (now_ist() - timedelta(days=SIMILAR_DAYS)).strftime('%Y-%m-%d')
        angles = {}
        for c in recent:
            if c.get('angle') and c.get('date', '') >= angle_cutoff:
                angles[c['angle']] = max(angles.get(c['angle'], ''), c['date'])
        return {
            'template_ids': list(last_used),
            'angles': angles,
            'recent_subjects': [subject(c) for c in recent if c.get('date', '') >= similar_cutoff and c.get('topic')][-60:],
            'topics': [c['topic'] for c in reversed(recent) if c.get('date', '') >= cutoff and c.get('topic')][:15],
        }

    def rejected_today(self):
        return [{'topic': c.get('topic'), 'template_id': str(c.get('template', {}).get('id', '')), 'template_name': c.get('template', {}).get('name', ''), 'reason': 'rejected by moderator'}
                for c in self.candidates if c.get('date') == today() and c.get('status') in ('rejected', 'superseded')]


def migrate_legacy():
    """One-time import of the old single-candidate state so its buttons keep working."""
    candidates = []
    for entry in load_json(STATE_DIR / 'history.json', []):
        candidates.append({'id': entry.get('id'), 'date': entry.get('date'), 'topic': entry.get('topic', ''), 'kind': 'image', 'pillar': 'viral_trend',
                           'template': {'id': entry.get('template_id', ''), 'name': entry.get('template_name', '')}, 'source_url': entry.get('source_url', ''),
                           'status': {'pending': 'expired', 'approved': 'expired'}.get(entry.get('status'), entry.get('status') or 'expired')})
    state = load_json(STATE_DIR / 'state.json', {})
    current = state.get('current_candidate')
    if current and state.get('status') == 'pending' and state.get('date') == today():
        existing = next((c for c in candidates if c['id'] == current['id']), None)
        if existing:
            candidates.remove(existing)
        candidates.append(dict(current, kind='image', pillar=current.get('category') or 'viral_trend', status='pending', timely=True,
                               created_at=current.get('template_fetched_at') or iso(), media_path=current.get('image_path')))
    return candidates
