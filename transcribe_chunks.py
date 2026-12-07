#!/usr/bin/env python3
"""Transcribe a long VOD in ~30-min chunks -> jsonl (resumable).

Usage: transcribe_chunks.py VOD.mp4 [--model small] [--chunk-sec 1800]
       [--out transcript.jsonl] [--overlap 2]

Long VODs are transcribed in chunks so a full 3h+ file does not OOM a
small machine. A chunk is only marked done after every segment from
that chunk has been written, so a mid-chunk crash does not lose the
rest of the chunk on the next run. Chunks overlap by a few seconds and
words are deduped at the boundary so a word split across the join is
kept once, with a stable timestamp.
"""
import json
import os
import subprocess
import sys

import argparse

OVERLAP_DEFAULT = 2.0


def duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True)
    return float(r.stdout.strip())


def load_done(done_path):
    starts = set()
    if os.path.exists(done_path):
        for line in open(done_path):
            line = line.strip()
            if not line:
                continue
            try:
                starts.add(int(float(line)))
            except ValueError:
                pass
    return starts


def purge_incomplete(out_path, done_starts):
    """Drop jsonl lines that belong to a chunk that never finished."""
    if not os.path.exists(out_path):
        return 0
    kept, dropped = [], 0
    for line in open(out_path):
        raw = line.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            dropped += 1
            continue
        start = row.get("_chunk_start")
        if start is None or int(float(start)) in done_starts:
            kept.append(json.dumps(row) + "\n")
        else:
            dropped += 1
    with open(out_path, "w") as f:
        f.writelines(kept)
    return dropped


def mark_done(done_path, start):
    with open(done_path, "a") as f:
        f.write(f"{int(start)}\n")
        f.flush()
        os.fsync(f.fileno())


def in_chunk(t, chunk_start, chunk_end, is_last):
    if is_last:
        return chunk_start <= t <= chunk_end + 1e-6
    return chunk_start <= t < chunk_end


def extract_words(seg, ext_start, chunk_start, chunk_end, is_last):
    words = []
    for w in (seg.words or []):
        token = (w.word or "").strip()
        if not token:
            continue
        ws = w.start + ext_start
        we = w.end + ext_start
        if in_chunk(ws, chunk_start, chunk_end, is_last):
            words.append({"start": ws, "end": we, "word": token})
    return words


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("vod", help="VOD file to transcribe")
    ap.add_argument("--model", default=os.environ.get("CLIPPER_MODEL", "small"),
                    help="faster-whisper model name or local snapshot path "
                         "(default: %(default)s)")
    ap.add_argument("--chunk-sec", type=int, default=1800,
                    help="transcription chunk length in seconds (default: %(default)s)")
    ap.add_argument("--overlap", type=float, default=OVERLAP_DEFAULT,
                    help="seconds of overlap on each side of a chunk so words "
                         "on the boundary are not lost (default: %(default)s)")
    ap.add_argument("--out", default=None,
                    help="output .jsonl path (default: <vod-stem>_transcript.jsonl "
                         "next to the VOD)")
    args = ap.parse_args(argv)

    vod = args.vod
    work = os.path.dirname(os.path.abspath(vod))
    stem = os.path.splitext(os.path.basename(vod))[0]
    out = args.out or os.path.join(work, f"{stem}_transcript.jsonl")
    done_path = out + ".done"
    chunk_sec = args.chunk_sec
    overlap = max(0.0, args.overlap)

    total = duration(vod)
    print(f"duration {total:.0f}s  chunk={chunk_sec}s overlap={overlap}s",
          flush=True)

    import av as _av
    _orig_open = _av.open

    def _patched_open(*a, **k):
        k.pop("metadata_errors", None)
        return _orig_open(*a, **k)

    _av.open = _patched_open
    from faster_whisper import WhisperModel
    model = WhisperModel(args.model, device="cpu", compute_type="int8")

    done_starts = load_done(done_path)
    dropped = purge_incomplete(out, done_starts)
    if dropped:
        print(f"purged {dropped} lines from unfinished chunks", flush=True)

    # Do not emit an empty last chunk when duration is an exact multiple.
    n = int(total // chunk_sec)
    if total - n * chunk_sec > 0.05:
        n += 1
    if n == 0:
        n = 1

    for i in range(n):
        start = i * chunk_sec
        if start >= total:
            continue
        if int(start) in done_starts:
            print(f"chunk {i} already done, skip", flush=True)
            continue
        end = min(start + chunk_sec, total)
        if end - start <= 0.05:
            print(f"chunk {i} empty, skip", flush=True)
            continue
        is_last = (i == n - 1) or (end >= total - 0.05)
        ext_start = max(0.0, start - overlap)
        ext_end = min(total, end + overlap)
        wav = os.path.join(work, f"_tchunk_{i}.wav")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", str(ext_start), "-i", vod,
             "-t", str(ext_end - ext_start), "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", wav], check=True)

        tmp = out + f".chunk-{i}.tmp"
        try:
            segs, _ = model.transcribe(wav, word_timestamps=True, beam_size=5)
            with open(tmp, "w") as tf:
                for s in segs:
                    words = extract_words(s, ext_start, start, end, is_last)
                    seg_start = s.start + ext_start
                    seg_end = s.end + ext_start
                    # Keep a segment if it has in-range words, or if its
                    # start falls in this chunk (covers segments with no
                    # word timestamps).
                    if words:
                        seg_start = words[0]["start"]
                        seg_end = words[-1]["end"]
                        text = " ".join(w["word"] for w in words)
                    elif not in_chunk(seg_start, start, end, is_last):
                        continue
                    else:
                        text = s.text
                    tf.write(json.dumps({
                        "_chunk_start": int(start),
                        "start": seg_start,
                        "end": seg_end,
                        "text": text,
                        "words": words,
                    }) + "\n")
                tf.flush()
                os.fsync(tf.fileno())
            with open(out, "a") as of, open(tmp) as tf:
                of.write(tf.read())
                of.flush()
                os.fsync(of.fileno())
            mark_done(done_path, start)
            print(f"chunk {i}/{n - 1} done ({start:.0f}-{end:.0f}s)", flush=True)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
            if os.path.exists(wav):
                os.remove(wav)

    print("TRANSCRIBE DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
