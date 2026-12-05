#!/usr/bin/env python3
"""Slur screen over a transcript: flag segments with slurs so they can be
excluded from clips, and print exclusion zones (+-30s around each hit).

This is a pre-cut safety check, not a verdict: review the flagged lines
in context before cutting. Whisper can mis-hear words, and quoted or
reclaimed usage needs a human call.

Usage: slur_screen.py transcript.jsonl [--pad 30]
"""
import argparse, json, re

# Plural-aware patterns. Edit this list for your own community standards;
# the point is a consistent, reviewable screen, not a perfect filter.
PATS = {
 "n-word": r"\bnigg[aeiou]+[rsz]?\b",
 "f-slur": r"\bf+ag+o*t?s?\b",
 "r-word": r"\bretard\w*\b",
 "k-slur": r"\bkike\w*\b",
 "c-slur": r"\bchink\w*\b",
 "sp-word": r"\bspic\w*\b",
 "w-word": r"\bwetback\w*\b",
 "tr-word": r"\btrann\w*\b",
 "d-slur": r"\bdyke\w*\b",
}

def ts(s): return f"{int(s//60)}:{int(s%60):02d}"

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("transcript", help="transcript .jsonl from transcribe_chunks.py")
    ap.add_argument("--pad", type=int, default=30,
                    help="exclusion-zone padding in seconds around each hit "
                         "(default: %(default)s)")
    args = ap.parse_args()
    segs = [json.loads(l) for l in open(args.transcript)]
    hits = []
    for s in segs:
        t = s["text"].lower()
        for name, pat in PATS.items():
            for m in re.finditer(pat, t):
                hits.append((s["start"], s["end"], name, m.group(0), s["text"].strip()))
    print(f"segments={len(segs)} hits={len(hits)}")
    for h in hits:
        print(f"[{ts(h[0])}-{ts(h[1])}] {h[2]}: '{h[3]}' :: {h[4][:120]}")
    # exclusion zones: +-pad around each hit
    zones = sorted({(max(0, h[0]-args.pad), h[1]+args.pad) for h in hits})
    print(f"EXCLUSION ZONES (+-{args.pad}s):", [(round(a), round(b)) for a, b in zones])

if __name__ == "__main__":
    main()
