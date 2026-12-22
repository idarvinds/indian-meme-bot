"""Monthly refresh of meme templates and GIFs to what is trending now.

On the last day of each month (after the evening post) the bot rebuilds state/library.json from
Imgflip's popularity feed, the Indian template site's newest posts and GIPHY's trending + Indian
searches, marks what is new since last month, and reports the numbers on Telegram. Live feeds
are still read on every run; the library supplies GIFs without spending API calls, boosts
the newest templates, and stands in when a live feed is down.
"""
import calendar
from datetime import datetime

from src.config import STATE_DIR, load_json, save_json

LIBRARY_FILE = STATE_DIR / 'library.json'
REFRESH_HOUR_IST = 22


def load():
    return load_json(LIBRARY_FILE, {})


def due(now, library, gifs_enabled=False):
    """Last day of the month from REFRESH_HOUR_IST onwards, once per month. Also right away if the
    library was never built, or (once a day) if a GIPHY key was added but there are no GIFs yet."""
    month = now.strftime('%Y-%m')
    if not library.get('refreshed'):
        return True
    if gifs_enabled and not library.get('gifs') and (not library.get('gif_key') or library.get('refreshed_at', '')[:10] != now.date().isoformat()):
        return True
    last_day = calendar.monthrange(now.year, now.month)[1]
    return library.get('refreshed') != month and now.day == last_day and now.hour >= REFRESH_HOUR_IST


def build(templates, gifs, previous, now):
    old_templates = {t['id'] for t in previous.get('templates', [])}
    old_gifs = {g['id'] for g in previous.get('gifs', [])}
    first = not previous.get('refreshed')
    month = now.strftime('%Y-%m')
    for t in templates:
        t['new'] = not first and t['id'] not in old_templates
    for g in gifs:
        g['new'] = not first and g['id'] not in old_gifs
    # Keep last month's GIFs only if this month's fetch failed.
    if not gifs:
        gifs = [dict(g, new=False) for g in previous.get('gifs', [])]
    return {'refreshed': month, 'refreshed_at': now.isoformat(timespec='minutes'), 'templates': templates, 'gifs': gifs}


def refresh(now, trend_terms=(), angle_writer=None):
    from src import gifs as gif_source
    from src import visual_memes
    previous = load()
    templates = visual_memes.live_catalog()
    if not templates:
        templates = [dict(t) for t in previous.get('templates', [])]
    library = build([dict(t) for t in templates], gif_source.collect_trending(trend_terms), previous, now)
    library['gif_key'] = gif_source.enabled()
    library['angles'] = (angle_writer(now, trend_terms) if angle_writer else []) or previous.get('angles', [])
    save_json(LIBRARY_FILE, library)
    visual_memes.reset_cache()
    return library


def summary(library):
    templates, gifs = library.get('templates', []), library.get('gifs', [])
    new_t = [t for t in templates if t.get('new')]
    new_g = [g for g in gifs if g.get('new')]
    lines = ['🗓 Monthly refresh done: ' + str(len(templates)) + ' meme templates (' + str(len(new_t)) + ' new) and '
             + str(len(gifs)) + ' GIFs (' + str(len(new_g)) + ' new, ' + str(sum(1 for g in gifs if g.get('trending'))) + ' trending).']
    if new_t:
        lines.append('New templates: ' + ', '.join(t['name'] for t in new_t[:8]))
    if not gifs:
        lines.append('No GIFs yet: add a free GIPHY_API_KEY secret to get GIF memes.')
    angles = library.get('angles', [])
    if angles:
        lines.append('Fresh topic angles for ' + angles[0].get('month', 'this month') + ': ' + '; '.join(a['angle'] for a in angles)
                     + '\nDon\'t want one? Send /ban followed by the angle.')
    return '\n'.join(lines)
