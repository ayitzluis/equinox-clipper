#!/usr/bin/env python3
"""Opus Clip-style polish v2 — matches user's baseline TikTok format.

Per clip:
  <name>-baseline.mp4 : 1280x720 landscape, 2.5s facecam punch-in hook,
                        bold YELLOW centered karaoke captions burned in.
  <name>-vertical.mp4 : 1080x1920 blurred-fill reframe, same yellow captions.
Also: virality scores -> scores.md (ranked).
"""
import os, re, subprocess, json

# Paths and model are configurable: CLI flags win, then environment
# variables, then these defaults. Nothing here points at a real machine.
INPUT_DIR = os.environ.get("CLIPPER_INPUT_DIR", "clips-in")
OUTPUT_DIR = os.environ.get("CLIPPER_OUTPUT_DIR", "clips-out")
MODEL_NAME = os.environ.get("CLIPPER_MODEL", "small")
HOOK_DUR = float(os.environ.get("CLIPPER_HOOK_DUR", "2.5"))  # punch-in seconds

LAUGH = {"haha", "hahaha", "lol", "lmao", "lmfao", "hehe", "[laughter]",
         "(laughter)", "ha"}
DEBATE = {"matter", "lives", "maga", "division", "equal", "politics",
          "political", "agree", "disagree", "wrong", "right", "opinion",
          "believe", "racist", "equality", "protest"}
ENERGY = {"oh", "wow", "damn", "shit", "bro", "yeah", "lets", "let's", "go",
          "way", "insane", "crazy", "ayy", "ooh", "sheesh"}
BOLD = {"best", "never", "always", "nobody", "everybody", "everyone", "all",
        "insane", "crazy", "wild", "literally"}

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
    before it was spoken)."""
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
        h = int(sec // 3600); m = int((sec % 3600) // 60); s = sec % 60
        return f"{h}:{m:02d}:{s:05.2f}"
    lines, cur = [], []
    for w in words:
        if cur and w[0] - cur[-1][1] > max_gap:
            lines.append(cur)
            cur = []
        cur.append(w)
        if len(cur) >= max_words:
            lines.append(cur); cur = []
    if cur:
        lines.append(cur)
    events = []
    for line in lines:
        # clip-relative: subtract the VOD offset; drop lines that end
        # before the clip starts (checked before the +0.15 tail), clamp
        # starts at 0.
        raw_end = line[-1][1] - t0
        if raw_end <= 0:
            continue
        start, end = max(0.0, line[0][0] - t0), raw_end + 0.15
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

def punch_filter(hook_dur=HOOK_DUR):
    """Punch-in filter snippet (video only; audio passed through untouched)."""
    return (f"[0:v]trim=start=0:end={hook_dur},setpts=PTS-STARTPTS,"
            f"crop=640:360:0:360,scale=1280:720[hook];"
            f"[0:v]trim=start={hook_dur},setpts=PTS-STARTPTS[main];"
            f"[hook][main]concat=n=2:v=1:a=0[punched]")

def process_clip(model, clip):
    name = os.path.splitext(clip)[0]
    src = os.path.join(INPUT_DIR, clip)
    ass_land = os.path.join(OUTPUT_DIR, name + "-land.ass")
    ass_vert = os.path.join(OUTPUT_DIR, name + "-vert.ass")
    out_base = os.path.join(OUTPUT_DIR, name + "-baseline.mp4")
    out_vert = os.path.join(OUTPUT_DIR, name + "-vertical.mp4")
    print(f"\n=== {clip} ===", flush=True)

    words, full = transcribe(src, model)
    total, parts = score_clip(words, full)
    # words were transcribed from the cut itself: already clip-relative.
    n1 = write_ass(words, ass_land, 1280, 720, 64, t0=0.0)
    n2 = write_ass(words, ass_vert, 1080, 1920, 76, t0=0.0)
    print(f"score={total} words={len(words)} ass_events={n1}/{n2}", flush=True)

    caption_ok_base, caption_ok_vert = True, True

    # ---- baseline: landscape 1280x720, punch-in hook, yellow captions ----
    vf_base = (punch_filter() + f";[punched]subtitles='{ass_land}',format=yuv420p[vout]")
    r = run_ffmpeg(["-i", src, "-filter_complex", vf_base,
                    "-map", "[vout]", "-map", "0:a",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart", out_base])
    if r.returncode != 0 or not os.path.exists(out_base):
        print(f"baseline caption burn failed: {r.stderr[-400:]}", flush=True)
        vf_fb = punch_filter() + ";[punched]format=yuv420p[vout]"
        r2 = run_ffmpeg(["-i", src, "-filter_complex", vf_fb,
                         "-map", "[vout]", "-map", "0:a",
                         "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                         "-c:a", "aac", "-b:a", "128k",
                         "-movflags", "+faststart", out_base])
        caption_ok_base = False
        if r2.returncode != 0:
            return dict(clip=clip, score=total, parts=parts, ok=False,
                        note="baseline ffmpeg failed")

    # ---- vertical: punch-in, blurred-fill reframe, yellow captions ----
    vf_vert = (punch_filter() +
               f";[punched]split[a][b];"
               f"[a]scale=1080:1920,boxblur=20:2,crop=1080:1920,"
               f"eq=brightness=-0.3[bg];"
               f"[b]scale=1080:608[fg];"
               f"[bg][fg]overlay=(W-w)/2:(H-h)/2,"
               f"subtitles='{ass_vert}',format=yuv420p[vout]")
    r = run_ffmpeg(["-i", src, "-filter_complex", vf_vert,
                    "-map", "[vout]", "-map", "0:a",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart", out_vert])
    if r.returncode != 0 or not os.path.exists(out_vert):
        print(f"vertical caption burn failed: {r.stderr[-400:]}", flush=True)
        vf_fv = (punch_filter() +
                 f";[punched]split[a][b];"
                 f"[a]scale=1080:1920,boxblur=20:2,crop=1080:1920,"
                 f"eq=brightness=-0.3[bg];"
                 f"[b]scale=1080:608[fg];"
                 f"[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[vout]")
        r2 = run_ffmpeg(["-i", src, "-filter_complex", vf_fv,
                         "-map", "[vout]", "-map", "0:a",
                         "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                         "-c:a", "aac", "-b:a", "128k",
                         "-movflags", "+faststart", out_vert])
        caption_ok_vert = False
        if r2.returncode != 0:
            return dict(clip=clip, score=total, parts=parts, ok=False,
                        note="vertical ffmpeg failed")

    # ---- verify ----
    def check(path, w, h):
        info = ffprobe_json(path)
        v = [s for s in info["streams"] if s["codec_type"] == "video"]
        a = [s for s in info["streams"] if s["codec_type"] == "audio"]
        sub = [s for s in info["streams"] if s["codec_type"] == "subtitle"]
        d_out = float(info["format"]["duration"])
        d_src = float(ffprobe_json(src)["format"]["duration"])
        return (v and v[0]["width"] == w and v[0]["height"] == h
                and a and not sub and abs(d_out - d_src) <= 1.0)
    ok_base = check(out_base, 1280, 720)
    ok_vert = check(out_vert, 1080, 1920)
    print(f"verify: baseline={ok_base} vertical={ok_vert}", flush=True)
    note = ""
    if not caption_ok_base:
        note += "baseline captions failed (reframe-only). "
    if not caption_ok_vert:
        note += "vertical captions failed (reframe-only)."
    return dict(clip=clip, score=total, parts=parts,
                baseline=os.path.basename(out_base),
                vertical=os.path.basename(out_vert),
                ok=(ok_base and ok_vert), note=note.strip())

def main():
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
    args = ap.parse_args()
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
        lines.append(f"## {i}. {r['clip']} — **{r.get('score',0)}/100**")
        lines.append(
            f"hook {p.get('hook',0)}/25 · laugh {p.get('laugh',0)}/20 · "
            f"debate {p.get('debate',0)}/20 · energy {p.get('energy',0)}/15 · "
            f"share {p.get('share',0)}/20 "
            f"({p.get('n_words',0)} words, {p.get('n_laughs',0)} laughs, "
            f"{p.get('n_debate',0)} debate hits, "
            f"{p.get('n_questions',0)} questions)")
        if r.get("note"):
            lines.append(f"_note: {r['note']}_")
        lines.append("")
    with open(os.path.join(OUTPUT_DIR, "scores.md"), "w") as f:
        f.write("\n".join(lines))
    print("\nDONE", flush=True)

if __name__ == "__main__":
    main()
