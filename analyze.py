#!/usr/bin/env python3
"""Find high-energy moments in a VOD via short-window RMS audio energy.

Usage: analyze.py VOD.mp4 [--out moments_raw.json]
Writes ranked peak seconds (energy, peak_sec) as JSON for cut_clips.py.
"""
import argparse
import json
import subprocess
import numpy as np

SR = 8000          # sample rate for analysis (plenty for energy)
WIN = 1.0          # seconds per energy window
MERGE_GAP = 45     # seconds: merge peaks closer than this
TOP_N = 12         # candidate moments to keep (we'll cut top 8-10)

def stream_rms(path):
    """Yield per-second RMS by streaming raw audio in chunks (memory-safe)."""
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vn",
           "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    win_samples = int(SR * WIN)
    chunk_secs = 300  # 5-min chunks
    chunk_samples = SR * chunk_secs
    rms_list = []
    leftover = np.zeros(0, dtype=np.float32)
    while True:
        raw = proc.stdout.read(chunk_samples * 4)
        if not raw:
            break
        data = np.frombuffer(raw, dtype=np.float32)
        data = np.concatenate([leftover, data])
        n_win = len(data) // win_samples
        if n_win:
            w = data[: n_win * win_samples].reshape(n_win, win_samples)
            rms_list.extend(np.sqrt((w ** 2).mean(axis=1)).tolist())
            leftover = data[n_win * win_samples:]
        else:
            leftover = data
    proc.wait()
    return np.array(rms_list, dtype=np.float64)

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("vod", nargs="?", default="vod.mp4",
                    help="VOD file (default: %(default)s)")
    ap.add_argument("--out", default="moments_raw.json",
                    help="output JSON path (default: %(default)s)")
    args = ap.parse_args()
    print("Computing per-second RMS energy ...", flush=True)
    rms = stream_rms(args.vod)
    n = len(rms)
    print(f"  VOD length: {n/3600:.2f} h ({n} windows)", flush=True)

    # Light smoothing (3s moving average) to kill single-sample spikes
    k = np.ones(3) / 3
    sm = np.convolve(rms, k, mode="same")

    # Adaptive threshold: loud relative to this stream
    mu, sd = sm.mean(), sm.std()
    thresh = mu + 2.0 * sd
    print(f"  mean={mu:.4f} std={sd:.4f} thresh={thresh:.4f}", flush=True)

    # Local maxima above threshold
    cand = []
    for i in range(1, n - 1):
        if sm[i] > thresh and sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1]:
            cand.append((sm[i], i))
    print(f"  raw candidates above threshold: {len(cand)}", flush=True)

    # Merge candidates within MERGE_GAP seconds (keep the loudest)
    cand.sort(key=lambda x: x[1])
    merged = []
    for val, t in cand:
        if merged and t - merged[-1][1] < MERGE_GAP:
            if val > merged[-1][0]:
                merged[-1] = (val, t)
        else:
            merged.append((val, t))

    # Rank by energy, keep top N
    merged.sort(key=lambda x: -x[0])
    top = merged[:TOP_N]
    print(f"  merged moments: {len(merged)}, keeping top {len(top)}", flush=True)

    out = [{"rank": i + 1, "peak_sec": int(t), "energy": float(v)}
           for i, (v, t) in enumerate(top)]
    json.dump(out, open(args.out, "w"), indent=1)
    for m in out:
        s = m["peak_sec"]
        print(f"  #{m['rank']}: {s//3600:02d}:{(s%3600)//60:02d}:{s%60:02d}  energy={m['energy']:.4f}")

if __name__ == "__main__":
    main()
