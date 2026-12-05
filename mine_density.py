#!/usr/bin/env python3
"""Find personality-dense windows: high word count + opinion/emotion markers.
Lobby talk and rants are dense; combat callouts are sparse."""
import argparse, json, re
from collections import defaultdict

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("transcript", help="transcript .jsonl from transcribe_chunks.py")
_ap.add_argument("--window", type=int, default=60,
                 help="window size in seconds (default: %(default)s)")
_args = _ap.parse_args()
PATH = _args.transcript
WIN = _args.window  # 1-min windows by default

EMO = {"haha", "hahaha", "lol", "lmao", "bro", "dude", "man", "shit", "fuck",
       "damn", "crazy", "insane", "stupid", "dumb", "trash", "hate", "love",
       "swear", "god", "jesus", "christ"}
OPIN = {"think", "feel", "believe", "honestly", "actually", "probably",
        "because", "should", "would", "could", "never", "always", "everybody",
        "nobody", "everyone"}


def clean(w):
    return re.sub(r"[^\w']", "", w.lower())


segs = [json.loads(l) for l in open(PATH)]
wins = defaultdict(lambda: {"words": 0, "emo": 0, "opin": 0, "q": 0, "text": []})
for s in segs:
    w = int(s["start"] // WIN)
    words = s["text"].split()
    cw = {clean(x) for x in words}
    wins[w]["words"] += len(words)
    wins[w]["emo"] += len(cw & EMO)
    wins[w]["opin"] += len(cw & OPIN)
    wins[w]["q"] += s["text"].count("?")
    if len(words) > 8:
        wins[w]["text"].append(s["text"][:120])

ranked = []
for w, d in wins.items():
    # dense speech + personality markers, penalize pure callout windows
    score = d["words"] * 0.5 + d["emo"] * 8 + d["opin"] * 6 + d["q"] * 10
    ranked.append((score, w, d))
ranked.sort(reverse=True)

print("top 40 personality-dense minutes:")
for score, w, d in ranked[:40]:
    m = w
    print(f"[{m:3d}m] score={score:5.0f} words={d['words']:4d} "
          f"emo={d['emo']:2d} opin={d['opin']:2d} q={d['q']}")
    for t in d["text"][:2]:
        print(f"         {t}")
