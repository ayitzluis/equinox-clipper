#!/usr/bin/env python3
"""Download a Kick VOD as HLS fragments, then concat and remux to mp4.

Accepts either:
  - a normal Kick VOD link (https://kick.com/<channel>/videos/<uuid>), or
  - a media-playlist base URL (the part before /playlist.m3u8), which is
    the original input.

Kick's HLS still defeats a straight yt-dlp or ffmpeg download of the
media playlist, so fragments are fetched with curl, in parallel, and
resumable. After every fragment is present they are concatenated in
playlist order (not alphabetical) and remuxed with ffmpeg -c copy.

Usage:
  python3 dl_frags.py "https://kick.com/channel/videos/<uuid>" --mp4 vod.mp4
  python3 dl_frags.py "https://stream.kick.com/.../media/hls/720p30" --out frags

Resolution of a Kick page URL tries the public video API, then yt-dlp
(-g, no media download) if it is on PATH. If both fail, pass the media
playlist base URL as before.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

KICK_VOD_RE = re.compile(
    r"https?://(?:www\.)?kick\.com/[\w-]+/videos/"
    r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})",
    re.I,
)
# Older/alternate path used on some share links.
KICK_VIDEO_RE = re.compile(
    r"https?://(?:www\.)?kick\.com/video/"
    r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})",
    re.I,
)


def curl_get(url, dest=None, timeout=60, fail=True):
    cmd = ["curl", "-sS", "--max-time", str(timeout), "-A", UA, "-L"]
    if fail:
        cmd.append("-f")
    if dest:
        cmd.extend(["-o", dest, url])
        return subprocess.run(cmd, capture_output=True, text=True)
    cmd.extend([url])
    return subprocess.run(cmd, capture_output=True, text=True)


def is_playlist_url(url):
    u = url.split("?", 1)[0].rstrip("/")
    return u.endswith(".m3u8") or "/media/hls/" in u or "/hls/" in u


def strip_playlist(url):
    """Return the media-playlist base (the part before /playlist.m3u8)."""
    base = url.split("?", 1)[0].rstrip("/")
    if base.endswith("playlist.m3u8"):
        return base[: -len("/playlist.m3u8")]
    return base


def parse_m3u8_items(text, parent_url=None):
    """Return (tags_or_comments, uris) preserving playlist order."""
    items = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if parent_url and not re.match(r"https?://", s, re.I):
            s = urljoin(parent_url if parent_url.endswith("/")
                        else parent_url + "/", s)
        items.append(s)
    return items


def pick_variant(master_text, master_url, prefer="720"):
    """Pick a media playlist URL from a master playlist, preferring 720p."""
    # Collect (height or name, bandwidth, uri) from EXT-X-STREAM-INF blocks.
    variants = []
    lines = [l.strip() for l in master_text.splitlines() if l.strip()]
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-STREAM-INF:"):
            meta = line.split(":", 1)[1]
            height = None
            res = re.search(r"RESOLUTION=(\d+)x(\d+)", meta)
            if res:
                height = int(res.group(2))
            bw = None
            bwm = re.search(r"BANDWIDTH=(\d+)", meta)
            if bwm:
                bw = int(bwm.group(1))
            uri = None
            if i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                uri = lines[i + 1]
                i += 1
            if uri:
                if not re.match(r"https?://", uri, re.I):
                    uri = urljoin(master_url if master_url.endswith("/")
                                  else master_url.rsplit("/", 1)[0] + "/", uri)
                variants.append((height, bw, uri))
        i += 1
    if not variants:
        return None
    want = None
    m = re.search(r"(\d{3,4})", str(prefer))
    if m:
        want = int(m.group(1))
    if want:
        exact = [v for v in variants if v[0] == want]
        if exact:
            # Prefer a uri that already looks like 720p30 if several match.
            tagged = [v for v in exact if str(prefer) in v[2]]
            return (tagged or exact)[0][2]
        # Closest height at or below the request, else closest overall.
        below = [v for v in variants if v[0] and v[0] <= want]
        pool = below or variants
        pool.sort(key=lambda v: (abs((v[0] or 0) - want), -(v[1] or 0)))
        return pool[0][2]
    # Highest bandwidth if we cannot parse a preference.
    variants.sort(key=lambda v: -(v[1] or 0))
    return variants[0][2]


def media_base_from_playlist_url(playlist_url, prefer="720p30"):
    """If playlist_url is a master, pick a variant; return the media base."""
    r = curl_get(playlist_url, timeout=60)
    if r.returncode != 0:
        # Might already be a base (no playlist.m3u8 in the URL). Try /playlist.m3u8.
        base = strip_playlist(playlist_url)
        r2 = curl_get(base + "/playlist.m3u8", timeout=60)
        if r2.returncode == 0 and r2.stdout:
            return base
        raise RuntimeError(
            f"could not download playlist {playlist_url}: {r.stderr or r.stdout}")
    text = r.stdout or ""
    if "#EXT-X-STREAM-INF" in text:
        variant = pick_variant(text, playlist_url, prefer=prefer)
        if not variant:
            raise RuntimeError("master playlist had no variants")
        print(f"picked variant {variant}", flush=True)
        if variant.split("?", 1)[0].endswith(".m3u8") and \
                not variant.split("?", 1)[0].endswith("/playlist.m3u8"):
            return variant
        return strip_playlist(variant)
    # Already a media playlist. If it is not named playlist.m3u8 (yt-dlp -g
    # returns .../0.m3u8) keep the full URL: appending /playlist.m3u8 to it
    # gives HTTP 400.
    if playlist_url.split("?", 1)[0].endswith(".m3u8") and \
            not playlist_url.split("?", 1)[0].endswith("/playlist.m3u8"):
        return playlist_url
    return strip_playlist(playlist_url)


def kick_id_from_url(url):
    m = KICK_VOD_RE.search(url) or KICK_VIDEO_RE.search(url)
    return m.group(1) if m else None


def playlist_from_api(video_id):
    """Try public Kick video APIs for a source/playback m3u8 URL."""
    urls = [
        f"https://kick.com/api/v1/video/{video_id}",
        f"https://kick.com/api/v2/video/{video_id}",
        f"https://kick.com/api/v2/videos/{video_id}",
    ]
    for api in urls:
        r = curl_get(api, timeout=30, fail=True)
        if r.returncode != 0 or not (r.stdout or "").strip():
            continue
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError:
            continue
        for key in ("source", "playback_url", "url", "src"):
            val = data.get(key) if isinstance(data, dict) else None
            if isinstance(val, dict):
                val = val.get("vod") or val.get("source") or val.get("url")
            if isinstance(val, str) and ".m3u8" in val:
                print(f"resolved playlist via {api}", flush=True)
                return val
        # Nested common shapes.
        blob = json.dumps(data)
        m = re.search(r"https?://[^\"']+\.m3u8[^\"']*", blob)
        if m:
            print(f"resolved playlist via {api}", flush=True)
            return m.group(0)
    return None


def playlist_from_ytdlp(page_url):
    """Use yt-dlp -g to get an m3u8 URL without downloading the VOD."""
    exe = shutil_which("yt-dlp")
    if not exe:
        return None
    cmd = [exe, "-g", "-f", "best[height<=720]/best",
           "--no-warnings", "--no-playlist", page_url]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if r.returncode != 0:
        print(f"yt-dlp -g failed: {(r.stderr or r.stdout or '')[-300:]}",
              flush=True)
        return None
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if line and (".m3u8" in line or line.startswith("http")):
            print("resolved playlist via yt-dlp -g", flush=True)
            return line
    return None


def shutil_which(name):
    from shutil import which
    return which(name)


def resolve_base(url, prefer="720p30"):
    url = url.strip()
    vid = kick_id_from_url(url)
    if vid:
        print(f"Kick VOD id {vid}", flush=True)
        playlist = playlist_from_api(vid) or playlist_from_ytdlp(url)
        if not playlist:
            raise RuntimeError(
                "could not resolve this Kick VOD link to a media playlist. "
                "Pass the media-playlist base URL instead "
                "(the part before /playlist.m3u8, from the VOD page or API)."
            )
        return media_base_from_playlist_url(playlist, prefer=prefer)
    if is_playlist_url(url) or url.startswith("http"):
        if url.startswith("http") and not is_playlist_url(url) and "kick.com" in url:
            # Some other Kick URL we could not parse.
            playlist = playlist_from_ytdlp(url)
            if playlist:
                return media_base_from_playlist_url(playlist, prefer=prefer)
            raise RuntimeError(
                "this does not look like a Kick VOD link or a media-playlist "
                "base URL. Expected https://kick.com/<channel>/videos/<id> "
                "or a URL ending in /media/hls/<quality>."
            )
        if is_playlist_url(url) or "stream.kick.com" in url:
            return media_base_from_playlist_url(url, prefer=prefer)
        # Treat as an already-resolved media base.
        return strip_playlist(url)
    # Local-looking argument? treat as base as before.
    return strip_playlist(url)


def fragment_names(playlist_text):
    """Relative or absolute fragment names, playlist order, .ts or .m4s."""
    names = []
    for line in playlist_text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        names.append(s)
    return names


def frag_filename(frag):
    """Filesystem name for a fragment URI (strip query, keep basename)."""
    path = urlparse(frag).path if re.match(r"https?://", frag, re.I) else frag
    name = os.path.basename(path.rstrip("/")) or re.sub(r"[^\w.-]+", "_", frag)
    return name


def fetch_playlist(base, out_dir):
    pl = os.path.join(out_dir, "playlist.m3u8")
    if base.split("?", 1)[0].endswith(".m3u8"):
        url = base
    else:
        url = base.rstrip("/") + "/playlist.m3u8"
    r = curl_get(url, dest=pl, timeout=60)
    if r.returncode != 0 or not os.path.exists(pl) or os.path.getsize(pl) == 0:
        raise RuntimeError(
            f"failed to download {url}: {(r.stderr or r.stdout or '').strip()}")
    text = open(pl).read()
    frags = fragment_names(text)
    if not frags:
        raise RuntimeError(
            f"playlist at {url} had no fragments "
            "(expected .ts or .m4s entries). Kick's HLS layout may have changed."
        )
    return frags, pl


def download_fragments(base, frags, out_dir, workers):
    def url_for(frag):
        if re.match(r"https?://", frag, re.I):
            return frag
        if base.split("?", 1)[0].endswith(".m3u8"):
            return urljoin(base, frag)
        return base.rstrip("/") + "/" + frag.lstrip("/")

    def dl(frag):
        dest = os.path.join(out_dir, frag_filename(frag))
        if os.path.exists(dest) and os.path.getsize(dest) > 1000:
            return (frag, True)
        for _ in range(8):
            r = subprocess.run(
                ["curl", "-sS", "--max-time", "120", "--retry", "2",
                 "--retry-all-errors", "-C", "-", "-A", UA, "-f",
                 "-L", url_for(frag), "-o", dest],
                capture_output=True)
            if r.returncode == 0 and os.path.exists(dest) and os.path.getsize(dest) > 1000:
                return (frag, True)
        return (frag, False)

    print(f"{len(frags)} fragments", flush=True)
    done = 0
    failed = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for frag, ok in ex.map(dl, frags):
            done += 1
            if not ok:
                print(f"FAIL {frag}", flush=True)
                failed.append(frag)
            if done % 200 == 0:
                print(f"progress {done}/{len(frags)}", flush=True)
    missing = []
    for frag in frags:
        p = os.path.join(out_dir, frag_filename(frag))
        if not (os.path.exists(p) and os.path.getsize(p) > 1000):
            missing.append(frag)
    print(f"complete: {len(frags) - len(missing)}/{len(frags)}", flush=True)
    if missing:
        print("MISSING:", " ".join(missing[:50]), flush=True)
    return missing


def concat_remux(out_dir, frags, mp4_path):
    """Concatenate fragments in playlist order and remux to mp4."""
    concat_path = os.path.join(out_dir, "concat.txt")
    with open(concat_path, "w") as f:
        for frag in frags:
            p = os.path.abspath(os.path.join(out_dir, frag_filename(frag)))
            # ffmpeg concat demuxer: escape single quotes in the path.
            esc = p.replace("'", "'\\''")
            f.write(f"file '{esc}'\n")
    os.makedirs(os.path.dirname(os.path.abspath(mp4_path)) or ".", exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "concat", "-safe", "0", "-i", concat_path,
           "-c", "copy", "-movflags", "+faststart", mp4_path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(mp4_path) or os.path.getsize(mp4_path) < 1000:
        # Some .ts strings need a re-encode; try a light remux fallback.
        print("copy remux failed, retrying with a short re-encode...", flush=True)
        if r.stderr:
            print(r.stderr[-400:], flush=True)
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-f", "concat", "-safe", "0", "-i", concat_path,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
               "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", mp4_path]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg remux failed: {r.stderr or r.stdout}")
    print(f"wrote {mp4_path}", flush=True)
    return mp4_path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url",
                    help="Kick VOD link (https://kick.com/<channel>/videos/<id>) "
                         "or a media-playlist base URL "
                         "(https://stream.kick.com/.../media/hls/720p30)")
    ap.add_argument("--out", default="frags",
                    help="fragment download folder (default: %(default)s)")
    ap.add_argument("--mp4", default="vod.mp4",
                    help="remuxed mp4 path (default: %(default)s)")
    ap.add_argument("--no-remux", action="store_true",
                    help="only download fragments; do not concat/remux")
    ap.add_argument("--workers", type=int, default=4,
                    help="parallel downloads (default: %(default)s)")
    ap.add_argument("--quality", default="720p30",
                    help="preferred variant when the URL resolves to a master "
                         "playlist (default: %(default)s)")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    try:
        base = resolve_base(args.url, prefer=args.quality)
    except RuntimeError as e:
        sys.stderr.write(f"error: {e}\n")
        return 2
    print(f"media base: {base}", flush=True)

    frags, _pl = fetch_playlist(base, args.out)
    missing = download_fragments(base, frags, args.out, args.workers)
    if missing:
        sys.stderr.write(
            f"error: {len(missing)} fragment(s) missing; not remuxing. "
            "Re-run the same command to resume.\n")
        return 1
    if args.no_remux:
        print("skipping remux (--no-remux)", flush=True)
        return 0
    concat_remux(args.out, frags, args.mp4)
    return 0


if __name__ == "__main__":
    sys.exit(main())
