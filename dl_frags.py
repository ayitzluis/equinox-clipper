#!/usr/bin/env python3
"""Download Kick HLS fragments with curl, in parallel, resumably.

Kick's HLS media playlist defeats yt-dlp two ways: the extractor 404s
on direct kick.com/.../videos/<id> URLs, and its Python HTTP stack
chokes reading the media playlist ("0 bytes read"). ffmpeg on the
master URL also dies partway on flaky HLS/TLS. The working method is
to fetch the media playlist URL (from the VOD page HTML or the API
`source` field), download the .ts fragments with curl in parallel,
concatenate them in playlist order, and remux with ffmpeg -c copy.

Usage: dl_frags.py <media-playlist-base-URL> [--out frags] [--workers 4]
Then, in playlist order (not alphabetical):
  grep '\\.ts$' frags/playlist.m3u8 | sed "s|^|file 'frags/|; s|$|'|" > concat.txt
  ffmpeg -f concat -safe 0 -i concat.txt -c copy vod.mp4

Resumable: skips fragments that already exist with size > 0.
"""
import argparse, os, subprocess
from concurrent.futures import ThreadPoolExecutor

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("base", help="HLS media playlist base URL, e.g. "
                 "https://stream.kick.com/.../media/hls/720p30 "
                 "(the part before /playlist.m3u8)")
_ap.add_argument("--out", default="frags",
                 help="fragment download folder (default: %(default)s)")
_ap.add_argument("--workers", type=int, default=4,
                 help="parallel downloads (default: %(default)s)")
_args = _ap.parse_args()
BASE = _args.base.rstrip("/")
OUT = _args.out
os.makedirs(OUT, exist_ok=True)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

def fetch_playlist():
    pl = os.path.join(OUT, "playlist.m3u8")
    r = subprocess.run(["curl", "-s", "--max-time", "60", "-A", UA,
                        f"{BASE}/playlist.m3u8", "-o", pl],
                       capture_output=True, text=True)
    frags = [l.strip() for l in open(pl) if l.strip().endswith(".ts")]
    return frags

def dl(frag):
    p = os.path.join(OUT, frag)
    if os.path.exists(p) and os.path.getsize(p) > 1000:
        return (frag, True)
    for _ in range(8):
        r = subprocess.run(
            ["curl", "-s", "--max-time", "120", "--retry", "2",
             "--retry-all-errors", "-C", "-", "-A", UA,
             f"{BASE}/{frag}", "-o", p],
            capture_output=True)
        if r.returncode == 0 and os.path.exists(p) and os.path.getsize(p) > 1000:
            return (frag, True)
    return (frag, False)

def main():
    frags = fetch_playlist()
    print(f"{len(frags)} fragments", flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=_args.workers) as ex:
        for frag, ok in ex.map(dl, frags):
            done += 1
            if not ok:
                print(f"FAIL {frag}", flush=True)
            if done % 200 == 0:
                print(f"progress {done}/{len(frags)}", flush=True)
    missing = [f for f in frags
               if not (os.path.exists(os.path.join(OUT, f))
                       and os.path.getsize(os.path.join(OUT, f)) > 1000)]
    print(f"complete: {len(frags)-len(missing)}/{len(frags)}", flush=True)
    if missing:
        print("MISSING:", " ".join(missing[:50]), flush=True)

if __name__ == "__main__":
    main()
