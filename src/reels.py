"""Render a GIF-style meme Reel: caption on top, looping clip below, 1080x1920 H.264.

Clip sources: an animated GIF/MP4 (GIPHY) or a still template animated with a slow
push-in zoom. Instagram's API doesn't animate GIF files, so everything ships as an MP4 Reel.
"""
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, ImageDraw

W, H = 1080, 1920
CAPTION_BOX = (40, 150, 1000, 520)       # x, y, w, h
CLIP_TOP, CLIP_BOTTOM = 700, 1780          # clip is centred in this band
MIN_SECONDS, MAX_SECONDS = 5, 15


def ffmpeg_bin():
    path = shutil.which('ffmpeg')
    if path:
        return path
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise RuntimeError('ffmpeg is not installed') from None


def probe(path):
    """(width, height, seconds, has_audio) via ffprobe, falling back to ffmpeg's banner."""
    ffprobe = shutil.which('ffprobe')
    if ffprobe:
        out = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'stream=codec_type,width,height:format=duration', '-of', 'json', str(path)], capture_output=True, text=True, timeout=60)
        info = json.loads(out.stdout or '{}')
        video = next((s for s in info.get('streams', []) if s.get('codec_type') == 'video'), {})
        audio = any(s.get('codec_type') == 'audio' for s in info.get('streams', []))
        return int(video.get('width', 0)), int(video.get('height', 0)), float(info.get('format', {}).get('duration') or 0), audio
    import re
    err = subprocess.run([ffmpeg_bin(), '-i', str(path)], capture_output=True, text=True).stderr
    size = re.search(r'Video:.*?(\d{2,5})x(\d{2,5})', err)
    dur = re.search(r'Duration: (\d+):(\d+):([\d.]+)', err)
    seconds = int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3)) if dur else 0
    width, height = (int(size.group(1)), int(size.group(2))) if size else (0, 0)
    return width, height, seconds, 'Audio:' in err


def clip_box(src_w, src_h):
    """Largest even-sized box that fits the clip band without cropping."""
    max_h = CLIP_BOTTOM - CLIP_TOP
    scale = min(W / src_w, max_h / src_h)
    w, h = int(src_w * scale) // 2 * 2, int(src_h * scale) // 2 * 2
    return w, h, (W - w) // 2, CLIP_TOP + (max_h - h) // 3


def loop_seconds(source_seconds, target):
    target = max(MIN_SECONDS, min(MAX_SECONDS, target))
    if source_seconds <= 0:
        return target
    if source_seconds >= target:
        return min(source_seconds, MAX_SECONDS)
    return min(MAX_SECONDS, math.ceil(target / source_seconds) * source_seconds)


def background(caption, watermark_text, path):
    from src.visual_memes import text_box, watermark
    canvas = Image.new('RGB', (W, H), 'white')
    draw = ImageDraw.Draw(canvas)
    text_box(draw, caption, CAPTION_BOX, max_size=76)
    watermark(draw, watermark_text, W, H)
    canvas.save(path, 'PNG')


def download_clip(url, dest):
    from src.gifs import VIDEO_HOSTS
    from src.visual_memes import _download
    host = urlparse(url)
    if host.scheme != 'https' or host.hostname not in VIDEO_HOSTS:
        raise RuntimeError('Clip URL host not allowed: ' + str(host.hostname))
    Path(dest).write_bytes(_download(url))


def render_reel(idea, output_path, watermark_text='', seconds=7, keep_audio=True):
    from src.visual_memes import picture
    template = idea['template']
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bg = tmp / 'bg.png'
        background(idea['panel_text'][0], watermark_text, bg)
        common = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '26', '-pix_fmt', 'yuv420p', '-r', '30',
                  '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', '-movflags', '+faststart']
        if template.get('video_url'):
            src = tmp / 'clip.mp4'
            download_clip(template['video_url'], src)
            sw, sh, dur, audio = probe(src)
            if not sw or not sh:
                raise RuntimeError('Could not read clip dimensions')
            w, h, x, y = clip_box(sw, sh)
            total = loop_seconds(dur, seconds)
            audio_map = ['-map', '0:a:0'] if (audio and keep_audio) else ['-map', '2:a:0']
            cmd = [ffmpeg_bin(), '-y', '-stream_loop', '-1', '-i', str(src), '-loop', '1', '-i', str(bg),
                   '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
                   '-filter_complex', f'[0:v]scale={w}:{h}:flags=lanczos,setsar=1,fps=30[c];[1:v][c]overlay={x}:{y}:shortest=0,format=yuv420p[v]',
                   '-map', '[v]', *audio_map, '-t', f'{total:.2f}', *common, str(output_path)]
        else:
            still = tmp / 'still.png'
            picture(template).save(still)
            with Image.open(still) as im:
                sw, sh = im.size
            w, h, x, y = clip_box(sw, sh)
            total = loop_seconds(0, seconds)
            frames = int(total * 30)
            # slow push-in (classic meme zoom), sampled from a 2x image for smooth motion
            zoom = f"zoompan=z='min(1+0.10*on/{frames},1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30"
            cmd = [ffmpeg_bin(), '-y', '-i', str(still), '-loop', '1', '-i', str(bg), '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
                   '-filter_complex', f'[0:v]scale={w * 2}:{h * 2}:flags=lanczos,{zoom},setsar=1[c];[1:v][c]overlay={x}:{y},format=yuv420p[v]',
                   '-map', '[v]', '-map', '2:a:0', '-t', f'{total:.2f}', *common, str(output_path)]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if result.returncode != 0 or not output_path.exists():
            raise RuntimeError('ffmpeg failed: ' + result.stderr[-400:])
    return W, H, total
