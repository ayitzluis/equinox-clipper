#!/usr/bin/env python3
"""Cut top highlight clips from the VOD around detected energy peaks.

Usage: cut_clips.py VOD.mp4 [--moments moments_raw.json] [--outdir clips]
       [--pre-roll 8] [--clip-len 45] [--max-clips 10]
"""
import argparse
import json
import os
import subprocess

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("vod", help="VOD file to cut from")
_ap.add_argument("--moments", default="moments_raw.json",
                 help="moments JSON from analyze.py (default: %(default)s)")
_ap.add_argument("--outdir", default="clips",
                 help="output folder (default: %(default)s)")
_ap.add_argument("--pre-roll", type=int, default=8,
                 help="seconds before the peak to start (default: %(default)s)")
_ap.add_argument("--clip-len", type=int, default=45,
                 help="total clip length in seconds (default: %(default)s)")
_ap.add_argument("--max-clips", type=int, default=10,
                 help="max clips to cut (default: %(default)s)")
_args = _ap.parse_args()
VOD = _args.vod
MOMENTS = _args.moments
OUTDIR = _args.outdir
PRE_ROLL = _args.pre_roll        # seconds before the peak to start
CLIP_LEN = _args.clip_len        # total clip length
MAX_CLIPS = _args.max_clips

def vod_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    return float(r.stdout.strip())

def fmt_ts(sec):
    sec = int(sec)
    return f"{sec//3600:02d}{(sec%3600)//60:02d}{sec%60:02d}"

def main():
    os.makedirs(OUTDIR, exist_ok=True)
    dur = vod_duration(VOD)
    print(f"VOD duration: {dur/3600:.2f} h", flush=True)
    moments = json.load(open(MOMENTS))[:MAX_CLIPS]

    made = []
    for i, m in enumerate(moments, 1):
        peak = m["peak_sec"]
        start = max(0, peak - PRE_ROLL)
        length = min(CLIP_LEN, dur - start)
        name = f"clip-{i:02d}-{fmt_ts(peak)}.mp4"
        out = os.path.join(OUTDIR, name)
        print(f"[{i}/{len(moments)}] peak@{peak}s -> {name} "
              f"(start={start:.0f}s len={length:.0f}s)", flush=True)
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.1f}", "-i", VOD,
               "-t", f"{length:.1f}",
               "-c:v", "libx264", "-preset", "medium", "-crf", "20",
               "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", out]
        r = subprocess.run(cmd)
        if r.returncode != 0 or not os.path.exists(out):
            print(f"  FAILED: {name}", flush=True)
            continue
        made.append({"file": name, "peak_sec": peak,
                     "clip_start_sec": int(start), "length_sec": round(length, 1)})
    json.dump(made, open(os.path.join(OUTDIR, "clips.json"), "w"), indent=1)
    print(f"Done: {len(made)} clips -> {OUTDIR}", flush=True)

if __name__ == "__main__":
    main()
