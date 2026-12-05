#!/usr/bin/env python3
"""Transcribe a long VOD in ~30-min chunks -> jsonl (resumable).

Usage: transcribe_chunks.py VOD.mp4 [--model small] [--chunk-sec 1800]
       [--out transcript.jsonl]

Long VODs are transcribed in chunks so a full 3h+ file does not OOM a
small machine. Already-finished chunks are skipped on re-runs.
"""
import os, sys, json, subprocess

# The Whisper model is a faster-whisper model NAME (tiny/base/small/medium):
# it downloads on first run. Pass a local snapshot path instead if you
# already have one cached and want to avoid a download.
import argparse
_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("vod", help="VOD file to transcribe")
_ap.add_argument("--model", default=os.environ.get("CLIPPER_MODEL", "small"),
                 help="faster-whisper model name or local snapshot path "
                      "(default: %(default)s)")
_ap.add_argument("--chunk-sec", type=int, default=1800,
                 help="transcription chunk length in seconds (default: %(default)s)")
_ap.add_argument("--out", default=None,
                 help="output .jsonl path (default: <vod-stem>_transcript.jsonl "
                      "next to the VOD)")
_args = _ap.parse_args()
VOD = _args.vod
MODEL_PATH = _args.model
WORK = os.path.dirname(os.path.abspath(VOD))
_stem = os.path.splitext(os.path.basename(VOD))[0]
OUT = _args.out or os.path.join(WORK, f"{_stem}_transcript.jsonl")
CHUNK_SEC = _args.chunk_sec  # 30 min


def duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True)
    return float(r.stdout.strip())


def main():
    total = duration(VOD)
    print(f"duration {total:.0f}s", flush=True)

    import av as _av
    _o = _av.open
    _av.open = lambda *a, **k: _o(
        *a, **{kk: vv for kk, vv in k.items() if kk != "metadata_errors"})
    from faster_whisper import WhisperModel
    model = WhisperModel(MODEL_PATH, device="cpu", compute_type="int8")

    done_starts = set()
    if os.path.exists(OUT):
        for line in open(OUT):
            try:
                done_starts.add(json.loads(line)["_chunk_start"])
            except Exception:
                pass

    n = int(total // CHUNK_SEC) + 1
    out = open(OUT, "a")
    for i in range(n):
        start = i * CHUNK_SEC
        if start in done_starts:
            print(f"chunk {i} already done, skip", flush=True)
            continue
        end = min(start + CHUNK_SEC, total)
        wav = os.path.join(WORK, f"_tchunk_{i}.wav")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-i", VOD,
             "-t", str(end - start), "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", wav], check=True)
        segs, _ = model.transcribe(wav, word_timestamps=True, beam_size=5)
        for s in segs:
            out.write(json.dumps({
                "_chunk_start": start,
                "start": s.start + start,
                "end": s.end + start,
                "text": s.text,
                "words": [{"start": w.start + start, "end": w.end + start,
                           "word": w.word} for w in (s.words or [])]
            }) + "\n")
        out.flush()
        os.remove(wav)
        print(f"chunk {i}/{n - 1} done ({start:.0f}-{end:.0f}s)", flush=True)
    out.close()
    print("TRANSCRIBE DONE", flush=True)


if __name__ == "__main__":
    main()
