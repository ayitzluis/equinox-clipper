#!/usr/bin/env python3
"""Find personality-dense windows: high word count + opinion/emotion markers.

Lobby talk and rants are dense; combat callouts are sparse.

This is a transcript-only lens. For the unified scorer that also uses
audio (and chat, if you have it) and writes the moments file the cutter
reads, use score.py. This script can still write a moments JSON with
--out if you want a speech-only list.

Usage: mine_density.py transcript.jsonl [--window 20] [--out moments_density.json]
"""
import argparse
import re
import sys

import clipper_lib as lib
import score as scoremod

# Re-export the marker sets so existing notes still point here.
EMO = scoremod.EMO
OPIN = scoremod.OPIN


def clean(w):
    return scoremod.clean(w)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("transcript", help="transcript .jsonl from transcribe_chunks.py")
    ap.add_argument("--window", type=int, default=lib.DEFAULT_WINDOW,
                    help="window size in seconds (default: %(default)s)")
    ap.add_argument("--out", default=None,
                    help="optional moments JSON (speech density only)")
    ap.add_argument("--top", type=int, default=40,
                    help="how many windows to print (default: %(default)s)")
    args = ap.parse_args(argv)

    segs = lib.load_segments(args.transcript)
    if not segs:
        print("no segments in transcript", flush=True)
        return 1
    duration = max(float(s.get("end", s["start"])) for s in segs)
    moments = scoremod.score_windows(
        segs, duration, args.window, rms=None, chat=None, top_n=args.top)
    print(f"top {min(args.top, len(moments))} personality-dense "
          f"{args.window}s windows (speech only):")
    for m in moments:
        d = m["parts"]
        label = f"{m['start_sec']:.0f}-{m['end_sec']:.0f}s"
        print(f"[{label:>12}] score={m['score']:5.0f} words={d['words']:4d} "
              f"emo={d['emo']:2d} opin={d['opin']:2d} q={d['q']}")
        snippets = []
        for s in segs:
            if float(s["start"]) >= m["end_sec"] or float(s.get("end", s["start"])) <= m["start_sec"]:
                continue
            toks = (s.get("text") or "").split()
            if len(toks) > 8:
                snippets.append((s.get("text") or "")[:120])
            if len(snippets) >= 2:
                break
        for line in snippets:
            print(f"         {line}")
    if args.out:
        for m in moments:
            m["source"] = "density"
        lib.write_moments(args.out, moments)
        print(f"wrote {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
