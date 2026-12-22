"""The meme engine. Every run: read Telegram decisions -> do whatever is due -> save.

Due work: the morning batch, posting at the next time slot, Instagram stats for posts
that are 24h/72h old, an urgent meme when something huge trends, expiring stale memes.

Two ways decisions arrive:
- worker mode (Telegram webhook points at the Cloudflare Worker): the free worker receives
  button taps instantly, stores them, and triggers this workflow; its cron is the clock.
- polling mode (fallback): this run long-polls Telegram and re-dispatches itself.
"""
import argparse
import hashlib
import json
import os
import random
import sys
import time
from datetime import timedelta

import requests

from src import generate_meme as generator
from src import gifs, library, reels, topics
from src.crosspost import crosspost
from src import telegram as tg
from src.config import PUBLIC_BASE_URL, ROOT, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from src.instagram_publisher import available as ig_available, engagement_score, insights as ig_insights, publish as ig_publish
from src.store import PILLARS, Store, hours_since, iso, now_ist, parse_iso, settings, today, utc_now

EXPLORE_EVERY = 6
MIN_LEARN_REACH = 20
MAX_ERRORS_PER_DAY = 8
SLOT_GRACE_HOURS = 3
PRUNE_AFTER_DAYS = 14
HELP = ('Commands:\n/more [n] - make n more memes now (default 3)\n/queue - approved memes waiting to post\n/status - today, queue, what works best\n'
        '/batch - run the daily batch again\n/refresh - update templates and GIFs to the latest trending now\n/topics - topics covered this week\n/ban, /boost, /unban <topic> - steer topics\n/retry <id> - re-queue a meme whose publishing failed\n/pause - stop generating and posting\n/resume - start again')


REDEPLOY_ON_ATTEMPTS = (1, 3, 6, 10, 15)


def request_redeploy():
    """Ask the workflow's save step to re-run the GitHub Pages upload (e.g. after a Pages outage)."""
    from src import store as store_module
    path = store_module.STATE_DIR / 'redeploy'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(iso() + '\n', encoding='utf-8')


def moderator_id():
    return os.getenv('TELEGRAM_MODERATOR_USER_ID', '').strip()


def derived_secret(label):
    """Shared secrets for the worker, derived from the bot token so there is nothing extra to configure."""
    return hashlib.sha256((label + ':' + TELEGRAM_BOT_TOKEN).encode()).hexdigest()


def configured_worker_url():
    try:
        return str(json.loads((ROOT / 'config' / 'worker.json').read_text(encoding='utf-8')).get('url', '')).rstrip('/')
    except (OSError, ValueError):
        return ''


def worker_url():
    """The worker's base URL if Telegram's webhook points at it (set by the Connect workflow).

    If Telegram can't be reached this run, assume the configured worker is still in charge
    rather than failing the whole run over a network blip."""
    try:
        url = str(tg.call('getWebhookInfo', {}).get('url', ''))
    except RuntimeError as error:
        fallback = configured_worker_url()
        if not fallback:
            raise
        print('Warning:', error, '- using the configured worker', fallback)
        return fallback
    return url[:-len('/telegram')] if url.endswith('/telegram') else ''


def publishing_enabled():
    return os.getenv('INSTAGRAM_PUBLISH_ENABLED', '').strip().lower() == 'true'


def slim_template(template):
    return {k: template[k] for k in ('id', 'name', 'group', 'panels', 'image_url', 'video_url', 'path', 'added', 'source') if k in template}


class Engine:
    def __init__(self, store=None, cfg=None, rng=random):
        self.st = store or Store()
        self.cfg = cfg or settings()
        self.rng = rng
        self._signals = None

    # ------------------------------------------------------------ inputs
    def signals(self):
        if self._signals is None:
            self._signals = generator.collect_signals()
        return self._signals

    def handle_updates(self, updates, answer=False):
        work = []
        for update in sorted(updates, key=lambda u: u.get('update_id', 0)):
            update_id = update.get('update_id')
            if update_id is None or self.st.seen(update_id):
                continue
            self.st.mark_seen(update_id)
            if update.get('callback_query'):
                work += self.handle_callback(update['callback_query'], answer)
            elif update.get('message'):
                self.handle_message(update['message'])
            elif update.get('channel_post'):
                self.handle_message(update['channel_post'], channel=True)
        self.st.save()
        for item in work:
            self.do_work(*item)

    def handle_callback(self, cb, answer):
        def reply(text):
            if answer:
                tg.ui('answerCallbackQuery', {'callback_query_id': cb['id'], 'text': text})

        data = cb.get('data', '')
        if data == 'x':
            reply('Already handled')
            return []
        if str(cb.get('from', {}).get('id', '')) != moderator_id():
            reply('Only the moderator can decide')
            return []
        code, _, candidate_id = data.partition(':')
        action = tg.ACTIONS.get(code)
        c = self.st.get(candidate_id)
        message = cb.get('message', {})
        valid = c and action and message.get('message_id') == c.get('telegram_message_id') and str(message.get('chat', {}).get('id', '')) == str(TELEGRAM_CHAT_ID).strip()
        print('Decision:', action, candidate_id, '| valid:', bool(valid), '| status:', c.get('status') if c else None)
        if not valid:
            reply('Expired or unknown meme')
            return []
        if c['status'] != 'pending' and not (action == 'post_now' and c['status'] == 'approved'):
            reply('Already ' + c['status'])
            tg.set_label(c, status_label(c))
            return []
        reply(tg.LABELS[action])
        if action == 'approve':
            c.update(status='approved', approved_at=iso())
            position = [q['id'] for q in self.st.queue()].index(c['id']) + 1
            tg.set_label(c, '✅ Approved · #' + str(position) + ' in queue')
            return []
        if action == 'reject':
            c.update(status='rejected', decided_at=iso())
            tg.set_label(c, '❌ Rejected')
            return [('replace', c['id'])]
        if action == 'recaption':
            c.update(status='superseded', decided_at=iso())
            tg.set_label(c, '✍️ Rewritten below')
            return [('recaption', c['id'])]
        c.update(status='approved', approved_at=c.get('approved_at') or iso(), urgent=True, post_now=True)
        tg.set_label(c, '⚡ Posting now…')
        return [('post_now', c['id'])]

    def handle_message(self, message, channel=False):
        own_channel = channel and str(message.get('chat', {}).get('id', '')) == str(tg.TELEGRAM_CHAT_ID)
        if str(message.get('from', {}).get('id', '')) != moderator_id() and not own_channel:
            return
        chat = message.get('chat', {}).get('id')
        words = (message.get('text') or '').strip().split()
        if not words:
            return
        command = words[0].split('@')[0].lower()
        say = lambda text: tg.notify(text, chat)
        if command == '/more':
            n = int(words[1]) if len(words) > 1 and words[1].isdigit() else 3
            say('Making ' + str(min(n, 6)) + ' more memes…')
            self.batch(min(max(n, 1), 6), announce=False)
        elif command == '/batch':
            self.st.day()['batch_done'] = True
            self.batch()
        elif command == '/queue':
            queue = self.st.queue()
            say('Queue is empty.' if not queue else '\n'.join(str(i + 1) + '. ' + ('🎬 ' if q.get('kind') == 'reel' else '🖼 ') + q.get('topic', '') for i, q in enumerate(queue)))
        elif command == '/status':
            say(self.status())
        elif command == '/pause':
            self.st.meta['paused'] = True
            say('⏸ Paused: no new memes or posts until /resume.')
        elif command == '/resume':
            self.st.meta['paused'] = False
            say('▶️ Resumed.')
        elif command == '/refresh':
            say('Refreshing templates and GIFs to what is trending now…')
            self.monthly_refresh(force=True)
        elif command == '/topics':
            say(self.topics_report())
        elif command in ('/ban', '/boost', '/unban') and len(words) > 1:
            say(self.change_topic_pref(command, ' '.join(words[1:])))
        elif command == '/retry' and len(words) > 1:
            c = self.st.get(words[1])
            if c and c.get('status') == 'publish_failed':
                c.update(status='approved', urgent=True)
                say('Re-queued ' + c['id'] + ' at the front.')
            else:
                say('No failed meme with that id.')
        else:
            say(HELP)

    # ------------------------------------------------------------ actions
    def do_work(self, kind, candidate_id):
        c = self.st.get(candidate_id)
        if not c:
            return
        if kind == 'replace':
            self.generate(c.get('pillar', 'viral_trend'), c.get('kind', 'image'), exclude=[str(c.get('template', {}).get('id', ''))])
        elif kind == 'recaption':
            source = c.get('source') or ({'title': c.get('topic', ''), 'link': c['source_url'], 'feed': 'india_news'} if c.get('source_url') else None)
            self.generate(c.get('pillar', 'viral_trend'), c.get('kind', 'image'), templates=[c['template']] if c.get('template', {}).get('panels') else None,
                          sources=[source] if source else [], avoid_captions=[c.get('caption', '')] + list(c.get('panel_text', [])), urgent=c.get('urgent', False))
        elif kind == 'post_now':
            self.publish(c)

    def generate(self, pillar, kind='image', exclude=(), templates=None, sources=None, avoid_captions=(), urgent=False, angle=None):
        day = self.st.day()
        if day['generated'] >= int(self.cfg['max_candidates_per_day']):
            if 'cap' not in day['notices']:
                day['notices'].append('cap')
                tg.notify('Daily limit of ' + str(self.cfg['max_candidates_per_day']) + ' memes reached; more tomorrow.')
            return None
        if day['errors'] >= MAX_ERRORS_PER_DAY:
            return None
        desc, feeds, evergreen = PILLARS.get(pillar, PILLARS['viral_trend'])
        try:
            recent = self.st.recent_context()
            if angle is None and sources is None and not urgent:
                prefs = self.topic_prefs()
                angle = topics.choose_angle(pillar, recent['angles'], library.load().get('angles', []), prefs['banned_angles'], self.rng, today=today())
            if kind == 'reel' and templates is None:
                templates = gifs.search(pillar, avoid=recent['template_ids'], rng=self.rng, library_gifs=library.load().get('gifs', [])) or None
            idea = generator.ask_gemini(self.signals(), self.st.rejected_today(), recent, pillar=(pillar, desc, feeds, evergreen), kind=kind,
                                        exclude=exclude, templates=templates, sources=sources, avoid_captions=[a for a in avoid_captions if a], angle=angle)
            candidate_id = self.st.next_id()
            path = ROOT / 'generated' / (candidate_id + ('.mp4' if kind == 'reel' else '.jpg'))
            width = height = None
            if kind == 'reel':
                width, height, _ = reels.render_reel(idea, path, self.cfg['watermark'], self.cfg['reel_seconds'], self.cfg['reel_keep_audio'])
            else:
                generator.render_meme(idea, path, self.cfg['watermark'])
            caption = idea['caption'].strip() + ('\n\n' + ' '.join(idea['hashtags']) if idea.get('hashtags') else '')
            candidate = {
                'id': candidate_id, 'date': today(), 'created_at': iso(), 'kind': kind, 'pillar': pillar, 'urgent': urgent,
                'timely': idea.get('timely', True), 'topic': idea['topic'], 'caption': caption, 'panel_text': idea['panel_text'],
                'hashtags': idea.get('hashtags', []), 'template': slim_template(idea['template']), 'source': idea.get('source'),
                'source_url': idea.get('source_url', ''), 'why_relevant': idea.get('why_relevant', ''), 'status': 'pending', 'angle': angle,
                'media_path': path.relative_to(ROOT).as_posix(), 'public_url': PUBLIC_BASE_URL + '/generated/' + path.name,
            }
            candidate['telegram_message_id'] = tg.send_candidate(candidate, path, width, height)
        except Exception as error:
            day['errors'] += 1
            print('Generation failed:', pillar, kind, type(error).__name__, str(error)[:300])
            tg.notify('⚠️ Could not make a ' + pillar.replace('_', ' ') + ' ' + kind + ': ' + str(error)[:250])
            self.st.save()
            return None
        day['generated'] += 1
        self.st.add(candidate)
        self.st.save()
        print('Candidate sent:', candidate_id, kind, pillar, '|', candidate['template'].get('name'))
        return candidate

    def topic_prefs(self):
        prefs = self.st.meta.setdefault('topic_prefs', {})
        prefs.setdefault('banned', [])
        prefs.setdefault('boosted', [])
        prefs.setdefault('banned_angles', [])
        return prefs

    def pillar_weights(self):
        """Settings x learned performance x your /boost, kept within 0.5x-2x so no topic takes over or dies out."""
        learned, prefs = self.st.meta.get('learned_pillars', {}), self.topic_prefs()
        recent = [c.get('pillar') for c in self.st.candidates if (hours_since(c.get('created_at')) or 1e9) < 72]
        weights = {}
        for p in PILLARS:
            if p in prefs['banned']:
                continue
            factor = learned.get(p, 1.0) * (1.5 if p in prefs['boosted'] else 1.0)
            weights[p] = self.cfg['pillars'].get(p, 1.0) * min(2.0, max(0.5, factor)) / (1 + recent.count(p))
        return weights or {p: 1.0 for p in PILLARS}

    def least_used_pillar(self, weights):
        last = {p: '' for p in weights}
        for c in self.st.candidates:
            if c.get('pillar') in last:
                last[c['pillar']] = max(last[c['pillar']], c.get('created_at', ''))
        return min(last, key=lambda p: (last[p], self.rng.random()))

    def choose_pillars(self, n):
        weights = self.pillar_weights()
        chosen = []
        if n >= EXPLORE_EVERY:  # about 1 meme in 6 goes to the topic used least recently
            chosen.append(self.least_used_pillar(weights))
        while len(chosen) < n:
            pool = {p: w for p, w in weights.items() if p not in chosen} or weights
            keyed = sorted(pool, key=lambda p: self.rng.random() ** (1.0 / max(pool[p], 0.01)), reverse=True)
            chosen.append(keyed[0])
        return chosen

    def gif_count(self, n):
        """How many of the next n memes are video memes (Reels: captioned GIFs or animated templates), so that
        over the last week videos make up video_share (70%) of everything made, even across small /more batches."""
        share = min(1.0, max(0.0, float(self.cfg.get('video_share', self.cfg.get('gif_share', 0.7)))))
        week = (now_ist() - timedelta(days=7)).strftime('%Y-%m-%d')
        recent = [c for c in self.st.candidates if c.get('date', '') >= week and not c.get('urgent')]
        gifs_made = sum(1 for c in recent if c.get('kind') == 'reel')
        return min(n, max(0, round((len(recent) + n) * share) - gifs_made))

    def batch(self, n=None, announce=True):
        queue = len(self.st.queue())
        if n is None:
            n = int(self.cfg['batch_size'])
            if queue >= int(self.cfg['posts_per_day']) * int(self.cfg['queue_target_days']):
                n = max(2, n // 2)  # queue is healthy; save Gemini quota
        reels_n = self.gif_count(n)
        kinds = ['reel'] * reels_n + ['image'] * (n - reels_n)
        self.rng.shuffle(kinds)
        if announce:
            tg.notify('🌅 Today\'s batch: ' + str(n) + ' memes (' + str(reels_n) + ' video memes, ' + str(n - reels_n) + ' picture memes) coming up. Queue has ' + str(queue) + ' approved.')
        made = sum(1 for pillar, kind in zip(self.choose_pillars(n), kinds) if self.generate(pillar, kind))
        print('Batch made', made, 'of', n)
        return made

    # ------------------------------------------------------------ publishing
    def media_url(self, c):
        urls = [c.get('public_url') or (PUBLIC_BASE_URL + '/' + c.get('media_path', ''))]
        repo = os.getenv('GITHUB_REPOSITORY', '').strip()
        if repo and c.get('kind') != 'reel' and c.get('media_path'):
            urls.append('https://raw.githubusercontent.com/' + repo + '/main/' + c['media_path'])
        for url in filter(None, urls):
            try:
                response = requests.get(url, timeout=30, stream=True)
                ok = response.status_code == 200 and response.headers.get('Content-Type', '').split('/')[0] in ('image', 'video')
                response.close()
            except requests.RequestException:
                ok = False
            if ok:
                return url
        return None

    def publish(self, c):
        if not publishing_enabled():
            tg.notify('Instagram publishing is off (set repository variable INSTAGRAM_PUBLISH_ENABLED=true). ' + c['id'] + ' stays queued.')
            return False
        url = self.media_url(c)
        if not url:
            c['publish_attempts'] = c.get('publish_attempts', 0) + 1
            print('Media not public yet for', c['id'])
            if c['publish_attempts'] in REDEPLOY_ON_ATTEMPTS:
                request_redeploy()
            if c['publish_attempts'] == 8:
                tg.notify('⚠️ ' + c['id'] + ' media is still not publicly reachable after several GitHub Pages re-uploads. It stays queued and will post once the upload works; GitHub status: githubstatus.com')
            return False
        try:
            media_id = ig_publish(c, url)
        except Exception as error:
            c.update(status='publish_failed', error=str(error)[:300])
            tg.set_label(c, '⚠️ Publish failed')
            tg.notify('⚠️ Instagram publishing failed for ' + c['id'] + ': ' + str(error)[:250] + '\nCheck Instagram first, then send /retry ' + c['id'] + ' if it is not there.')
            self.st.save()
            return False
        c.update(status='posted', posted_at=iso(), ig_media_id=media_id, post_now=False)
        self.st.save()
        print('Published', c['id'], 'as', media_id)
        results = crosspost(c, url, str(ROOT / c['media_path']) if c.get('media_path') else '')
        if results:
            c['crossposts'] = results
            failed = {k: v['error'] for k, v in results.items() if 'error' in v}
            for platform, error in failed.items():
                tg.notify('⚠️ Posted on Instagram, but ' + {'facebook': 'Facebook', 'x': 'X'}[platform] + ' failed for ' + c['id'] + ': ' + error)
            print('Cross-posted', c['id'], {k: ('error' if 'error' in v else v['id']) for k, v in results.items()})
        marks = ''.join(' · ' + {'facebook': 'FB', 'x': 'X'}[k] + (' ✓' if 'id' in v else ' ✗') for k, v in results.items())
        tg.set_label(c, '📸 Posted ' + now_ist().strftime('%d %b %H:%M') + ' · IG ✓' + marks)
        self.st.save()
        return True

    def pick_next(self):
        """Next approved meme: urgent first; otherwise a topic not posted today and different from the
        last post; then whichever of video/picture keeps the last 10 posts near 70% videos; then the
        topic posted longest ago."""
        queue = self.st.queue()
        if not queue:
            return None
        if queue[0].get('urgent'):
            return queue[0]
        posted = sorted((c for c in self.st.candidates if c.get('status') == 'posted'), key=lambda c: c.get('posted_at', ''))
        last = posted[-1] if posted else {}
        posted_today = {c.get('pillar') for c in posted if (c.get('posted_at') or '')[:10] == today()}
        last_posted = {}
        for c in posted:
            last_posted[c.get('pillar')] = c.get('posted_at', '')
        # keep the last 10 posts near video_share (70%) videos
        last_ten = posted[-10:]
        video_share = float(self.cfg.get('video_share', self.cfg.get('gif_share', 0.7)))
        want = 'reel' if not last_ten or sum(c.get('kind') == 'reel' for c in last_ten) / len(last_ten) < video_share else 'image'

        def rank(item):
            index, c = item
            return (c.get('pillar') in posted_today,
                    c.get('pillar') == last.get('pillar'),
                    c.get('kind') != want,
                    last_posted.get(c.get('pillar'), ''),
                    index)
        return min(enumerate(queue), key=rank)[1]

    def publish_due_slot(self):
        if not publishing_enabled():
            return
        now, day = now_ist(), self.st.day()
        yesterday = self.st.meta.get('previous_day') or {}
        slots = []
        if yesterday.get('date') == (now - timedelta(days=1)).strftime('%Y-%m-%d'):
            # e.g. the 21:30 slot keeps its grace window after midnight
            slots += [(yesterday, slot, -1) for slot in self.cfg['post_slots_ist']]
        slots += [(day, slot, 0) for slot in self.cfg['post_slots_ist']]
        for record, slot, offset in slots:
            hour, minute = (int(x) for x in slot.split(':'))
            at = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=offset)
            if slot in record.setdefault('slots_done', []) or now < at or (now - at).total_seconds() > SLOT_GRACE_HOURS * 3600:
                continue
            day = record
            c = self.pick_next()
            if c is None:
                day['slots_done'].append(slot)
                if 'empty_' + slot not in day['notices']:
                    day['notices'].append('empty_' + slot)
                    tg.notify('📭 Nothing approved to post for the ' + slot + ' slot. Approve something or send /more.')
                return
            if self.publish(c):
                day['slots_done'].append(slot)
            return  # one post per run

    # ------------------------------------------------------------ housekeeping
    def expire(self):
        for c in self.st.candidates:
            age = hours_since(c.get('created_at'))
            if age is None:
                continue
            if c.get('status') == 'pending' and age > float(self.cfg['pending_expiry_hours']):
                c['status'] = 'expired'
                tg.set_label(c, '⌛ Expired')
            elif c.get('status') == 'approved' and c.get('timely') and not c.get('urgent') and age > float(self.cfg['timely_expiry_hours']):
                c['status'] = 'expired'
                tg.set_label(c, '⌛ Too old to post')

    def collect_insights(self, limit=6):
        if not ig_available():
            return
        changed = 0
        for c in self.st.candidates:
            if changed >= limit:
                break
            if c.get('status') != 'posted' or not c.get('ig_media_id'):
                continue
            age = hours_since(c.get('posted_at')) or 0
            for key, hours in (('insights_24h', 24), ('insights_72h', 72)):
                if age >= hours and key not in c:
                    try:
                        stats = ig_insights(c['ig_media_id'])
                        stats['score'] = engagement_score(stats)
                    except Exception as error:
                        stats = {'error': str(error)[:200]}
                    c[key] = stats
                    changed += 1
        if changed:
            self.learn()

    def learn(self):
        """Nudge pillar weights toward what this audience shares and saves.

        Scores are pooled (total weighted interactions / total reach) and posts that reached fewer
        than MIN_LEARN_REACH accounts are ignored: one like on a post seen by one person is not a signal."""
        cutoff = utc_now() - timedelta(days=30)
        rows = []
        for c in self.st.candidates:
            stats = c.get('insights_72h') if 'score' in (c.get('insights_72h') or {}) else c.get('insights_24h')
            if c.get('status') == 'posted' and stats and 'score' in stats and (parse_iso(c.get('posted_at')) or cutoff) >= cutoff \
                    and int(stats.get('reach', 0)) >= MIN_LEARN_REACH:
                points = stats.get('shares', 0) * 4 + stats.get('saved', 0) * 3 + stats.get('comments', 0) * 2 + stats.get('likes', 0)
                rows.append((c.get('pillar'), c.get('kind'), points, int(stats['reach'])))
        if len(rows) < 4:
            self.st.meta['learned_pillars'] = {}
            return
        overall = (sum(r[2] for r in rows) / sum(r[3] for r in rows)) or 1e-9

        def factor(group):
            rate = sum(r[2] for r in group) / max(sum(r[3] for r in group), 1)
            return round(max(0.6, min(1.8, 1 + (rate / overall - 1) * min(1.0, len(group) / 5))), 2)
        self.st.meta['learned_pillars'] = {p: factor([r for r in rows if r[0] == p]) for p in {r[0] for r in rows}}
        reels = [r for r in rows if r[1] == 'reel']
        self.st.meta['learned_reel_factor'] = factor(reels) if len(reels) >= 2 else 1.0

    def check_breaking(self):
        day, now = self.st.day(), now_ist()
        if day['breaking'] >= int(self.cfg['max_breaking_per_day']) or not 9 <= now.hour < 23 or not day['batch_done']:
            return
        last = hours_since(self.st.meta.get('breaking_checked_at'))
        if last is not None and last < 1:
            return
        self.st.meta['breaking_checked_at'] = iso()
        from src.visual_memes import ranked_sources, similar
        signals = self.signals()
        covered = self.st.meta.setdefault('breaking_terms', [])[-50:]
        recent_topics = self.st.recent_context()['topics']
        for trend in signals.get('google_trends', []):
            term = trend['term']
            if trend['traffic'] < int(self.cfg['breaking_min_searches']) or term.lower() in covered or any(similar(term, t, 0.3) for t in recent_topics):
                continue
            sources = [s for s in ranked_sources(signals, allow_empty=True) if s.get('trend') == term][:4]
            if not sources:
                continue
            covered.append(term.lower())
            self.st.meta['breaking_terms'] = covered
            day['breaking'] += 1
            print('Breaking trend:', term, trend['traffic'])
            self.generate('viral_trend', 'image', sources=sources, urgent=True)
            return

    def queue_warning(self):
        day = self.st.day()
        if now_ist().hour >= 18 and len(self.st.queue()) < int(self.cfg['posts_per_day']) and 'queue_low' not in day['notices'] and day['batch_done']:
            day['notices'].append('queue_low')
            tg.notify('🪫 Only ' + str(len(self.st.queue())) + ' approved memes left for tomorrow. Approve pending ones or send /more.')

    def prune_media(self):
        for c in self.st.candidates:
            if c.get('status') in ('pending', 'approved') or not c.get('date'):
                continue
            if c['date'] < (now_ist() - timedelta(days=PRUNE_AFTER_DAYS)).strftime('%Y-%m-%d'):
                for rel in {c.get('media_path'), c.get('image_path'), 'generated/' + c['id'] + '.jpg', 'generated/' + c['id'] + '.mp4'}:
                    if rel and (ROOT / rel).exists():
                        (ROOT / rel).unlink()

    def duties(self, task='run'):
        self.expire()
        if self.st.meta.get('paused'):
            return
        day = self.st.day()
        if task == 'batch' or (not day['batch_done'] and now_ist().hour >= int(self.cfg['batch_hour_ist'])):
            day['batch_done'] = True
            self.st.save()
            self.batch()
        self.publish_due_slot()
        self.monthly_refresh()
        self.collect_insights()
        self.check_breaking()
        self.queue_warning()
        self.prune_media()
        self.st.save()

    def write_monthly_angles(self, now, trend_terms):
        """About 15 fresh joke angles for the coming month from the Indian calendar and current trends."""
        target = (now.replace(day=1) + timedelta(days=32)).replace(day=1) if now.day > 20 else now
        month = target.strftime('%Y-%m')
        hooks = topics.CALENDAR.get(target.month, [])
        try:
            payload = generator.ask_json(topics.monthly_prompt(target.strftime('%B %Y'), hooks, trend_terms))
            angles = topics.clean_monthly(payload, month)
        except Exception as error:
            print('Monthly angles from Gemini failed:', type(error).__name__, str(error)[:200])
            angles = []
        return angles or topics.calendar_fallback(target.month, month)

    def change_topic_pref(self, command, name):
        prefs, key = self.topic_prefs(), name.strip().lower().replace(' ', '_').replace('&', '').replace('/', '_')
        pillar = next((p for p in PILLARS if p == key or p.startswith(key)), None)
        known_angles = {a.lower(): a for p in PILLARS for a, _ in topics.angles_for(p, library.load().get('angles', []))}
        angle = known_angles.get(name.strip().lower())
        if not pillar and not angle:
            return 'Unknown topic. Topics: ' + ', '.join(PILLARS) + '. You can also /ban an exact angle shown in /topics.'
        label = pillar or angle
        if command == '/unban':
            for field in ('banned', 'boosted', 'banned_angles'):
                if label in prefs[field]:
                    prefs[field].remove(label)
            return '↩️ ' + label + ' is back to normal.'
        if command == '/ban':
            field = 'banned' if pillar else 'banned_angles'
            if label not in prefs[field]:
                prefs[field].append(label)
            if pillar and pillar in prefs['boosted']:
                prefs['boosted'].remove(pillar)
            return '🚫 No more memes on ' + label + ' until you send /unban ' + label + '.'
        if not pillar:
            return 'Only whole topics can be boosted: ' + ', '.join(PILLARS)
        if pillar not in prefs['boosted']:
            prefs['boosted'].append(pillar)
        if pillar in prefs['banned']:
            prefs['banned'].remove(pillar)
        return '🚀 ' + pillar + ' will come up more often (/unban ' + pillar + ' to reset).'

    def topics_report(self):
        week = (now_ist() - timedelta(days=7)).strftime('%Y-%m-%d')
        posted = [c for c in self.st.candidates if c.get('status') == 'posted' and (c.get('posted_at') or '') >= week]
        made = [c for c in self.st.candidates if c.get('date', '') >= week]
        count = lambda items: ', '.join(p + ' ' + str(n) for p, n in sorted(((p, sum(1 for c in items if c.get('pillar') == p)) for p in PILLARS), key=lambda x: -x[1]) if n) or 'none'
        recent = self.st.recent_context()
        monthly = library.load().get('angles', [])
        prefs = self.topic_prefs()
        lines = ['🗂 Topics, last 7 days', 'Posted: ' + count(posted), 'Made: ' + count(made),
                 'Angles on cooldown (' + str(topics.ANGLE_COOLDOWN_DAYS) + ' days): ' + str(len(recent['angles']))]
        if monthly:
            lines.append('This month\'s fresh angles: ' + '; '.join(m['angle'] + ' (' + m['pillar'] + ')' for m in monthly))
        if prefs['banned'] or prefs['banned_angles']:
            lines.append('Banned: ' + ', '.join(prefs['banned'] + prefs['banned_angles']))
        if prefs['boosted']:
            lines.append('Boosted: ' + ', '.join(prefs['boosted']))
        lines.append('Change with /ban <topic or angle>, /boost <topic>, /unban <topic>.')
        return '\n'.join(lines)

    def monthly_refresh(self, force=False):
        """Last day of the month: swap in this month's trending templates and GIFs."""
        if not force and not library.due(now_ist(), library.load(), gifs.enabled()):
            return None
        terms = [t['term'] for t in self.signals().get('google_trends', [])[:6]]
        result = library.refresh(now_ist(), terms, angle_writer=self.write_monthly_angles)
        tg.notify(library.summary(result))
        return result

    def wants_listener(self):
        if self.st.meta.get('paused') or now_ist().hour >= 23 and now_ist().minute >= 45:
            return bool(self.st.by_status('pending'))
        day, now = self.st.day(), now_ist()
        slots_left = [s for s in self.cfg['post_slots_ist'] if s not in day['slots_done'] and now.strftime('%H:%M') <= s]
        return bool(self.st.by_status('pending') or (self.st.queue() and slots_left and publishing_enabled())
                    or (not day['batch_done'] and now.hour >= int(self.cfg['batch_hour_ist']) - 1))

    def status(self):
        day = self.st.day()
        learned = self.st.meta.get('learned_pillars', {})
        best = sorted(learned.items(), key=lambda kv: kv[1], reverse=True)[:3]
        posted = [c for c in self.st.candidates if c.get('status') == 'posted']
        return '\n'.join([
            '📊 Today: ' + str(day['generated']) + ' made, ' + str(len(day['slots_done'])) + ' slots done, ' + str(day['errors']) + ' errors',
            '📥 Pending your decision: ' + str(len(self.st.by_status('pending'))),
            '📤 Approved queue: ' + str(len(self.st.queue())),
            '📸 Posted all-time: ' + str(len(posted)),
            '⏰ Slots (IST): ' + ', '.join(self.cfg['post_slots_ist']) + ('' if publishing_enabled() else '  (publishing OFF)'),
            '🔥 Best pillars: ' + (', '.join(p + ' ×' + str(w) for p, w in best) if best else 'learning after a few posts'),
            '⏸ Paused' if self.st.meta.get('paused') else '▶️ Running',
        ])


def status_label(c):
    return {'approved': '✅ Approved · queued', 'rejected': '❌ Rejected', 'posted': '📸 Posted', 'expired': '⌛ Expired',
            'superseded': '✍️ Rewritten', 'publish_failed': '⚠️ Publish failed'}.get(c.get('status'), c.get('status', ''))


# ---------------------------------------------------------------- transport

def fetch_inbox(url):
    try:
        response = requests.get(url + '/inbox', headers={'Authorization': 'Bearer ' + derived_secret('inbox')}, timeout=20)
        response.raise_for_status()
        payload = response.json()
        return payload.get('updates', []), payload.get('keys', [])
    except (requests.RequestException, ValueError) as error:
        print('Worker inbox unavailable:', type(error).__name__)
        return [], []


def ack_inbox(url, keys):
    if keys:
        try:
            requests.post(url + '/ack', headers={'Authorization': 'Bearer ' + derived_secret('inbox')}, json={'keys': keys}, timeout=20)
        except requests.RequestException as error:
            print('Worker ack failed:', type(error).__name__)


def poll(offset, timeout):
    data = {'timeout': timeout, 'allowed_updates': ['callback_query', 'message', 'channel_post']}
    if offset is not None:
        data['offset'] = offset
    updates = tg.call('getUpdates', data, timeout=timeout + 15)
    for update in updates:
        offset = update['update_id'] + 1
    return updates, offset


def run(task='run', update_json='', listen=0):
    if task == 'audit':
        from src import audit
        audit.run()
        return
    if not moderator_id().isdigit():
        raise RuntimeError('Add TELEGRAM_MODERATOR_USER_ID (your numeric personal Telegram user ID) to the repository secrets.')
    engine = Engine()
    base = worker_url()
    mode = 'worker' if base else 'polling'
    print('Mode:', mode, '| task:', task, '| state:', len(engine.st.candidates), 'candidates')
    updates, keys = [], []
    if update_json.strip():
        try:
            updates.append(json.loads(update_json))
        except ValueError:
            print('Ignoring malformed update input')
    if mode == 'worker':
        inbox, keys = fetch_inbox(base)
        updates += inbox
    engine.handle_updates(updates, answer=(mode == 'polling'))
    ack_inbox(base, keys)
    engine.duties(task)
    if mode == 'polling' and listen > 0:
        deadline, offset, last_duties = time.monotonic() + listen, None, time.monotonic()
        try:
            while time.monotonic() < deadline and engine.wants_listener():
                updates, offset = poll(offset, int(min(50, max(1, deadline - time.monotonic()))))
                engine.handle_updates(updates, answer=True)
                if time.monotonic() - last_duties > 240:
                    engine.duties('run')
                    last_duties = time.monotonic()
        finally:
            if offset is not None:
                tg.ui('getUpdates', {'offset': offset, 'timeout': 0, 'limit': 1})
    engine.st.save()
    return engine


def should_continue():
    """Polling mode only: keep a listener alive while there is something to react to today."""
    if worker_url():
        return False
    return Engine(cfg=settings()).wants_listener()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', nargs='?', default='run', choices=['run', 'should-continue'])
    parser.add_argument('--task', default=os.getenv('TASK', 'run') or 'run')
    parser.add_argument('--listen', type=int, default=int(os.getenv('LISTEN_SECONDS', '0') or 0))
    args = parser.parse_args(argv)
    if args.mode == 'should-continue':
        return 0 if should_continue() else 1
    run(args.task, os.getenv('UPDATE_JSON', ''), args.listen)
    return 0


if __name__ == '__main__':
    sys.exit(main())
