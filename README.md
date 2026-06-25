# ComicStoreGuy Social Video Maker

A Render-ready Flask web app that turns a ZIP file of comic book images into a vertical social media MP4.

## Features

- ZIP upload with up to 30 images
- 1080x1920 vertical video optimized for TikTok, Reels, Shorts, and Facebook
- Maximum 20-second output
- Automatic per-image timing based on the number of uploaded images
- ComicStoreGuy logo in the top-right corner
- Optional bottom caption text
- Built-in royalty-free placeholder music categories
- Optional uploaded MP3 music override
- Animated Ken Burns style motion
- Final call-to-action screen for ComicStoreGuy.com
- Progress bar while rendering
- FFmpeg encoding through `imageio-ffmpeg`, so no manual FFmpeg install is required
- Render-ready files: `runtime.txt`, `render.yaml`, `Procfile`, `requirements.txt`

## GitHub setup

Upload the contents of this folder to a new GitHub repository. Do not upload the ZIP file itself.

Your repository root should contain:

```text
app.py
requirements.txt
runtime.txt
render.yaml
Procfile
generate_sample_music.py
templates/
static/
music/
uploads/
outputs/
work/
```

## Render setup

Create a new Render Web Service connected to the repository.

Use these settings:

```bash
Build Command: pip install -r requirements.txt && python generate_sample_music.py
Start Command: gunicorn app:app --timeout 300
Root Directory: leave blank
```

You do not need to manually add a Python environment variable. `runtime.txt` requests Python 3.11.9.

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python generate_sample_music.py
python app.py
```

Open `http://localhost:5000`.

## Notes

The built-in music tracks are simple generated placeholder loops. They are created by code in `generate_sample_music.py` and are intended to be royalty-free placeholders. For brand-quality production videos, replace the files in `music/` with licensed MP3/WAV tracks you own or have permission to use.

Render free or starter instances can be slower. Video generation may take 1-3 minutes depending on image count and file sizes.
