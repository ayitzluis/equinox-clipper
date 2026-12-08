#!/usr/bin/env python3
"""Unified moment scorer: speech density plus audio (and chat, if provided).

Ranks windows of the VOD for clipping. Speech density is the main signal:
dense continuous talk is banter, rants, and debate. Audio is a supporting
signal (activity vs silence, with a penalty for combat-loud windows). Chat
is used only when a chat dump is passed with --chat. Loudness-only scoring
is available as --loudness, for the old analyze.py fallback path.

Usage:
  python3 score.py vod.mp4 --transcript vod_transcript.jsonl --rights own
          [--window 20] [--out moments.json] [--chat chat.jsonl]
          [--loudness] [--top 12]

Writes a moments JSON that cut_clips.py consumes by default.
"""
import argparse
import json
import os
import re
import sys

import clipper_lib as lib

EMO = {"haha", "hahaha", "lol", "lmao", "bro", "dude", "man", "shit", "fuck",
       "damn", "crazy", "insane", "stupid", "dumb", "trash", "hate", "love",
       "swear", "god", "jesus", "christ"}
OPIN = {"think", "feel", "believe", "honestly", "actually", "probably",
        "because", "should", "would", "could", "never", "always", "everybody",
        "nobody", "everyone"}


def clean(w):
    return re.sub(r"[^\w']", "", w.lower())


def speech_parts(segs, win_start, win_end):
    words = emo = opin = q = 0
    text_bits = []
    for s in segs:
        a, b = float(s["start"]), float(s.get("end", s["start"]))
        if b <= win_start or a >= win_end:
            continue
        toks = (s.get("text") or "").split()
        cw = {clean(x) for x in toks}
        words += len(toks)
        emo += len(cw & EMO)
        opin += len(cw & OPIN)
        q += (s.get("text") or "").count("?")
        if len(toks) > 8:
            text_bits.append((s.get("text") or "")[:120])
    # Same weights as mine_density.py, scaled to a 20s window so a
    # shorter/longer --window stays comparable.
    span = max(1.0, win_end - win_start)
    scale = 20.0 / span
    score = (words * 0.5 + emo * 8 + opin * 6 + q * 10) * scale
    return score, {"words": words, "emo": emo, "opin": opin, "q": q}, text_bits


def peak_in_window(segs, win_start, win_end, pre_roll):
    """Second inside the window with the most words; used as peak_sec."""
    counts = {}
    for s in segs:
        a, b = float(s["start"]), float(s.get("end", s["start"]))
        if b <= win_start or a >= win_end:
            continue
        n = len((s.get("text") or "").split())
        mid = int(max(win_start, min(b, (a + b) / 2.0)))
        counts[mid] = counts.get(mid, 0) + n
        if s.get("words"):
            for w in s["words"]:
                t = int(float(w["start"]))
                if win_start <= t < win_end:
                    counts[t] = counts.get(t, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    # Fall back so a --pre-roll of 2s places the window start at the cut start.
    return int(win_start + pre_roll)


def score_windows(segs, duration, window, rms=None, chat=None, top_n=12,
                  pre_roll=lib.DEFAULT_PRE_ROLL):
    chat = chat or []
    n_win = int(duration // window) + (1 if duration % window > 0.05 else 0)
    if n_win <= 0:
        n_win = 1

    global_mean = global_std = 0.0
    if rms:
        import statistics
        global_mean = float(statistics.mean(rms))
        global_std = float(statistics.pstdev(rms)) if len(rms) > 1 else 0.0
    quiet = global_mean * 0.3 if rms else 0.0
    combat_thresh = global_mean + 2.0 * global_std if rms else None

    ranked = []
    for i in range(n_win):
        a = i * window
        b = min(a + window, duration)
        if b - a < max(3.0, window * 0.25):
            continue
        speech, parts, text_bits = speech_parts(segs, a, b)
        audio_activity = 0.0
        combat = 0.0
        if rms:
            sl = rms[int(a):max(int(a) + 1, int(b))]
            if sl:
                audio_activity = sum(1 for v in sl if v > quiet) / len(sl)
                if combat_thresh is not None and (sum(sl) / len(sl)) > combat_thresh:
                    combat = 1.0
        chat_n = sum(1 for t, _ in chat if a <= t < b)
        audio_term = 8.0 * audio_activity
        chat_term = 3.0 * min(chat_n, 10)
        combat_pen = 10.0 * combat
        total = speech + audio_term + chat_term - combat_pen
        peak = peak_in_window(segs, a, b, pre_roll)
        # Keep peak inside the window and leave room for pre-roll when possible.
        peak = max(int(a), min(int(b - 1), peak))
        ranked.append({
            "peak_sec": int(peak),
            "start_sec": round(a, 1),
            "end_sec": round(b, 1),
            "score": round(total, 2),
            "parts": {
                "speech": round(speech, 2),
                "audio": round(audio_term, 2),
                "chat": round(chat_term, 2),
                "combat_penalty": round(combat_pen, 2),
                **parts,
            },
            "source": "density+audio" + ("+chat" if chat else ""),
            "_text": text_bits[:2],
        })

    ranked.sort(key=lambda m: -m["score"])
    # Drop overlapping lower-ranked windows (keep the higher score).
    kept = []
    for m in ranked:
        if any(m["start_sec"] < k["end_sec"] and m["end_sec"] > k["start_sec"]
               for k in kept):
            continue
        kept.append(m)
        if len(kept) >= top_n:
            break
    for i, m in enumerate(kept, 1):
        m["rank"] = i
        m.pop("_text", None)
    return kept


def score_loudness(vod, top_n=12, merge_gap=20):
    """Loudness-only fallback (same idea as analyze.py)."""
    import numpy as np
    rms = np.array(lib.stream_rms(vod), dtype=np.float64)
    if len(rms) < 3:
        return []
    sm = np.convolve(rms, np.ones(3) / 3, mode="same")
    mu, sd = float(sm.mean()), float(sm.std())
    thresh = mu + 2.0 * sd
    cand = []
    for i in range(1, len(sm) - 1):
        if sm[i] > thresh and sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1]:
            cand.append((sm[i], i))
    cand.sort(key=lambda x: x[1])
    merged = []
    for val, t in cand:
        if merged and t - merged[-1][1] < merge_gap:
            if val > merged[-1][0]:
                merged[-1] = (val, t)
        else:
            merged.append((val, t))
    merged.sort(key=lambda x: -x[0])
    out = []
    for i, (v, t) in enumerate(merged[:top_n], 1):
        out.append({
            "rank": i,
            "peak_sec": int(t),
            "energy": float(v),
            "score": float(v),
            "source": "loudness",
            "parts": {"energy": float(v)},
        })
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("vod", help="VOD file (used for duration and audio energy)")
    ap.add_argument("--transcript", required=True,
                    help="transcript .jsonl from transcribe_chunks.py")
    lib.add_rights_arg(ap)
    ap.add_argument("--window", type=int, default=lib.DEFAULT_WINDOW,
                    help="scoring window in seconds (default: %(default)s)")
    ap.add_argument("--out", default=lib.DEFAULT_MOMENTS,
                    help="moments JSON for cut_clips.py (default: %(default)s)")
    ap.add_argument("--chat", default=None,
                    help="optional chat dump (json/jsonl with timestamps in seconds)")
    ap.add_argument("--loudness", action="store_true",
                    help="ignore speech density and rank by loudness only "
                         "(the old analyze.py fallback)")
    ap.add_argument("--top", type=int, default=12,
                    help="max moments to keep (default: %(default)s)")
    args = ap.parse_args(argv)

    duration = lib.ffprobe_duration(args.vod)
    print(f"VOD duration {duration:.1f}s  rights={args.rights}", flush=True)

    if args.loudness:
        moments = score_loudness(args.vod, top_n=args.top)
        print(f"loudness-only: {len(moments)} moments", flush=True)
    else:
        segs = lib.load_segments(args.transcript)
        rms = None
        try:
            rms = lib.stream_rms(args.vod)
            print(f"audio: {len(rms)} seconds of RMS", flush=True)
        except Exception as e:
            print(f"warning: audio RMS failed ({e}); scoring speech only",
                  flush=True)
        chat = []
        if args.chat:
            chat = lib.load_chat_events(args.chat)
            print(f"chat: {len(chat)} events from {args.chat}", flush=True)
        moments = score_windows(
            segs, duration, args.window, rms=rms, chat=chat, top_n=args.top)
        print(f"density+audio: {len(moments)} moments (window={args.window}s)",
              flush=True)

    lib.write_moments(args.out, moments)
    for m in moments:
        p = m.get("parts") or {}
        print(f"  #{m['rank']}: peak={m['peak_sec']}s score={m.get('score', 0)} "
              f"source={m.get('source')} speech={p.get('speech', '-')} "
              f"audio={p.get('audio', p.get('energy', '-'))} "
              f"chat={p.get('chat', '-')}",
              flush=True)
    print(f"wrote {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
