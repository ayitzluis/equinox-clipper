#!/usr/bin/env python3
"""Slur screen over a transcript: flag segments with slurs so they can be
excluded from clips, and write exclusion zones (+-30s around each hit).

This is a pre-cut safety check, not a verdict: review the flagged lines
in context before cutting. Whisper can mis-hear words, and quoted or
reclaimed usage needs a human call.

Usage: slur_screen.py transcript.jsonl [--pad 30] [--out exclusion_zones.json]

cut_clips.py reads the zones file and skips any candidate that overlaps
a zone, unless you pass --allow-slur-zones.
"""
import argparse
import json
import re
import sys

import clipper_lib as lib

# Word-boundary patterns. Tight enough to avoid obvious false positives
# (e.g. "spicy" must not match the sp-word). Edit this list for your
# own community standards; the point is a consistent, reviewable screen,
# not a perfect filter.
PATS = {
    "n-word": r"\bnigg[aeiou]+[rsz]?\b",
    "f-slur": r"\bf+ag+o*t?s?\b",
    "r-word": r"\bretard(?:ed|s)?\b",
    "k-slur": r"\bkikes?\b",
    "c-slur": r"\bchinks?\b",
    "sp-word": r"\bspics?\b",
    "w-word": r"\bwetbacks?\b",
    "tr-word": r"\btrann(?:y|ie|ies)?\b",
    "d-slur": r"\bdykes?\b",
}


def ts(s):
    return f"{int(s // 60)}:{int(s % 60):02d}"


def screen(segs, pad=30):
    hits = []
    for s in segs:
        t = (s.get("text") or "").lower()
        for name, pat in PATS.items():
            for m in re.finditer(pat, t):
                hits.append({
                    "start": float(s["start"]),
                    "end": float(s.get("end", s["start"])),
                    "name": name,
                    "match": m.group(0),
                    "text": (s.get("text") or "").strip(),
                })
    raw = [(max(0.0, h["start"] - pad), h["end"] + pad) for h in hits]
    zones = lib.merge_zones(raw)
    return hits, zones


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("transcript", help="transcript .jsonl from transcribe_chunks.py")
    ap.add_argument("--pad", type=int, default=30,
                    help="exclusion-zone padding in seconds around each hit "
                         "(default: %(default)s)")
    ap.add_argument("--out", default=lib.DEFAULT_ZONES,
                    help="zones JSON for cut_clips.py (default: %(default)s)")
    args = ap.parse_args(argv)

    segs = lib.load_segments(args.transcript)
    hits, zones = screen(segs, pad=args.pad)
    print(f"segments={len(segs)} hits={len(hits)}")
    for h in hits:
        print(f"[{ts(h['start'])}-{ts(h['end'])}] {h['name']}: '{h['match']}' "
              f":: {h['text'][:120]}")
    print(f"EXCLUSION ZONES (+-{args.pad}s):",
          [(round(a), round(b)) for a, b in zones])
    payload = {
        "pad": args.pad,
        "transcript": args.transcript,
        "hits": hits,
        "zones": [{"start": a, "end": b} for a, b in zones],
    }
    with open(args.out, "w") as f:
        json.dump(payload, f, indent=1)
        f.write("\n")
    print(f"wrote {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
