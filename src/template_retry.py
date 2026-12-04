"""Bounded retries for templates that cannot fit a full-width layout."""
from src.full_width_layout import layout_plan

MAX_TEMPLATE_ATTEMPTS = 3
TALL_LAYOUT_ERROR = 'Template is too tall for full-width rendering without cropping; choose a wider template or add in-image caption boxes'

def select_fitting_concept(build, load_picture, rejected):
    history = list(rejected)
    excluded = set()
    for attempt in range(1, MAX_TEMPLATE_ATTEMPTS + 1):
        idea = build(history, sorted(excluded))
        template_id = str(idea['template']['id'])
        if template_id in excluded:
            print('Template selection repeated an excluded ID; attempt', attempt)
            continue
        with load_picture(idea['template']) as photo:
            try:
                layout_plan(photo.size, len(idea['panel_text']), bool(idea['template'].get('boxes')))
            except RuntimeError as error:
                if str(error) != TALL_LAYOUT_ERROR:
                    raise
                excluded.add(template_id)
                history.append({'template_id': template_id, 'topic': idea.get('topic', ''), 'reason': 'Too tall for uncropped full-width layout'})
                print('Skipping tall template', template_id, '; selection attempt', attempt, 'of', MAX_TEMPLATE_ATTEMPTS)
                continue
        return idea
    raise RuntimeError('No fitting template after three selections; no candidate was delivered or published. Retry generation later.')

def concept(signals, rejected, request, recent=None, kind='image', **options):
    from src.visual_memes import concept as original_concept, picture
    if kind == 'reel':  # reels are always laid out on a 9:16 canvas; no tall-template check needed
        return original_concept(signals, rejected, request, recent=recent, kind=kind, **options)
    pinned_exclude = set(options.pop('exclude', ()))

    def build(history, excluded):
        return original_concept(signals, history, request, recent=recent, exclude=pinned_exclude | set(excluded), kind=kind, **options)
    return select_fitting_concept(build, picture, rejected)
