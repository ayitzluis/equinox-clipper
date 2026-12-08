#!/usr/bin/env python3
"""Shared helpers for equinox-clipper: rights, transcripts, zones, moments, snapping."""
import json
import os
import re
import subprocess
import sys

RIGHTS_CHOICES = ("own", "permission")
RIGHTS_HELP = (
    "Required. Use 'own' if you own the VOD, or 'permission' if the owner "
    "gave you permission to clip. Refuses to run without this flag."
)
# Hard cap: clips stay under 25 seconds unless the caller raises --max-clip-len.
DEFAULT_CLIP_LEN = 20
DEFAULT_MAX_CLIP_LEN = 24
DEFAULT_PRE_ROLL = 3
DEFAULT_WINDOW = 20
DEFAULT_MOMENTS = "moments.json"
DEFAULT_LOUDNESS_MOMENTS = "moments_raw.json"
DEFAULT_ZONES = "exclusion_zones.json"


def add_rights_arg(parser):
    parser.add_argument("--rights", required=True, choices=RIGHTS_CHOICES,
                        help=RIGHTS_HELP)


def load_jsonl(path):
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def load_segments(path):
    return load_jsonl(path)


def load_transcript_words(path):
    """Flat list of {start, end, word} from a transcript jsonl, sorted by start."""
    words = []
    for seg in load_jsonl(path):
        if seg.get("words"):
            for w in seg["words"]:
                token = (w.get("word") or w.get("text") or "").strip()
                if not token:
                    continue
                words.append({
                    "start": float(w["start"]),
                    "end": float(w["end"]),
                    "word": token,
                })
        else:
            # No word timestamps: split the segment text evenly across [start, end].
            text = (seg.get("text") or "").split()
            if not text:
                continue
            a, b = float(seg["start"]), float(seg["end"])
            if b <= a:
                b = a + 0.4 * len(text)
            step = (b - a) / len(text)
            for i, tok in enumerate(text):
                words.append({
                    "start": a + i * step,
                    "end": a + (i + 1) * step,
                    "word": tok,
                })
    words.sort(key=lambda w: (w["start"], w["end"]))
    return words


def load_zones(path):
    """Return a list of (start, end) from a slur_screen JSON file."""
    data = json.load(open(path))
    if isinstance(data, list):
        zones = data
    else:
        zones = data.get("zones") or []
    out = []
    for z in zones:
        if isinstance(z, (list, tuple)) and len(z) >= 2:
            out.append((float(z[0]), float(z[1])))
        else:
            out.append((float(z["start"]), float(z["end"])))
    return out


def zones_overlap(start, end, zones):
    for a, b in zones:
        if start < b and end > a:
            return True, (a, b)
    return False, None


def merge_zones(zones):
    items = sorted((float(a), float(b)) for a, b in zones if b > a)
    if not items:
        return []
    merged = [items[0]]
    for a, b in items[1:]:
        if a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def write_moments(path, moments):
    with open(path, "w") as f:
        json.dump(moments, f, indent=1)
        f.write("\n")


def snap_window(start, end, words, max_len=DEFAULT_MAX_CLIP_LEN,
                peak=None, vod_dur=None):
    """Expand start/end to the nearest word boundaries, then cap under max_len.

    A cut never starts or ends in the middle of a word. If the inclusive
    snap would reach max_len or more, trim from the side farther from
    `peak` (falling back to the window centre), still on word edges.
    """
    start = float(start)
    end = float(end)
    if vod_dur is not None:
        start = max(0.0, start)
        end = min(float(vod_dur), end)
    if end <= start:
        end = start + 0.5

    if not words:
        if end - start > max_len:
            end = start + max_len
        return start, end

    # Inclusive snap: if a word crosses the cut, keep the whole word.
    for w in words:
        if w["start"] < start < w["end"]:
            start = w["start"]
        if w["start"] < end < w["end"]:
            end = w["end"]

    if vod_dur is not None:
        start = max(0.0, start)
        end = min(float(vod_dur), end)

    def prev_word_end(t, lo):
        cands = [w["end"] for w in words if lo < w["end"] <= t]
        return max(cands) if cands else t

    def next_word_start(t, hi):
        cands = [w["start"] for w in words if t <= w["start"] < hi]
        return min(cands) if cands else t

    if end - start > max_len:
        anchor = float(peak) if peak is not None else (start + end) / 2.0
        # Keep the anchor inside the clip; trim the farther edge first.
        while end - start > max_len + 1e-6:
            left_room = anchor - start
            right_room = end - anchor
            if right_room >= left_room and right_room > 0:
                new_end = prev_word_end(end - 1e-3, start)
                if new_end >= end or end - new_end < 1e-4:
                    new_end = start + max_len
                end = new_end
            else:
                new_start = next_word_start(start + 1e-3, end)
                if new_start <= start or new_start - start < 1e-4:
                    # Can't snap further; hard clamp.
                    if end - start > max_len:
                        if right_room >= left_room:
                            end = start + max_len
                        else:
                            start = end - max_len
                    break
                start = new_start
        if end - start > max_len:
            if (end - anchor) >= (anchor - start):
                end = start + max_len
            else:
                start = end - max_len

    if vod_dur is not None:
        start = max(0.0, start)
        end = min(float(vod_dur), end)
    if end <= start:
        end = min((vod_dur if vod_dur is not None else start + 0.5), start + 0.5)
    return round(start, 3), round(end, 3)


def ffprobe_duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True)
    text = (r.stdout or "").strip()
    if not text:
        raise RuntimeError(f"ffprobe could not read duration of {path}: {r.stderr}")
    return float(text)


def ffprobe_size(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
        capture_output=True, text=True)
    text = (r.stdout or "").strip()
    if "x" not in text:
        raise RuntimeError(f"ffprobe could not read size of {path}: {r.stderr}")
    w, h = text.split("x", 1)
    return int(w), int(h)


def stream_rms(path, sr=8000):
    """Per-second RMS energy of the first audio track, memory-safe."""
    import numpy as np
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vn",
           "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    win = sr  # 1 second
    rms = []
    leftover = b""
    while True:
        raw = proc.stdout.read(sr * 4 * 300)
        if not raw:
            break
        raw = leftover + raw
        n = len(raw) // (win * 4)
        if n:
            data = np.frombuffer(raw[: n * win * 4], dtype=np.float32)
            w = data.reshape(n, win)
            rms.extend(np.sqrt((w ** 2).mean(axis=1)).tolist())
            leftover = raw[n * win * 4:]
        else:
            leftover = raw
    proc.wait()
    return rms


def load_chat_events(path):
    """Chat timestamps in seconds. Accepts jsonl or a JSON list.

    Each row may use t / ts / time / timestamp / offset / start, and
    message / content / text / body for the message (message text is
    optional; a timestamp alone still counts as activity).
    """
    if path.endswith(".jsonl") or path.endswith(".ndjson"):
        rows = load_jsonl(path)
    else:
        data = json.load(open(path))
        if isinstance(data, dict):
            rows = data.get("comments") or data.get("messages") or data.get("chat") or [data]
        else:
            rows = data
    events = []
    for row in rows:
        t = None
        for key in ("t", "ts", "time", "timestamp", "offset", "start", "content_offset_seconds"):
            if key in row and row[key] is not None:
                try:
                    t = float(row[key])
                    break
                except (TypeError, ValueError):
                    continue
        if t is None:
            continue
        msg = ""
        for key in ("message", "content", "text", "body", "comment"):
            if key in row and row[key] is not None:
                if isinstance(row[key], dict) and "body" in row[key]:
                    msg = str(row[key]["body"])
                else:
                    msg = str(row[key])
                break
        events.append((t, msg))
    events.sort()
    return events


def ffmpeg_subtitles_path(path):
    """Escape a filesystem path for ffmpeg's subtitles= filter."""
    p = os.path.abspath(path)
    return (p.replace("\\", "\\\\")
             .replace(":", "\\:")
             .replace("'", r"\'")
             .replace(",", "\\,"))
