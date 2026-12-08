#!/usr/bin/env python3
"""Cut highlight clips from the VOD around scored moments.

Default length is 20 seconds (18-22s target, 15s allowed short floor),
hard-capped at 22, with a 2-second pre-roll. If a transcript is given, start and end snap to word
boundaries so a cut never lands mid-word.

By default this reads moments.json from score.py (speech density plus
audio). Pass --loudness to use moments_raw.json from analyze.py instead.

Candidates that overlap a slur_screen exclusion zone are skipped unless
you pass --allow-slur-zones.

Usage:
  python3 cut_clips.py vod.mp4 --rights own
          [--moments moments.json] [--transcript vod_transcript.jsonl]
          [--zones exclusion_zones.json] [--outdir clips]
          [--pre-roll 2] [--clip-len 20] [--max-clip-len 22]
          [--min-clip-len 15]
"""
import argparse
import json
import os
import subprocess
import sys

import clipper_lib as lib


def fmt_ts(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}{(sec % 3600) // 60:02d}{sec % 60:02d}"


def resolve_moments_path(args):
    if args.moments:
        return args.moments
    if args.loudness:
        return lib.DEFAULT_LOUDNESS_MOMENTS
    if os.path.exists(lib.DEFAULT_MOMENTS):
        return lib.DEFAULT_MOMENTS
    if os.path.exists(lib.DEFAULT_LOUDNESS_MOMENTS):
        print(f"warning: {lib.DEFAULT_MOMENTS} not found; falling back to "
              f"loudness moments in {lib.DEFAULT_LOUDNESS_MOMENTS}",
              flush=True)
        return lib.DEFAULT_LOUDNESS_MOMENTS
    sys.stderr.write(
        f"error: no moments file. Run score.py (writes {lib.DEFAULT_MOMENTS}) "
        f"or pass --moments / --loudness.\n")
    sys.exit(2)


def resolve_zones_path(args):
    if args.zones:
        return args.zones
    if os.path.exists(lib.DEFAULT_ZONES):
        return lib.DEFAULT_ZONES
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("vod", help="VOD file to cut from")
    lib.add_rights_arg(ap)
    ap.add_argument("--moments", default=None,
                    help="moments JSON (default: moments.json from score.py, "
                         "or moments_raw.json if you pass --loudness)")
    ap.add_argument("--loudness", action="store_true",
                    help="use loudness-only moments (moments_raw.json from "
                         "analyze.py) instead of speech-density moments")
    ap.add_argument("--transcript", default=None,
                    help="transcript .jsonl used to snap cuts to word boundaries")
    ap.add_argument("--zones", default=None,
                    help="exclusion zones JSON from slur_screen.py "
                         f"(default: {lib.DEFAULT_ZONES} if present)")
    ap.add_argument("--allow-slur-zones", action="store_true",
                    help="do not skip candidates that overlap a slur exclusion "
                         "zone (you should have reviewed those hits in context)")
    ap.add_argument("--outdir", default="clips",
                    help="output folder (default: %(default)s)")
    ap.add_argument("--pre-roll", type=float, default=lib.DEFAULT_PRE_ROLL,
                    help="seconds before the peak to start (default: %(default)s)")
    ap.add_argument("--clip-len", type=float, default=lib.DEFAULT_CLIP_LEN,
                    help="target clip length in seconds (default: %(default)s)")
    ap.add_argument("--max-clip-len", type=float, default=lib.DEFAULT_MAX_CLIP_LEN,
                    help="hard cap for the 18-22s target, must stay under 25 "
                         "(default: %(default)s)")
    ap.add_argument("--min-clip-len", type=float, default=lib.DEFAULT_MIN_CLIP_LEN,
                    help="skip candidates shorter than this; 15 is the allowed "
                         "short floor (default: %(default)s). Use 0 to keep any length.")
    ap.add_argument("--max-clips", type=int, default=8,
                    help="max clips to cut (default: %(default)s)")
    args = ap.parse_args(argv)

    if args.max_clip_len >= 25:
        sys.stderr.write("error: --max-clip-len must be under 25 seconds\n")
        return 2
    clip_len = min(args.clip_len, args.max_clip_len)
    if args.clip_len > args.max_clip_len:
        print(f"note: --clip-len {args.clip_len} capped to {clip_len}s "
              f"(--max-clip-len {args.max_clip_len})", flush=True)

    moments_path = resolve_moments_path(args)
    if not os.path.exists(moments_path):
        sys.stderr.write(f"error: moments file not found: {moments_path}\n")
        return 2
    moments = json.load(open(moments_path))[:args.max_clips]
    print(f"moments: {moments_path}  ({len(moments)} candidates)  "
          f"rights={args.rights}", flush=True)

    words = []
    if args.transcript:
        words = lib.load_transcript_words(args.transcript)
        print(f"transcript: {len(words)} words from {args.transcript}",
              flush=True)
    else:
        print("warning: no --transcript; cuts will not snap to word boundaries",
              flush=True)

    zones = []
    zones_path = resolve_zones_path(args)
    if zones_path:
        if not os.path.exists(zones_path):
            sys.stderr.write(f"error: zones file not found: {zones_path}\n")
            return 2
        zones = lib.load_zones(zones_path)
        print(f"zones: {len(zones)} exclusion windows from {zones_path}",
              flush=True)
    else:
        print("warning: no exclusion zones loaded; run slur_screen.py first",
              flush=True)
    if args.allow_slur_zones:
        print("warning: --allow-slur-zones set; overlapping candidates will "
              "be cut anyway", flush=True)

    os.makedirs(args.outdir, exist_ok=True)
    dur = lib.ffprobe_duration(args.vod)
    print(f"VOD duration: {dur:.1f}s ({dur / 3600:.2f} h)", flush=True)

    made = []
    skipped = []
    for i, m in enumerate(moments, 1):
        peak = float(m["peak_sec"])
        start = max(0.0, peak - args.pre_roll)
        end = min(dur, start + clip_len)
        if words:
            start, end = lib.snap_window(
                start, end, words, max_len=args.max_clip_len,
                peak=peak, vod_dur=dur)
        length = end - start
        if length <= 0.25:
            print(f"[{i}] peak@{peak}s skipped: empty window after snap",
                  flush=True)
            skipped.append({"peak_sec": peak, "reason": "empty"})
            continue
        # Safety skips report first: a candidate inside a slur zone is a
        # slur_zone skip even if it is also under the length floor.
        hit, zone = lib.zones_overlap(start, end, zones)
        if hit and not args.allow_slur_zones:
            print(f"[{i}] peak@{peak}s skipped: overlaps slur zone "
                  f"{zone[0]:.0f}-{zone[1]:.0f}s", flush=True)
            skipped.append({"peak_sec": peak, "reason": "slur_zone",
                            "zone": [zone[0], zone[1]],
                            "clip_start_sec": start, "clip_end_sec": end})
            continue
        if args.min_clip_len and length < args.min_clip_len:
            print(f"[{i}] peak@{peak}s skipped: {length:.2f}s is under "
                  f"--min-clip-len {args.min_clip_len}s", flush=True)
            skipped.append({"peak_sec": peak, "reason": "too_short",
                            "length_sec": round(length, 3),
                            "clip_start_sec": start, "clip_end_sec": end})
            continue

        name = f"clip-{len(made) + 1:02d}-{fmt_ts(peak)}.mp4"
        out = os.path.join(args.outdir, name)
        print(f"[{i}/{len(moments)}] peak@{peak:.0f}s -> {name} "
              f"(start={start:.2f}s len={length:.2f}s)", flush=True)
        # -ss before -i seeks by keyframe index (fast) and, because we
        # re-encode, ffmpeg still trims to the exact frame. -ss after -i
        # decodes from the start of the VOD for every clip, so a clip at
        # hour 3 costs minutes.
        cmd = ["ffmpeg", "-v", "error", "-y",
               "-ss", f"{start:.3f}", "-i", args.vod,
               "-t", f"{length:.3f}",
               "-c:v", "libx264", "-preset", "medium", "-crf", "20",
               "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", out]
        r = subprocess.run(cmd)
        if r.returncode != 0 or not os.path.exists(out):
            print(f"  FAILED: {name}", flush=True)
            skipped.append({"peak_sec": peak, "reason": "ffmpeg"})
            continue
        made.append({
            "file": name,
            "peak_sec": int(peak),
            "clip_start_sec": round(start, 3),
            "clip_end_sec": round(end, 3),
            "length_sec": round(length, 3),
            "source": m.get("source"),
            "score": m.get("score"),
        })

    payload = {"rights": args.rights, "moments": moments_path,
               "clips": made, "skipped": skipped}
    json.dump(payload, open(os.path.join(args.outdir, "clips.json"), "w"), indent=1)
    print(f"Done: {len(made)} clips -> {args.outdir}  "
          f"({len(skipped)} skipped)", flush=True)
    return 0 if made or moments else 1


if __name__ == "__main__":
    sys.exit(main())
