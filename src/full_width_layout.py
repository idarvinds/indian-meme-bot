"""Full-width layouts without cropping, stretching, or side gutters."""
from PIL import Image, ImageDraw

TALL_ERROR = 'Template is too tall for full-width rendering without cropping; choose a wider template or add in-image caption boxes'

MIN_IMAGE_WIDTH = 540


def layout_plan(size, panel_count, has_boxes=False):
    """Return (image_width, image_height, canvas_height, band). Never crops or stretches.

    Wide/square images fill the full 1080 width. Portrait images that would exceed the
    1080x1350 (4:5) Instagram frame are scaled down to fit, centred with white margins.
    """
    width, height = size
    if width <= 0 or height <= 0 or panel_count not in (1, 2):
        raise RuntimeError('Invalid template dimensions or panel count')
    image_height = max(1, round(height * 1080 / width))
    if has_boxes:
        if image_height <= 1350:
            return 1080, image_height, max(566, image_height), 0
        image_width = round(width * 1350 / height)
        if image_width < MIN_IMAGE_WIDTH:
            raise RuntimeError(TALL_ERROR)
        return image_width, 1350, 1350, 0
    band = max(100, min(160, (1350 - image_height) // panel_count))
    canvas_height = max(566, image_height + panel_count * band)
    if canvas_height <= 1350:
        return 1080, image_height, canvas_height, band
    band = 130 if panel_count == 1 else 120
    image_height = 1350 - panel_count * band
    image_width = round(width * image_height / height)
    if image_width < MIN_IMAGE_WIDTH:
        raise RuntimeError(TALL_ERROR)
    return image_width, image_height, 1350, band


def render(idea, output_path, watermark_text=''):
    from src.visual_memes import picture, text_box, watermark
    template = idea.get('template')
    if not template:
        raise RuntimeError('Picture template metadata is required')
    photo = picture(template)
    panels = idea['panel_text']
    boxes = template.get('boxes')
    image_width, image_height, canvas_height, band = layout_plan(photo.size, len(panels), bool(boxes))
    photo = photo.resize((image_width, image_height), Image.Resampling.LANCZOS)
    left = (1080 - image_width) // 2
    canvas = Image.new('RGB', (1080, canvas_height), 'white')
    if boxes:
        if len(boxes) != len(panels):
            raise RuntimeError('Template boxes must match panel captions')
        top = (canvas_height - image_height) // 2
        canvas.paste(photo, (left, top))
        draw = ImageDraw.Draw(canvas)
        for text, box in zip(panels, boxes):
            x, y, w, h = box
            if min(box) < 0 or x + w > 1 or y + h > 1 or w <= 0 or h <= 0:
                raise RuntimeError('Invalid normalized caption coordinates')
            text_box(draw, text, (left + int(x * image_width), top + int(y * image_height), max(1, int(w * image_width)), max(1, int(h * image_height))))
    else:
        top = band + (canvas_height - image_height - len(panels) * band) // 2
        canvas.paste(photo, (left, top))
        draw = ImageDraw.Draw(canvas)
        text_box(draw, panels[0], (0, top - band, 1080, band))
        if len(panels) == 2:
            text_box(draw, panels[1], (0, top + image_height, 1080, band))
    watermark(ImageDraw.Draw(canvas), watermark_text, canvas.width, canvas.height)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, 'JPEG', quality=92)
