# libras-data-sources

Tools for finding **video sources of Libras** (Brazilian Sign Language) and tracking permission to use them, for
the sentence-level experiments in [libras-action-recognition](https://github.com/ruthkb/libras-action-recognition).
This repository only deals with *getting* data; nothing here trains or evaluates a model.

## What is here

| File | What it does |
|---|---|
| `scripts/find_libras_videos.py` | Lists candidate YouTube videos signed in Libras through the YouTube Data API v3. **Metadata only:** title, channel, licence, captions yes/no, duration, made-for-kids. It never downloads videos, audio or captions. |
| `templates/autorizacoes-modelo.csv` | Template sheet (in Portuguese) to track who was asked, when, what they answered and what they allowed. |

## Why metadata only

YouTube's Terms of Service forbid downloading content without YouTube's written permission, even for videos marked
Creative Commons, and the API only lets a video's owner download its captions. Video of a person signing is also
personal data: face and hand landmarks count as biometric data under Brazil's LGPD. So the workflow is:

1. find candidate channels with this script;
2. ask each channel owner, and everyone who signs in the videos, for permission (explicit consent);
3. get the original files and captions **from the owner**, not from YouTube.

## Running it

You need a YouTube Data API v3 key (free, from a Google Cloud project) in the `YOUTUBE_API_KEY` environment
variable. Without it the script stops and explains how to get one.

```powershell
python -m venv .venv; .venv\Scripts\activate; pip install -r requirements.txt
$env:YOUTUBE_API_KEY = "<your key>"
python scripts/find_libras_videos.py                       # built-in Libras searches
python scripts/find_libras_videos.py --captions-only       # only videos with captions
python scripts/find_libras_videos.py --query "vlog em libras" --creative-commons-only
python scripts/find_libras_videos.py --ids-file ids.txt --no-search   # a known list of video IDs
```

It writes `output/candidates.csv` (git-ignored) and prints a summary per channel. The free quota allows about 100
searches a day; the default run uses 7 and costs nothing.

The YouTube API policies limit how long API data may be kept (refresh or delete within 30 days): treat the CSV as a
working list, and keep your own decisions in the authorisation sheet.

## Status

Tested without a key and against fake API responses (quota and network errors included). Not yet run against the
real API.
