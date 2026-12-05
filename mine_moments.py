#!/usr/bin/env python3
"""Scan transcript jsonl for clip candidates: debate, laughs, questions, energy, rants."""
import argparse, json, re

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("transcript", help="transcript .jsonl from transcribe_chunks.py")
_args = _ap.parse_args()
PATH = _args.transcript

DEBATE = {"matter", "lives", "maga", "division", "equal", "politics", "political",
         "agree", "disagree", "wrong", "right", "opinion", "believe", "racist",
         "equality", "protest", "woke", "feminist", "religion", "god", "bible",
         "vote", "president", "country", "america", "stupid", "dumb", "idiot",
         "trash", "garbage", "overrated", "underrated", "goat"}
LAUGH = {"haha", "hahaha", "lol", "lmao", "lmfao", "hehe", "hahahaha"}
ENERGY = {"oh", "wow", "damn", "shit", "bro", "insane", "crazy", "sheesh",
         "ooh", "ayy", "let's", "lets", "no way", "what the"}


def clean(w):
    return re.sub(r"[^\w'\[\]]", "", w.lower())


segs = [json.loads(l) for l in open(PATH)]

print("=== DEBATE HITS ===")
for s in segs:
    words = {clean(w) for w in s["text"].split()}
    hits = words & DEBATE
    if hits and len(s["text"].split()) > 6:
        m, sec = int(s["start"] // 60), s["start"] % 60
        print(f"[{m}:{sec:04.1f}] ({','.join(sorted(hits))}) {s['text'][:160]}")

print("\n=== LAUGHTER ===")
for s in segs:
    words = {clean(w) for w in s["text"].split()}
    if words & LAUGH:
        m, sec = int(s["start"] // 60), s["start"] % 60
        print(f"[{m}:{sec:04.1f}] {s['text'][:160]}")

print("\n=== QUESTIONS (comment bait) ===")
for s in segs:
    if "?" in s["text"] and len(s["text"].split()) > 5:
        m, sec = int(s["start"] // 60), s["start"] % 60
        print(f"[{m}:{sec:04.1f}] {s['text'][:160]}")

print("\n=== RANTS (long segs >25 words, opinion energy) ===")
for s in segs:
    n = len(s["text"].split())
    if n > 25:
        m, sec = int(s["start"] // 60), s["start"] % 60
        print(f"[{m}:{sec:04.1f}] ({n}w) {s['text'][:200]}")
