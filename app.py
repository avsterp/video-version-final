import io
import os
import re
import uuid
import time
import json
import shutil
import zipfile
import logging
import threading
import subprocess
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import List, Optional, Dict, Tuple

from flask import Flask, render_template, request, jsonify, send_file, abort
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps, ImageDraw, ImageFont, ImageFilter, UnidentifiedImageError
import imageio_ffmpeg

APP_ROOT = Path(__file__).resolve().parent
UPLOAD_DIR = APP_ROOT / 'uploads'
OUTPUT_DIR = APP_ROOT / 'outputs'
WORK_DIR = APP_ROOT / 'work'
STATIC_DIR = APP_ROOT / 'static'
MUSIC_DIR = APP_ROOT / 'music'
LOGO_PATH = STATIC_DIR / 'logo.png'

for directory in [UPLOAD_DIR, OUTPUT_DIR, WORK_DIR, MUSIC_DIR]:
    directory.mkdir(exist_ok=True)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 140 * 1024 * 1024
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('comicstoreguy')

VIDEO_W = 1080
VIDEO_H = 1920
FPS = 12
MAX_IMAGES = 30
MAX_ZIP_MB = 100
MAX_SECONDS = 20.0
CTA_SECONDS = 3.0
ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}
MUSIC_PRESETS = {
    'upbeat': 'Upbeat - bright, energetic promo beat',
    'heroic': 'Heroic - bold comic trailer feel',
    'dramatic': 'Dramatic - suspenseful showcase bed',
    'retro': 'Retro - arcade-inspired synth rhythm',
    'chill': 'Chill - relaxed browsing vibe',
    'none': 'No music',
}

jobs: Dict[str, dict] = {}
jobs_lock = threading.Lock()

@dataclass
class RenderSettings:
    caption: str
    music_choice: str
    zip_path: Path
    upload_music_path: Optional[Path]
    job_id: str


def update_job(job_id: str, percent: int, message: str, status: str = 'working', output: Optional[str] = None, error: Optional[str] = None):
    with jobs_lock:
        existing = jobs.setdefault(job_id, {})
        existing.update({
            'id': job_id,
            'status': status,
            'percent': max(0, min(100, int(percent))),
            'message': message,
            'output': output,
            'error': error,
            'updated_at': time.time(),
        })


def get_ffmpeg() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def ffmpeg_run(args: List[str], step: str):
    cmd = [get_ffmpeg(), '-hide_banner', '-y'] + args
    logger.info('Running ffmpeg step=%s cmd=%s', step, ' '.join(cmd))
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        logger.error('FFmpeg failed step=%s stderr=%s', step, proc.stderr[-4000:])
        raise RuntimeError(f'FFmpeg failed during {step}. {proc.stderr[-1000:]}')
    return proc


def clean_text(value: str, max_len: int = 140) -> str:
    value = (value or '').strip()
    value = re.sub(r'\s+', ' ', value)
    return value[:max_len]


def safe_extract_zip(zip_path: Path, target: Path) -> List[Path]:
    images: List[Path] = []
    total_size = zip_path.stat().st_size
    if total_size > MAX_ZIP_MB * 1024 * 1024:
        raise ValueError(f'ZIP file is too large. Maximum is {MAX_ZIP_MB} MB.')
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            image_infos = [i for i in infos if Path(i.filename).suffix.lower() in ALLOWED_IMAGE_EXTS]
            if not image_infos:
                raise ValueError('The ZIP did not contain supported image files.')
            if len(image_infos) > MAX_IMAGES:
                raise ValueError(f'The ZIP contains {len(image_infos)} images. Maximum is {MAX_IMAGES}.')
            for index, info in enumerate(image_infos):
                name = secure_filename(Path(info.filename).name) or f'image_{index}.jpg'
                out = target / f'{index:03d}_{name}'
                with zf.open(info) as src, open(out, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                if not out.resolve().is_relative_to(target.resolve()):
                    raise ValueError('Unsafe ZIP path detected.')
                images.append(out)
    except zipfile.BadZipFile:
        raise ValueError('The uploaded file is not a valid ZIP archive.')
    return images


def validate_images(paths: List[Path]) -> List[Path]:
    good: List[Path] = []
    for path in paths:
        try:
            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                if im.width < 100 or im.height < 100:
                    continue
            good.append(path)
        except (UnidentifiedImageError, OSError):
            logger.warning('Skipping unreadable image: %s', path)
    if not good:
        raise ValueError('None of the images could be read. Try JPG or PNG files.')
    return good


def load_font(size: int, bold: bool = True):
    candidates = [
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
        '/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf',
    ]
    for candidate in candidates:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def fit_cover(image: Image.Image, width: int, height: int, scale: float = 1.0, x_bias: float = 0.5, y_bias: float = 0.5) -> Image.Image:
    image = ImageOps.exif_transpose(image).convert('RGB')
    ratio = max(width / image.width, height / image.height) * scale
    new_size = (max(width, int(image.width * ratio)), max(height, int(image.height * ratio)))
    resized = image.resize(new_size, Image.Resampling.LANCZOS)
    max_x = max(0, resized.width - width)
    max_y = max(0, resized.height - height)
    left = int(max_x * min(1, max(0, x_bias)))
    top = int(max_y * min(1, max(0, y_bias)))
    return resized.crop((left, top, left + width, top + height))


def make_blurred_background(image: Image.Image) -> Image.Image:
    bg = fit_cover(image, VIDEO_W, VIDEO_H, 1.03)
    return ImageOps.autocontrast(bg).filter(ImageFilter.GaussianBlur(12)) if hasattr(Image, 'Filter') else bg


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> List[str]:
    words = text.split()
    lines: List[str] = []
    current = ''
    for word in words:
        trial = f'{current} {word}'.strip()
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:3]


def overlay_logo(frame: Image.Image, logo: Image.Image) -> None:
    max_w = 230
    ratio = max_w / logo.width
    logo_resized = logo.resize((max_w, int(logo.height * ratio)), Image.Resampling.LANCZOS)
    margin = 42
    x = VIDEO_W - logo_resized.width - margin
    y = margin
    shadow = Image.new('RGBA', logo_resized.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle((0, 0, logo_resized.width, logo_resized.height), radius=20, fill=(0, 0, 0, 80))
    frame.paste(shadow, (x + 5, y + 5), shadow)
    frame.paste(logo_resized, (x, y), logo_resized if logo_resized.mode == 'RGBA' else None)


def overlay_caption(frame: Image.Image, caption: str) -> None:
    if not caption:
        return
    draw = ImageDraw.Draw(frame, 'RGBA')
    font = load_font(58, True)
    lines = wrap_text(draw, caption, font, VIDEO_W - 140)
    if not lines:
        return
    line_h = 72
    box_h = line_h * len(lines) + 44
    y0 = VIDEO_H - box_h - 115
    draw.rounded_rectangle((52, y0, VIDEO_W - 52, y0 + box_h), radius=28, fill=(0, 0, 0, 150))
    y = y0 + 22
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        x = (VIDEO_W - (bbox[2] - bbox[0])) // 2
        draw.text((x + 3, y + 3), line, font=font, fill=(0, 0, 0, 210))
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255))
        y += line_h


def create_cta_frame(logo: Image.Image, caption: str) -> Image.Image:
    frame = Image.new('RGB', (VIDEO_W, VIDEO_H), (18, 20, 28))
    draw = ImageDraw.Draw(frame, 'RGBA')
    for i in range(0, VIDEO_H, 24):
        alpha = int(18 + 20 * (i / VIDEO_H))
        draw.rectangle((0, i, VIDEO_W, i + 24), fill=(45, 48, 68, alpha))
    logo_w = 620
    ratio = logo_w / logo.width
    mark = logo.resize((logo_w, int(logo.height * ratio)), Image.Resampling.LANCZOS)
    frame.paste(mark, ((VIDEO_W - mark.width) // 2, 440), mark if mark.mode == 'RGBA' else None)
    title_font = load_font(72, True)
    body_font = load_font(50, True)
    lines = ['Shop new arrivals', 'at ComicStoreGuy.com']
    y = 980
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=title_font)
        draw.text(((VIDEO_W - (bbox[2]-bbox[0]))//2 + 4, y + 4), line, font=title_font, fill=(0,0,0,210))
        draw.text(((VIDEO_W - (bbox[2]-bbox[0]))//2, y), line, font=title_font, fill=(255,255,255,255))
        y += 96
    sub = caption or 'Fresh comics, collectibles, and more.'
    sub = sub[:90]
    wrapped = wrap_text(draw, sub, body_font, VIDEO_W - 160)
    y = 1230
    for line in wrapped[:2]:
        bbox = draw.textbbox((0, 0), line, font=body_font)
        draw.text(((VIDEO_W - (bbox[2]-bbox[0]))//2, y), line, font=body_font, fill=(240,240,245,230))
        y += 64
    return frame


def write_video_frames(frames, out_path: Path):
    cmd = [
        get_ffmpeg(), '-hide_banner', '-y',
        '-f', 'rawvideo', '-vcodec', 'rawvideo', '-pix_fmt', 'rgb24',
        '-s', f'{VIDEO_W}x{VIDEO_H}', '-r', str(FPS), '-i', '-',
        '-an', '-vcodec', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'veryfast',
        '-crf', '23', '-movflags', '+faststart', str(out_path)
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for frame in frames:
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read().decode('utf-8', errors='ignore')
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f'FFmpeg video encode failed. {stderr[-1000:]}')
    finally:
        try:
            proc.kill()
        except Exception:
            pass


def build_frame_sequence(image_paths: List[Path], logo: Image.Image, caption: str, job_id: str):
    image_count = len(image_paths)
    still_seconds = max(0.7, (MAX_SECONDS - CTA_SECONDS) / max(1, image_count))
    frames_per_image = max(6, int(still_seconds * FPS))
    total_main_frames = frames_per_image * image_count
    total_cta_frames = int(CTA_SECONDS * FPS)
    total_frames = total_main_frames + total_cta_frames
    frame_index = 0

    for img_i, path in enumerate(image_paths):
        with Image.open(path) as im:
            original = ImageOps.exif_transpose(im).convert('RGB')
            for f in range(frames_per_image):
                t = f / max(1, frames_per_image - 1)
                direction = img_i % 4
                scale = 1.02 + 0.08 * t
                if direction == 0:
                    x_bias, y_bias = 0.35 + 0.30*t, 0.45
                elif direction == 1:
                    x_bias, y_bias = 0.65 - 0.30*t, 0.45 + 0.10*t
                elif direction == 2:
                    x_bias, y_bias = 0.50, 0.35 + 0.30*t
                else:
                    x_bias, y_bias = 0.35 + 0.30*t, 0.65 - 0.30*t
                frame = fit_cover(original, VIDEO_W, VIDEO_H, scale, x_bias, y_bias)
                overlay_logo(frame, logo)
                overlay_caption(frame, caption)
                frame_index += 1
                if frame_index % 10 == 0:
                    update_job(job_id, 30 + int(40 * frame_index / total_frames), f'Rendering frame {frame_index} of {total_frames}')
                yield frame

    cta = create_cta_frame(logo, caption)
    for _ in range(total_cta_frames):
        frame_index += 1
        yield cta.copy()


def prepare_audio(settings: RenderSettings, work: Path, duration: float) -> Optional[Path]:
    if settings.upload_music_path and settings.upload_music_path.exists():
        source = settings.upload_music_path
    elif settings.music_choice and settings.music_choice != 'none':
        source = MUSIC_DIR / f'{settings.music_choice}.wav'
    else:
        return None
    if not source.exists():
        return None
    out = work / 'audio.m4a'
    ffmpeg_run([
        '-stream_loop', '-1', '-i', str(source), '-t', f'{duration:.2f}',
        '-af', 'afade=t=in:st=0:d=0.5,afade=t=out:st=18:d=2,volume=0.85',
        '-c:a', 'aac', '-b:a', '160k', str(out)
    ], 'audio preparation')
    return out


def mux_video_audio(video: Path, audio: Optional[Path], out: Path):
    if audio:
        ffmpeg_run(['-i', str(video), '-i', str(audio), '-c:v', 'copy', '-c:a', 'aac', '-shortest', '-movflags', '+faststart', str(out)], 'audio mux')
    else:
        shutil.copyfile(video, out)


def render_job(settings: RenderSettings):
    job_id = settings.job_id
    work = WORK_DIR / job_id
    work.mkdir(exist_ok=True)
    try:
        update_job(job_id, 5, 'Extracting ZIP file')
        extracted = work / 'images'
        extracted.mkdir(exist_ok=True)
        paths = safe_extract_zip(settings.zip_path, extracted)
        update_job(job_id, 12, 'Validating images')
        image_paths = validate_images(paths)
        logo = Image.open(LOGO_PATH).convert('RGBA')
        update_job(job_id, 22, f'Preparing {len(image_paths)} images')
        video_silent = work / 'silent.mp4'
        frames = build_frame_sequence(image_paths, logo, settings.caption, job_id)
        write_video_frames(frames, video_silent)
        update_job(job_id, 76, 'Preparing music')
        audio = prepare_audio(settings, work, MAX_SECONDS)
        update_job(job_id, 88, 'Finalizing MP4')
        output = OUTPUT_DIR / f'comicstoreguy_{job_id}.mp4'
        mux_video_audio(video_silent, audio, output)
        update_job(job_id, 100, 'Video ready', status='done', output=output.name)
    except Exception as exc:
        logger.exception('Render job failed')
        update_job(job_id, 100, 'Video failed', status='error', error=str(exc))
    finally:
        try:
            if settings.zip_path.exists():
                settings.zip_path.unlink()
            if settings.upload_music_path and settings.upload_music_path.exists():
                settings.upload_music_path.unlink()
            shutil.rmtree(work, ignore_errors=True)
        except Exception:
            logger.warning('Cleanup failed for job %s', job_id)


@app.route('/')
def index():
    return render_template('index.html', music_presets=MUSIC_PRESETS, max_images=MAX_IMAGES, max_seconds=int(MAX_SECONDS))


@app.route('/health')
def health():
    return jsonify({'ok': True, 'ffmpeg': bool(get_ffmpeg())})


@app.route('/api/create', methods=['POST'])
def create_video():
    if 'comic_zip' not in request.files:
        return jsonify({'error': 'Please upload a ZIP file of comic images.'}), 400
    comic_zip = request.files['comic_zip']
    if not comic_zip.filename.lower().endswith('.zip'):
        return jsonify({'error': 'The comic image upload must be a .zip file.'}), 400
    music_choice = request.form.get('music_choice', 'upbeat')
    if music_choice not in MUSIC_PRESETS:
        return jsonify({'error': 'Invalid music selection.'}), 400
    caption = clean_text(request.form.get('caption', ''))
    job_id = uuid.uuid4().hex[:12]
    zip_path = UPLOAD_DIR / f'{job_id}_{secure_filename(comic_zip.filename)}'
    comic_zip.save(zip_path)
    uploaded_music_path = None
    music_file = request.files.get('music_file')
    if music_file and music_file.filename:
        if not music_file.filename.lower().endswith('.mp3'):
            return jsonify({'error': 'Uploaded music must be an MP3 file.'}), 400
        uploaded_music_path = UPLOAD_DIR / f'{job_id}_{secure_filename(music_file.filename)}'
        music_file.save(uploaded_music_path)
    settings = RenderSettings(caption=caption, music_choice=music_choice, zip_path=zip_path, upload_music_path=uploaded_music_path, job_id=job_id)
    update_job(job_id, 1, 'Queued')
    thread = threading.Thread(target=render_job, args=(settings,), daemon=True)
    thread.start()
    return jsonify({'job_id': job_id})


@app.route('/api/status/<job_id>')
def job_status(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404
    return jsonify(job)


@app.route('/download/<job_id>')
def download(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
    if not job or job.get('status') != 'done':
        abort(404)
    output = OUTPUT_DIR / job['output']
    if not output.exists():
        abort(404)
    return send_file(output, as_attachment=True, download_name='comicstoreguy-social-video.mp4', mimetype='video/mp4')


@app.errorhandler(413)
def too_large(_):
    return jsonify({'error': 'Upload too large. Use a ZIP under 100 MB and no more than 30 images.'}), 413


@app.errorhandler(Exception)
def handle_error(exc):
    logger.exception('Unhandled error')
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Unexpected server error. Check Render logs for details.'}), 500
    return 'Unexpected server error', 500


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', '5000')), debug=True)
