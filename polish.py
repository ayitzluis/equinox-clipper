#!/usr/bin/env python3
"""Polish raw clips: transcribe, score, burn karaoke captions, render
16:9 baseline + 9:16 vertical.

Per clip:
  <name>-baseline.mp4 : 1280x720 landscape, facecam punch-in hook,
                        bold YELLOW centered karaoke captions burned in.
  <name>-vertical.mp4 : 1080x1920 blurred-fill reframe, same yellow captions.
Also: virality scores -> scores.md (ranked).

The punch-in crop is scaled from the input resolution, so 720p and
1080p sources both work. Captions are checked on rendered frames at
word timestamps: if tesseract is available the text is read back,
otherwise the caption region is compared to an uncaptioned render.
A failed check ships the reframe-only file (no captions). Wrong
captions are worse than none.
"""
import os
import re
import shutil
import subprocess
import json
import tempfile

import clipper_lib as lib

INPUT_DIR = os.environ.get("CLIPPER_INPUT_DIR", "clips-in")
OUTPUT_DIR = os.environ.get("CLIPPER_OUTPUT_DIR", "clips-out")
MODEL_NAME = os.environ.get("CLIPPER_MODEL", "small")
HOOK_DUR = float(os.environ.get("CLIPPER_HOOK_DUR", "2.5"))

LAUGH = {"haha", "hahaha", "lol", "lmao", "lmfao", "hehe", "[laughter]",
         "(laughter)", "ha"}
DEBATE = {"matter", "lives", "maga", "division", "equal", "politics",
          "political", "agree", "disagree", "wrong", "right", "opinion",
          "believe", "racist", "equality", "protest"}
ENERGY = {"oh", "wow", "damn", "shit", "bro", "yeah", "lets", "let's", "go",
          "way", "insane", "crazy", "ayy", "ooh", "sheesh"}
BOLD = {"best", "never", "always", "nobody", "everybody", "everyone", "all",
        "insane", "crazy", "wild", "literally"}

BASE_W, BASE_H = 1280, 720
VERT_W, VERT_H = 1080, 1920


def clean(w):
    return re.sub(r"[^\w'\[\]]", "", w.lower())


def transcribe(path, model):
    segs, _ = model.transcribe(path, word_timestamps=True, beam_size=5)
    words = []
    for s in segs:
        for w in (s.words or []):
            t = w.word.strip()
            if t:
                words.append((w.start, w.end, t))
    return words, " ".join(t for _, _, t in words)


def score_clip(words, full):
    first3 = " ".join(t for s, e, t in words if s < 3.0)
    hook = 0
    if "?" in first3:
        hook += 10
    if any(clean(t) in BOLD for s, _, t in words if s < 3.0):
        hook += 8
    if any(clean(t) in LAUGH for s, _, t in words if s < 3.0):
        hook += 7
    hook = min(25, hook)
    laughs = sum(1 for _, _, t in words if clean(t) in LAUGH)
    debate_hits = sum(1 for _, _, t in words if clean(t) in DEBATE)
    energy_hits = sum(1 for _, _, t in words if clean(t) in ENERGY)
    questions = full.count("?")
    sentences = [s.strip() for s in re.split(r"[.!?]+", full) if s.strip()]
    punchy = sum(1 for s in sentences if 3 <= len(s.split()) <= 8)
    parts = dict(hook=min(25, hook), laugh=min(20, laughs * 7),
                 debate=min(20, debate_hits * 5),
                 energy=min(15, energy_hits * 2),
                 share=min(20, questions * 6 + punchy * 2),
                 n_words=len(words), n_laughs=laughs,
                 n_debate=debate_hits, n_questions=questions)
    return sum([parts["hook"], parts["laugh"], parts["debate"],
                parts["energy"], parts["share"]]), parts


def ass_escape(t):
    return t.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def write_ass(words, out_path, resx, resy, fontsize, max_words=4, t0=0.0, max_gap=2.0):
    """Write karaoke ASS with clip-relative (0-based) event times.

    `words` are (start, end, text) tuples. When they come from slicing the
    full-VOD transcript by window they are VOD-absolute — pass the clip's
    VOD start as `t0` and it is subtracted from every event. When they come
    from transcribing the cut file itself they are already clip-relative —
    pass t0=0.0. Forgetting t0 silently drops ALL captions: libass never
    displays events beyond the clip length (batch 1, Nov 19 2026: ASS
    started at 1:06:03 in an 18s clip, so nothing rendered). Karaoke \\k
    timings are relative within a line and are NOT shifted.

    Lines break on a word gap over `max_gap` seconds as well as on
    `max_words`: without the gap break, a line groups across long silences
    and lingers on screen with its later words highlighted early (Nov 26
    2026: a Thanksgiving line spanned a 14s silence, "Let" showing 14s
    before it was spoken).
    """
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {resx}
PlayResY: {resy}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Noto Sans,{fontsize},&H0000FFFF,&H00FFFFFF,&H90000000,&H90000000,-1,0,0,0,100,100,0,0,1,3,1,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    def ts(sec):
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    lines, cur = [], []
    for w in words:
        if cur and w[0] - cur[-1][1] > max_gap:
            lines.append(cur)
            cur = []
        cur.append(w)
        if len(cur) >= max_words:
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    events = []
    for li, line in enumerate(lines):
        raw_end = line[-1][1] - t0
        if raw_end <= 0:
            continue
        start, end = max(0.0, line[0][0] - t0), raw_end + 0.15
        # Never let a line overlap the next one: two events on screen at
        # once stack as two caption rows for ~0.15s (visible flicker).
        if li + 1 < len(lines):
            nxt = max(0.0, lines[li + 1][0][0] - t0)
            if nxt > start:
                end = min(end, nxt)
        # Drop events that start after a reasonable clip horizon; the
        # current path transcribes the cut so this is just a guard.
        if start > raw_end + 60:
            continue
        text = " ".join(
            f"{{\\k{max(1, int(round((e - s) * 100)))}}}{ass_escape(t)}"
            for s, e, t in line)
        events.append(f"Dialogue: 0,{ts(start)},{ts(end)},Cap,,0,0,0,,{text}")
    with open(out_path, "w") as f:
        f.write(header + "\n".join(events) + "\n")
    return len(events)


def ffprobe_json(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams",
                        "-show_entries", "format=duration", "-of", "json",
                        path], capture_output=True, text=True)
    return json.loads(r.stdout)


def run_ffmpeg(args):
    r = subprocess.run(["ffmpeg", "-y", "-v", "error"] + args,
                       capture_output=True, text=True)
    return r


def even(n):
    n = int(n)
    return n if n % 2 == 0 else n - 1


def punch_filter(width, height, hook_dur):
    """Punch-in at the bottom-left of the frame, scaled to input size.

    On 1280x720 this is the original crop=640:360:0:360, scaled back to
    full frame. On 1920x1080 it is 960x540 at (0, 540). Hook and main are
    the same size so concat works at any 16:9 (or other) input resolution.
    """
    width, height = even(width), even(height)
    cw, ch = even(width // 2), even(height // 2)
    cw, ch = max(2, cw), max(2, ch)
    x, y = 0, max(0, height - ch)
    return (
        f"[0:v]trim=start=0:end={hook_dur},setpts=PTS-STARTPTS,"
        f"crop={cw}:{ch}:{x}:{y},scale={width}:{height},setsar=1[hook];"
        f"[0:v]trim=start={hook_dur},setpts=PTS-STARTPTS,"
        f"scale={width}:{height},setsar=1[main];"
        f"[hook][main]concat=n=2:v=1:a=0[punched]"
    )


def video_graph(src_w, src_h, hook_dur, kind, ass_path=None):
    """Build a filter_complex graph ending in [vout]. kind is baseline|vertical."""
    if hook_dur and hook_dur > 0.05:
        head = punch_filter(src_w, src_h, hook_dur)
        src = "[punched]"
    else:
        head = f"[0:v]scale={even(src_w)}:{even(src_h)},setsar=1[punched]"
        src = "[punched]"
    if kind == "baseline":
        body = f"{src}scale={BASE_W}:{BASE_H},setsar=1[sized]"
        w, h = BASE_W, BASE_H
    else:
        body = (
            f"{src}split[a][b];"
            f"[a]scale={VERT_W}:{VERT_H},boxblur=20:2,crop={VERT_W}:{VERT_H},"
            f"eq=brightness=-0.3[bg];"
            f"[b]scale={VERT_W}:608[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[sized]"
        )
        # NOTE: the [a] scale above stretches 16:9 to 9:16, so ffmpeg sets
        # SAR to 256:81 to preserve the input DAR. Without setsar=1 here
        # the vertical file is 1080x1920 pixels that players display as
        # 16:9 landscape. (Caught Dec 8 on the Leonida clips; the smoke
        # test only checked width/height, so it slipped through.)
        w, h = VERT_W, VERT_H
    if ass_path:
        sub = lib.ffmpeg_subtitles_path(ass_path)
        tail = f"[sized]subtitles='{sub}',format=yuv420p[vout]"
    else:
        tail = "[sized]format=yuv420p[vout]"
    return ";".join([head, body, tail]), w, h


def render_variant(src, out_path, src_w, src_h, hook_dur, kind, ass_path=None):
    graph, w, h = video_graph(src_w, src_h, hook_dur, kind, ass_path)
    r = run_ffmpeg(["-i", src, "-filter_complex", graph,
                    "-map", "[vout]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart", out_path])
    return r, w, h


def read_frame_rgb(path, t, width, height):
    import numpy as np
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", path,
         "-frames:v", "1", "-s", f"{width}x{height}",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True)
    data = np.frombuffer(r.stdout, dtype=np.uint8)
    expected = width * height * 3
    if data.size < expected:
        return None
    return data[:expected].reshape(height, width, 3)


def caption_region(w, h):
    # Alignment 5 is centre-centre. Use a wide mid band.
    return (int(w * 0.12), int(h * 0.34), int(w * 0.88), int(h * 0.66))


def yellow_count(region):
    import numpy as np
    r, g, b = region[:, :, 0], region[:, :, 1], region[:, :, 2]
    return int(((r > 180) & (g > 180) & (b < 130)).sum())


def ocr_crop(frame, box):
    """OCR a crop with tesseract if it is on PATH, else None."""
    if not shutil.which("tesseract"):
        return None
    import numpy as np
    x0, y0, x1, y1 = box
    crop = frame[y0:y1, x0:x1]
    if crop.size == 0:
        return ""
    fd, png = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        # Write a tiny PNG via ffmpeg so we don't need Pillow.
        raw = crop.tobytes()
        ch, cw = crop.shape[0], crop.shape[1]
        wr = subprocess.run(
            ["ffmpeg", "-y", "-v", "error",
             "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", f"{cw}x{ch}", "-i", "-", png],
            input=raw, capture_output=True)
        if wr.returncode != 0:
            return None
        r = subprocess.run(
            ["tesseract", png, "stdout", "--psm", "6"],
            capture_output=True, text=True)
        if r.returncode != 0:
            return None
        return (r.stdout or "").strip()
    finally:
        if os.path.exists(png):
            os.remove(png)


def sample_word_times(words, duration, n=3):
    """Pick midpoints of words well inside the clip (skip the first 0.4s)."""
    mids = []
    for s, e, t in words:
        mid = (float(s) + float(e)) / 2.0
        if 0.4 <= mid <= max(0.4, duration - 0.15):
            mids.append((mid, t))
    if not mids:
        return []
    if len(mids) <= n:
        return mids
    # Evenly spaced across the available words.
    picks = []
    for i in range(n):
        idx = int(round(i * (len(mids) - 1) / (n - 1)))
        picks.append(mids[idx])
    return picks


def verify_captions(captioned, plain, words, width, height, duration):
    """Return (ok, note). ok is True only if captions are visibly present
    (and, when tesseract is available, not obviously the wrong words)."""
    import numpy as np
    samples = sample_word_times(words, duration)
    if not samples:
        return False, "no word timestamps to verify"
    box = caption_region(width, height)
    results = []
    ocr_used = False
    for t, expected in samples:
        cap = read_frame_rgb(captioned, t, width, height)
        bare = read_frame_rgb(plain, t, width, height)
        if cap is None or bare is None:
            results.append((False, f"t={t:.2f}s frame extract failed"))
            continue
        x0, y0, x1, y1 = box
        ca, cb = cap[y0:y1, x0:x1], bare[y0:y1, x0:x1]
        if ca.size == 0 or cb.size == 0:
            results.append((False, "empty caption region"))
            continue
        diff = float(np.mean(np.abs(ca.astype(np.int16) - cb.astype(np.int16))))
        extra_yellow = yellow_count(ca) - yellow_count(cb)
        present = (diff >= 8.0 and extra_yellow >= 30) or extra_yellow >= 80 or diff >= 14.0

        ocr_text = ocr_crop(cap, box)
        if ocr_text is not None:
            ocr_used = True
            want = re.sub(r"[^\w]+", "", expected).lower()
            got = re.sub(r"[^\w]+", "", ocr_text).lower()
            # Accept if the expected token appears, or (short words) a close crop.
            if want and want in got:
                results.append((True, f"t={t:.2f}s ocr ok ({expected!r})"))
                continue
            if present and want and len(want) >= 3 and want[:3] in got:
                results.append((True, f"t={t:.2f}s ocr partial ({expected!r})"))
                continue
            if present and not got:
                # OCR blank but pixels look like a caption: still a presence
                # pass, but not a text pass. Presence is enough to keep them
                # only if we couldn't read *anything*; if OCR read other text
                # that doesn't match, drop the captions.
                results.append((True, f"t={t:.2f}s pixels present, ocr empty"))
                continue
            if got and want and want not in got:
                results.append((False, f"t={t:.2f}s ocr mismatch want={expected!r} got={ocr_text!r}"))
                continue
        if present:
            results.append((True, f"t={t:.2f}s diff={diff:.1f} yellow=+{extra_yellow}"))
        else:
            results.append((False, f"t={t:.2f}s no caption pixels (diff={diff:.1f} yellow=+{extra_yellow})"))

    ok_n = sum(1 for ok, _ in results if ok)
    note = "; ".join(n for _, n in results)
    # Majority of sampled frames must show captions. Any clear OCR mismatch
    # (already counted as not ok) can fail the check.
    passed = ok_n >= max(1, (len(results) + 1) // 2)
    return passed, (("ocr+pixels: " if ocr_used else "pixels: ") + note)


def media_ok(path, w, h, src):
    info = ffprobe_json(path)
    v = [s for s in info.get("streams", []) if s["codec_type"] == "video"]
    a = [s for s in info.get("streams", []) if s["codec_type"] == "audio"]
    d_out = float(info["format"]["duration"])
    d_src = float(ffprobe_json(src)["format"]["duration"])
    return (v and int(v[0]["width"]) == w and int(v[0]["height"]) == h
            and a and abs(d_out - d_src) <= 1.0)


def process_clip(model, clip):
    name = os.path.splitext(clip)[0]
    src = os.path.join(INPUT_DIR, clip)
    ass_land = os.path.join(OUTPUT_DIR, name + "-land.ass")
    ass_vert = os.path.join(OUTPUT_DIR, name + "-vert.ass")
    out_base = os.path.join(OUTPUT_DIR, name + "-baseline.mp4")
    out_vert = os.path.join(OUTPUT_DIR, name + "-vertical.mp4")
    bare_base = os.path.join(OUTPUT_DIR, name + "-baseline-bare.mp4")
    bare_vert = os.path.join(OUTPUT_DIR, name + "-vertical-bare.mp4")
    print(f"\n=== {clip} ===", flush=True)

    words, full = transcribe(src, model)
    total, parts = score_clip(words, full)
    n1 = write_ass(words, ass_land, BASE_W, BASE_H, 64, t0=0.0)
    n2 = write_ass(words, ass_vert, VERT_W, VERT_H, 76, t0=0.0)
    print(f"score={total} words={len(words)} ass_events={n1}/{n2}", flush=True)

    src_w, src_h = lib.ffprobe_size(src)
    src_dur = lib.ffprobe_duration(src)
    hook = HOOK_DUR
    if src_dur <= hook + 0.2:
        hook = 0.0
        print(f"punch-in skipped (clip {src_dur:.2f}s <= hook {HOOK_DUR}s)",
              flush=True)
    else:
        print(f"punch-in {hook}s on {src_w}x{src_h}", flush=True)

    notes = []

    def render_pair(kind, ass, out_path, bare_path, w, h):
        # Always render a bare (no caption) copy first so a failed
        # verification can ship it instead of wrong captions.
        r_bare, _, _ = render_variant(src, bare_path, src_w, src_h, hook, kind, None)
        if r_bare.returncode != 0 or not os.path.exists(bare_path):
            print(f"{kind} reframe failed: {(r_bare.stderr or '')[-400:]}",
                  flush=True)
            return False, f"{kind} ffmpeg failed"
        if not words or n1 == 0:
            os.replace(bare_path, out_path)
            notes.append(f"{kind}: no words, shipped without captions")
            return media_ok(out_path, w, h, src), None
        r, _, _ = render_variant(src, out_path, src_w, src_h, hook, kind, ass)
        if r.returncode != 0 or not os.path.exists(out_path):
            print(f"{kind} caption burn failed: {(r.stderr or '')[-400:]}",
                  flush=True)
            os.replace(bare_path, out_path)
            notes.append(f"{kind} captions failed (reframe-only).")
            return media_ok(out_path, w, h, src), None
        ok, detail = verify_captions(out_path, bare_path, words, w, h, src_dur)
        print(f"{kind} caption check: ok={ok} {detail}", flush=True)
        if not ok:
            os.replace(bare_path, out_path)
            notes.append(f"{kind} captions failed verification (reframe-only). {detail}")
        else:
            try:
                os.remove(bare_path)
            except OSError:
                pass
        return media_ok(out_path, w, h, src), None

    ok_base, err = render_pair("baseline", ass_land, out_base, bare_base, BASE_W, BASE_H)
    if err:
        return dict(clip=clip, score=total, parts=parts, ok=False, note=err)
    ok_vert, err = render_pair("vertical", ass_vert, out_vert, bare_vert, VERT_W, VERT_H)
    if err:
        return dict(clip=clip, score=total, parts=parts, ok=False, note=err)

    print(f"verify: baseline={ok_base} vertical={ok_vert}", flush=True)
    return dict(clip=clip, score=total, parts=parts,
                baseline=os.path.basename(out_base),
                vertical=os.path.basename(out_vert),
                ok=(ok_base and ok_vert), note=" ".join(notes).strip())


def main(argv=None):
    global INPUT_DIR, OUTPUT_DIR, HOOK_DUR
    import argparse
    ap = argparse.ArgumentParser(
        description="Polish raw clips: transcribe, score, burn karaoke "
                    "captions, render 16:9 baseline + 9:16 vertical.")
    ap.add_argument("--input-dir", default=INPUT_DIR,
                    help="folder of raw .mp4 clips (default: %(default)s)")
    ap.add_argument("--output-dir", default=OUTPUT_DIR,
                    help="folder for -baseline/-vertical outputs "
                         "(default: %(default)s)")
    ap.add_argument("--model", default=MODEL_NAME,
                    help="faster-whisper model: tiny/base/small/medium. "
                         "Downloaded on first run. (default: %(default)s)")
    ap.add_argument("--hook-dur", type=float, default=HOOK_DUR,
                    help="facecam punch-in hook length in seconds "
                         "(default: %(default)s)")
    ap.add_argument("--skip-transcribe", action="store_true",
                    help=argparse.SUPPRESS)  # reserved; tests call helpers directly
    args = ap.parse_args(argv)
    INPUT_DIR, OUTPUT_DIR, HOOK_DUR = args.input_dir, args.output_dir, args.hook_dur
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    clips = sorted(f for f in os.listdir(INPUT_DIR) if f.endswith(".mp4"))

    import av as _av
    _orig_open = _av.open

    def _patched_open(*a, **k):
        k.pop("metadata_errors", None)
        return _orig_open(*a, **k)

    _av.open = _patched_open
    from faster_whisper import WhisperModel
    print(f"loading whisper {args.model}...", flush=True)
    model = WhisperModel(args.model, device="cpu", compute_type="int8")
    results = []
    for clip in clips:
        try:
            results.append(process_clip(model, clip))
        except Exception as e:
            print(f"ERROR on {clip}: {e}", flush=True)
            results.append(dict(clip=clip, score=0, parts={}, ok=False,
                                note=f"exception: {e}"))
    with open(os.path.join(OUTPUT_DIR, "results.json"), "w") as f:
        json.dump(results, f, indent=2)
    ranked = sorted(results, key=lambda r: r.get("score", 0), reverse=True)
    lines = ["# v3 Virality Scores (heuristic, whisper-transcript based)",
             "",
             "Formula: hook(first 3s: question/bold claim/laugh)=25 + "
             "laughter density=20 + debate keywords=20 + energy words=15 + "
             "shareability(questions+punchy lines)=20. Max 100.",
             ""]
    for i, r in enumerate(ranked, 1):
        p = r.get("parts", {})
        lines.append(f"## {i}. {r['clip']} — **{r.get('score', 0)}/100**")
        lines.append(
            f"hook {p.get('hook', 0)}/25 · laugh {p.get('laugh', 0)}/20 · "
            f"debate {p.get('debate', 0)}/20 · energy {p.get('energy', 0)}/15 · "
            f"share {p.get('share', 0)}/20 "
            f"({p.get('n_words', 0)} words, {p.get('n_laughs', 0)} laughs, "
            f"{p.get('n_debate', 0)} debate hits, "
            f"{p.get('n_questions', 0)} questions)")
        if r.get("note"):
            lines.append(f"_note: {r['note']}_")
        lines.append("")
    with open(os.path.join(OUTPUT_DIR, "scores.md"), "w") as f:
        f.write("\n".join(lines))
    print("\nDONE", flush=True)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
