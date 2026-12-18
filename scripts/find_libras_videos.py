"""List candidate YouTube videos signed in Libras, using the YouTube Data API v3 for METADATA ONLY.

This script never downloads a video, an audio track or a caption file. YouTube's Terms of Service forbid downloading
content without YouTube's written permission, even for videos marked Creative Commons, and the API only lets a
video's owner download its captions. The intended workflow is: find candidates here, ask the channel owner (and every
person who signs in the videos) for permission, and get the original files and captions from the owner directly.

What it writes: one CSV row per video with title, channel, licence (``youtube`` or ``creativeCommon``), whether
captions exist, duration, language fields and ``made_for_kids``, sorted by channel, plus a per-channel summary on
stderr. Permission is asked per channel, so the summary is what you act on.

Two ways to get candidates (they can be combined):

* ``--query``: YouTube search (``search.list``, type=video, Portuguese, Brazil). Default queries are listed below.
* ``--ids-file``: a file of video IDs, e.g. the Brazilian Sign Language (bzs) IDs of YouTube-SL-25. One ID per line
  (``#`` starts a comment), or a CSV with a ``video_id`` or ``id`` column.

The API key comes from the ``YOUTUBE_API_KEY`` environment variable; it is never written to disk or printed.

    # PowerShell
    $env:YOUTUBE_API_KEY = "<key>"
    python scripts/find_libras_videos.py --captions-only
    python scripts/find_libras_videos.py --query "vlog em libras" --creative-commons-only --max-per-query 100
    python scripts/find_libras_videos.py --ids-file ytsl25_bzs_ids.txt --no-search

Quota (default project allocation, see developers.google.com/youtube/v3/getting-started#quota): 100 ``search.list``
calls per day; each call returns up to 50 results, so ``--max-per-query 100`` costs 2 calls per query.
``videos.list`` costs 1 unit per 50 IDs.

The YouTube API Developer Policies limit how long API data may be stored (refresh or delete it within 30 days).
Treat the output as a working list: re-run instead of keeping old copies, and keep your own decisions (who was asked,
what they answered) in a separate sheet. The default output lives under output/, which is git-ignored.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

API = "https://www.googleapis.com/youtube/v3"
ENV_KEY = "YOUTUBE_API_KEY"
DEFAULT_QUERIES = [
    "libras",
    "em libras",
    "língua brasileira de sinais",
    "vlog surdo libras",
    "notícias em libras",
    "aula em libras",
    "história em libras",
]
COLUMNS = [
    "video_id", "url", "title", "channel_id", "channel_title", "channel_url", "published_at", "duration_s",
    "license", "has_captions", "default_language", "default_audio_language", "made_for_kids", "found_by",
    "fetched_at",
]
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

MISSING_KEY_MESSAGE = f"""\
{ENV_KEY} is not set.

This script needs a YouTube Data API v3 key, read from the {ENV_KEY} environment variable.
It only reads metadata (titles, channels, licence, captions yes/no); it never downloads videos.

1. In the Google Cloud Console, create (or pick) a project, enable "YouTube Data API v3",
   and create an API key under APIs & Services > Credentials. Restrict the key to that API.
2. Set the variable in the terminal you run the script from:
     PowerShell:  $env:{ENV_KEY} = "<your key>"
     bash:        export {ENV_KEY}="<your key>"
3. Run the script again.
"""


class ApiError(RuntimeError):
    pass


def parse_duration(iso: str) -> int | None:
    """ISO 8601 duration as used by YouTube (P#DT#H#M#S) -> seconds. None if absent or unparsable."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m or iso in ("P", "PT"):
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def read_ids(path: Path) -> list[str]:
    """Video IDs from a plain list (one per line, # comments) or a CSV with a video_id/id column."""
    text = path.read_text(encoding="utf-8-sig")
    lines = [ln.strip() for ln in text.splitlines()]
    header = next((ln for ln in lines if ln and not ln.startswith("#")), "")
    if "," in header:
        rows = csv.DictReader(ln for ln in lines if ln and not ln.startswith("#"))
        col = next((c for c in (rows.fieldnames or []) if c.strip().lower() in ("video_id", "id", "videoid")), None)
        if col is None:
            raise SystemExit(f"{path}: CSV has no video_id or id column (columns: {rows.fieldnames})")
        raw = [(r.get(col) or "").strip() for r in rows]
    else:
        raw = [ln.split()[0] for ln in lines if ln and not ln.startswith("#")]
    ids, bad = [], []
    for v in raw:
        (ids if ID_RE.match(v) else bad).append(v)
    if bad:
        print(f"warning: skipped {len(bad)} entries that are not 11-character video IDs, e.g. {bad[:3]}",
              file=sys.stderr)
    return list(dict.fromkeys(ids))


class YouTube:
    def __init__(self, key: str, timeout: float = 30.0):
        import requests  # imported here so --help and the missing-key message work without it

        self._key = key
        self._timeout = timeout
        self._session = requests.Session()
        self._requests = requests
        self.calls = defaultdict(int)

    def _get(self, method: str, params: dict) -> dict:
        self.calls[method] += 1
        try:
            r = self._session.get(f"{API}/{method}", params={**params, "key": self._key}, timeout=self._timeout)
        except self._requests.RequestException as e:
            # Messages from requests can contain the full URL, key included: never print them as they are.
            raise ApiError(f"{method}: network error ({type(e).__name__}): "
                           f"{str(e).replace(self._key, '<key>')}") from None
        if r.status_code != 200:
            reason, message = "", ""
            try:
                err = r.json().get("error", {})
                message = err.get("message", "")
                reason = (err.get("errors") or [{}])[0].get("reason", "")
            except ValueError:
                pass
            hint = {
                "quotaExceeded": "daily quota used up; it resets at midnight Pacific Time",
                "dailyLimitExceeded": "daily quota used up; it resets at midnight Pacific Time",
                "keyInvalid": f"the key in {ENV_KEY} is not valid",
                "badRequest": "check the key and the parameters",
                "accessNotConfigured": "enable 'YouTube Data API v3' for the key's Google Cloud project",
                "forbidden": "the key is not allowed to call this API (check its API restrictions)",
            }.get(reason, "")
            detail = "; ".join(x for x in (reason, message.replace(self._key, "<key>"), hint) if x)
            raise ApiError(f"{method}: HTTP {r.status_code}: {detail}")
        return r.json()

    def search(self, query: str, limit: int, region: str, lang: str, cc_only: bool, captions_only: bool) -> list[str]:
        ids: list[str] = []
        token = None
        while len(ids) < limit:
            params = {
                "part": "id", "type": "video", "q": query, "maxResults": min(50, limit - len(ids)),
                "regionCode": region, "relevanceLanguage": lang,
                "videoLicense": "creativeCommon" if cc_only else "any",
                "videoCaption": "closedCaption" if captions_only else "any",
            }
            if token:
                params["pageToken"] = token
            data = self._get("search", params)
            ids += [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]
            token = data.get("nextPageToken")
            if not token:
                break
        return ids

    def videos(self, ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(ids), 50):
            data = self._get("videos", {"part": "snippet,contentDetails,status", "id": ",".join(ids[i:i + 50]),
                                        "maxResults": 50})
            out += data.get("items", [])
        return out


def to_row(item: dict, found_by: str, fetched_at: str) -> dict:
    sn, cd, st = item.get("snippet", {}), item.get("contentDetails", {}), item.get("status", {})
    vid, ch = item.get("id", ""), sn.get("channelId", "")
    return {
        "video_id": vid,
        "url": f"https://www.youtube.com/watch?v={vid}",
        "title": sn.get("title", ""),
        "channel_id": ch,
        "channel_title": sn.get("channelTitle", ""),
        "channel_url": f"https://www.youtube.com/channel/{ch}" if ch else "",
        "published_at": sn.get("publishedAt", ""),
        "duration_s": parse_duration(cd.get("duration", "")),
        "license": st.get("license", ""),
        "has_captions": cd.get("caption", ""),
        "default_language": sn.get("defaultLanguage", ""),
        "default_audio_language": sn.get("defaultAudioLanguage", ""),
        "made_for_kids": st.get("madeForKids", ""),
        "found_by": found_by,
        "fetched_at": fetched_at,
    }


def summarise(rows: list[dict]) -> str:
    by = defaultdict(list)
    for r in rows:
        by[(r["channel_id"], r["channel_title"])].append(r)
    lines = [f"{'videos':>6} {'hours':>6} {'CC BY':>5} {'capt.':>5} {'kids':>4}  channel"]
    for (cid, title), rs in sorted(by.items(), key=lambda kv: -sum(r["duration_s"] or 0 for r in kv[1])):
        hours = sum(r["duration_s"] or 0 for r in rs) / 3600
        cc = sum(r["license"] == "creativeCommon" for r in rs)
        cap = sum(str(r["has_captions"]).lower() == "true" for r in rs)
        kids = sum(r["made_for_kids"] is True for r in rs)
        lines.append(f"{len(rs):>6} {hours:>6.1f} {cc:>5} {cap:>5} {kids:>4}  {title}  ({cid})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stderr, "reconfigure"):  # titles with emoji must not crash a cp1252 console or redirect
        sys.stderr.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Metadata only: this script never downloads videos or captions.")
    ap.add_argument("--query", action="append", help="search query (repeatable); default: a built-in Libras list")
    ap.add_argument("--no-search", action="store_true", help="skip searching; use only --ids-file")
    ap.add_argument("--ids-file", type=Path, help="file of video IDs (plain list or CSV with video_id/id column)")
    ap.add_argument("--max-per-query", type=int, default=50, help="results per query, in pages of 50 (default 50)")
    ap.add_argument("--creative-commons-only", action="store_true", help="search only videos licensed CC BY")
    ap.add_argument("--captions-only", action="store_true", help="search only videos with captions")
    ap.add_argument("--region", default="BR", help="regionCode for search (default BR)")
    ap.add_argument("--lang", default="pt", help="relevanceLanguage for search (default pt)")
    ap.add_argument("--out", type=Path, default=Path("output/candidates.csv"), help="output CSV")
    ap.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds")
    args = ap.parse_args(argv)

    if args.no_search and not args.ids_file:
        ap.error("--no-search needs --ids-file")
    key = os.environ.get(ENV_KEY, "").strip()
    if not key:
        print(MISSING_KEY_MESSAGE, file=sys.stderr)
        return 2

    yt = YouTube(key, timeout=args.timeout)
    found_by: dict[str, list[str]] = defaultdict(list)
    try:
        if args.ids_file:
            for vid in read_ids(args.ids_file):
                found_by[vid].append(f"ids:{args.ids_file.name}")
        if not args.no_search:
            for q in args.query or DEFAULT_QUERIES:
                ids = yt.search(q, args.max_per_query, args.region, args.lang,
                                args.creative_commons_only, args.captions_only)
                print(f"search {q!r}: {len(ids)} videos", file=sys.stderr)
                for vid in ids:
                    found_by[vid].append(f"q:{q}")
        items = yt.videos(list(found_by))
    except ApiError as e:
        print(f"YouTube API error: {e}", file=sys.stderr)
        return 1

    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [to_row(it, " | ".join(found_by.get(it.get("id", ""), [])), fetched_at) for it in items]
    rows.sort(key=lambda r: (r["channel_title"].lower(), r["channel_id"], r["published_at"]))
    missing = len(found_by) - len(rows)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8-sig", newline="") as f:  # BOM so Excel reads the accents
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)

    print(summarise(rows), file=sys.stderr)
    print(f"\n{len(rows)} videos from {len({r['channel_id'] for r in rows})} channels -> {args.out}"
          + (f" ({missing} IDs not returned: deleted, private or invalid)" if missing else ""), file=sys.stderr)
    print(f"API calls: {dict(yt.calls)} (search.list quota: 100 calls/day by default)", file=sys.stderr)
    print("Reminder: metadata only. Ask the owner, and everyone who signs in the videos, before using any of them.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
