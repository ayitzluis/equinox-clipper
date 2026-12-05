#!/usr/bin/env python3
"""Fast text-only transcription of candidate clips.
Prints an accurate transcript per clip for judging which moments are
worth cutting.

Usage: textclips.py 'clips/*.mp4' [--model small]
"""
import argparse, glob, os

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("pattern", help="glob of candidate clip files, e.g. 'clips/*.mp4'")
_ap.add_argument("--model", default=os.environ.get("CLIPPER_MODEL", "small"),
                 help="faster-whisper model name or local snapshot path "
                      "(default: %(default)s)")
_args = _ap.parse_args()
MODEL_PATH = _args.model

# Heavy imports after arg parsing so --help works without deps installed.
import av as _av
_o = _av.open
_av.open = lambda *a, **k: _o(
    *a, **{kk: vv for kk, vv in k.items() if kk != "metadata_errors"})
from faster_whisper import WhisperModel

print(f"loading {_args.model}...", flush=True)
model = WhisperModel(MODEL_PATH, device="cpu", compute_type="int8")

pattern = _args.pattern
for path in sorted(glob.glob(pattern)):
    print(f"\n===== {os.path.basename(path)} =====", flush=True)
    segs, _ = model.transcribe(path, word_timestamps=False, beam_size=5)
    for s in segs:
        print(f"[{s.start:5.1f}-{s.end:5.1f}] {s.text}", flush=True)
print("\nTEXT DONE", flush=True)
