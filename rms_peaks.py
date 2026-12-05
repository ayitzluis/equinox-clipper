#!/usr/bin/env python3
"""Per-second RMS audio energy -> highlight peaks (mean + 2*std, merge within 45s).

Usage: rms_peaks.py VOD.mp4 [--out peaks.txt]

Note: the loudest moments in a stream are usually teamfights, not
personality. For banter/debate clips, mine SPEECH DENSITY instead
(see mine_density.py) and use RMS peaks only as a cross-check.
"""
import argparse, os, subprocess
import numpy as np

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("vod", help="VOD file to analyze")
_ap.add_argument("--out", default=None,
                 help="output .txt path (default: <vod-stem>_rms_peaks.txt "
                      "next to the VOD)")
_args = _ap.parse_args()
VOD = _args.vod
_stem = os.path.splitext(os.path.basename(VOD))[0]
OUT = _args.out or os.path.join(os.path.dirname(os.path.abspath(VOD)),
                                f"{_stem}_rms_peaks.txt")
SR = 16000
BLOCK = 60  # seconds per read block

def main():
    cmd = ["ffmpeg", "-v", "error", "-i", VOD, "-ac", "1", "-ar", str(SR),
           "-c:a", "pcm_f32le", "-f", "f32le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    rms = []
    n = 0
    while True:
        raw = p.stdout.read(SR * BLOCK * 4)
        if not raw:
            break
        a = np.frombuffer(raw, dtype=np.float32)
        # per-second RMS
        for s in range(0, len(a) // SR):
            seg = a[s * SR:(s + 1) * SR]
            rms.append(float(np.sqrt(np.mean(seg ** 2))))
        n += len(a) // SR
        if n % 600 == 0:
            print(f"{n}s analyzed", flush=True)
    p.wait()
    rms = np.array(rms)
    mean, std = rms.mean(), rms.std()
    thresh = mean + 2 * std
    print(f"seconds={len(rms)} mean={mean:.4f} std={std:.4f} thresh={thresh:.4f}",
          flush=True)
    peaks = [i for i, v in enumerate(rms) if v > thresh]
    # merge within 45s
    merged = []
    for pk in peaks:
        if merged and pk - merged[-1][1] <= 45:
            merged[-1][1] = pk
            merged[-1][2] = max(merged[-1][2], float(rms[pk]))
        else:
            merged.append([pk, pk, float(rms[pk])])
    # rank by peak energy, keep top 30
    merged.sort(key=lambda x: -x[2])
    with open(OUT, "w") as f:
        for s, e, v in merged[:30]:
            f.write(f"{s}\t{e}\t{v:.4f}\n")
    print(f"wrote {OUT} ({min(30, len(merged))} peaks)", flush=True)

if __name__ == "__main__":
    main()
