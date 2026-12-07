# Equinox Clipper

Turn a full stream VOD into captioned vertical clips, ready to post.

This is the pipeline I built for my own Kick streams (GTA 6) and now use
for my clipping agency: download the VOD, transcribe it in chunks, mine
the transcript for the moments where something is actually being said,
screen them, cut ~20 second clips, and burn in word-by-word karaoke
captions — landscape baseline plus a 9:16 vertical reframe.

No Opus Clip, no cloud service, no monthly fee. Python + ffmpeg, running
on your own machine.

## The pipeline

```
VOD
 ├─ 1. dl_frags.py            Kick VOD link or HLS .ts fragments -> vod.mp4
 ├─ 2. transcribe_chunks.py   VOD -> transcript.jsonl (30-min chunks, resumable)
 ├─ 3. slur_screen.py         flag slur hits + exclusion zones (+-30s)
 ├─ 4. score.py               speech density + audio (+ chat if you have it)
 │                            -> moments.json
 │   mine_density.py          speech-only lens (optional)
 │   mine_moments.py          debate / laughs / questions / rants, by segment
 │   rms_peaks.py             loudest seconds (cross-check only)
 │   analyze.py               loudness-only moments_raw.json (fallback)
 ├─ 5. cut_clips.py           cut ~20s clips around the scored moments,
 │                            snapped to word boundaries, skipping slur zones
 └─ 6. polish.py              transcribe each cut, score it, burn karaoke
                              captions, render -baseline.mp4 (16:9) and
                              -vertical.mp4 (9:16, blurred-fill reframe)
    textclips.py              quick text-only transcript of candidate clips,
                              for judging which moments are worth cutting
```

`score.py` and `cut_clips.py` both require `--rights own` or
`--rights permission`. They will not run without it.

## Requirements

- Python 3.10+
- **ffmpeg** with libass (the `subtitles` filter burns the captions in).
  Check with `ffmpeg -filters | grep subtitles`. On Ubuntu/Debian:
  `sudo apt install ffmpeg`. On macOS: `brew install ffmpeg`.
- Python packages: `pip install -r requirements.txt`
  (`faster-whisper`, `numpy`, `av`)
- `curl` (for `dl_frags.py`)
- `yt-dlp` (optional, used by `dl_frags.py` when resolving a Kick VOD page
  URL if the public API does not return a playlist)

## Install

```bash
git clone https://github.com/ayitzluis/equinox-clipper.git
cd equinox-clipper
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

The Whisper model is a faster-whisper model name (`tiny`, `base`,
`small`, `medium`, `large-v3`). It downloads on first run. Default
everywhere is `small` — accurate enough for captions without the memory
risk. Override per command with `--model`, or for every script at once:

```bash
cp .env.example .env   # then edit it; CLI flags always win
export CLIPPER_MODEL=small
```

## Usage

### 1. Get the VOD

Pass a normal Kick VOD link. `dl_frags.py` resolves it to a media
playlist, downloads the fragments (resumable), concatenates them in
playlist order, and remuxes to mp4:

```bash
python3 dl_frags.py "https://kick.com/channel/videos/<id>" --mp4 vod.mp4 --out frags
```

If resolution fails, pass the media playlist base URL the way the
older workflow did (the playlist URL minus `/playlist.m3u8`, from the
VOD page HTML or the API `source` field):

```bash
python3 dl_frags.py "https://stream.kick.com/.../media/hls/720p30" --out frags --mp4 vod.mp4
```

Re-run the same command to resume a partial download. Use `--no-remux`
if you only want the fragments.

### 2. Transcribe in chunks

```bash
python3 transcribe_chunks.py vod.mp4 --model small
# -> vod_transcript.jsonl  (one JSON object per segment, with word timestamps)
```

Transcribe in ~30-minute chunks (the default): a full 3h+ VOD
transcribed in one go gets OOM-killed on a small machine. Chunks
overlap by 2 seconds so a word on the boundary is not lost; duplicates
are dropped. A chunk is only marked done after it has been fully
written, so a crash mid-chunk does not skip the rest of that chunk on
the next run.

### 3. Screen, then score the moments

```bash
# Slur screen first — review the hits in context before cutting.
# Writes exclusion_zones.json for the cutter.
python3 slur_screen.py vod_transcript.jsonl
# -> prints hits + EXCLUSION ZONES (+-30s around each hit)

# Unified scorer: speech density plus audio. Requires --rights.
python3 score.py vod.mp4 --transcript vod_transcript.jsonl --rights own
# -> moments.json

# Optional: if you have a chat dump with timestamps in seconds:
python3 score.py vod.mp4 --transcript vod_transcript.jsonl --rights own --chat chat.jsonl

# Same transcript, other lenses:
python3 mine_density.py vod_transcript.jsonl          # speech-only windows
python3 mine_moments.py vod_transcript.jsonl          # debate, laughs, questions, rants
python3 rms_peaks.py vod.mp4                          # loudest seconds (cross-check)
python3 analyze.py vod.mp4                            # loudness-only moments_raw.json
```

`--rights` must be `own` (you own the VOD) or `permission` (the owner
gave you permission to clip). There is no default.

To force the old loudness ranking, pass `--loudness` to `score.py` or
to `cut_clips.py`.

### 4. Cut

```bash
python3 cut_clips.py vod.mp4 --rights own \
    --transcript vod_transcript.jsonl \
    --moments moments.json \
    --zones exclusion_zones.json \
    --outdir clips
```

Defaults: 20-second target (18-22s band), 2-second pre-roll, hard cap at
22 seconds (under 25). Candidates shorter than 15 seconds are skipped. Cuts snap to word boundaries from the transcript so they
do not start or end mid-word. A candidate that overlaps a slur
exclusion zone is skipped unless you pass `--allow-slur-zones` after
reviewing the hit in context.

Loudness fallback:

```bash
python3 cut_clips.py vod.mp4 --rights own --loudness --outdir clips
```

### 5. Polish: captions + renders

```bash
python3 polish.py --input-dir clips --output-dir polished --model small
# -> polished/<name>-baseline.mp4   1280x720, facecam punch-in hook
# -> polished/<name>-vertical.mp4   1080x1920 blurred-fill reframe
# -> polished/scores.md             virality scores, ranked
```

Each clip is transcribed again from the cut itself, scored on a
hook/laugh/debate/energy/share heuristic, and rendered with bold
yellow centered karaoke captions burned in. The punch-in crop is
scaled from the input resolution, so 720p and 1080p sources both
work. Captions are then checked on rendered frames at word times. If
tesseract is on PATH the text is read back; otherwise the caption
region is compared to an uncaptioned render. A failed check ships the
reframe-only file — never a clip with wrong captions.

Judge raw candidates before polishing with a fast text-only pass:

```bash
python3 textclips.py 'clips/*.mp4' --model small
```

## Honest notes

These are the lessons the pipeline was built on. They are the point.

- **Captions are clip-relative.** The ASS writer takes the clip's VOD
  start as `t0` and subtracts it from every event. Forget that and
  libass silently renders nothing — the events sit past the end of a
  30-second clip. This burned a full batch once; the code comments say
  so, and `write_ass` documents it.
- **Lines split on word gaps over 2.0 seconds.** Without the gap break,
  a caption line can span a 10–14 second silence and linger on screen
  with its later words highlighted early. `write_ass(..., max_gap=2.0)`.
- **Verify captions on rendered frames, never just the ASS text.**
  `polish.py` extracts frames at word timestamps and checks that
  captions are actually present. If they are not, or tesseract reads
  back the wrong words, the clip is shipped without captions. Wrong
  captions are worse than no captions.
- **Base-model captions are not proof.** `small` (or better) for
  anything you publish; Whisper mis-hears, and wrong captions are
  worse than no captions. The polish step falls back to reframe-only
  rather than burn wrong ones.
- **RMS peaks find combat noise, not personality.** The loudest
  moments in a ranked stream are teamfights. For funny / banter /
  debate clips, score speech density instead — dense continuous talk
  is lobby, rants, and arguments; sparse talk is combat callouts.
  `score.py` is the default path; loudness is a fallback.
- **Screen transcripts for slurs before cutting, and enforce the
  zones.** `slur_screen.py` exists because one candidate had to be
  excluded this way. It is a screen, not a verdict — read the flagged
  lines in context. `cut_clips.py` skips overlapping candidates unless
  you pass `--allow-slur-zones`.
- **Nothing gets clipped without ownership or permission.**
  `--rights own` or `--rights permission` is required on every
  `score.py` and `cut_clips.py` run.
- **Zoom/pan math is fiddly.** If you build slideshows with
  `zoompan`, use `d=1` with `z='1+0.0009*on'` and `-framerate 30`
  inputs; `d=105` silently sticks on the first frame.

## Config

| Setting | Flag | Env var | Default |
|---|---|---|---|
| Whisper model | `--model` | `CLIPPER_MODEL` | `small` |
| Polish input dir | `--input-dir` | `CLIPPER_INPUT_DIR` | `clips-in` |
| Polish output dir | `--output-dir` | `CLIPPER_OUTPUT_DIR` | `clips-out` |
| Punch-in hook (s) | `--hook-dur` | `CLIPPER_HOOK_DUR` | `2.5` |
| Transcribe chunk (s) | `--chunk-sec` | — | `1800` |
| Transcribe overlap (s) | `--overlap` | — | `2` |
| Score / cut rights | `--rights` | — | required: `own` or `permission` |
| Score window (s) | `--window` | — | `20` |
| Moments file | `--out` / `--moments` | — | `moments.json` |
| Clip length (s) | `--clip-len` | — | `20` |
| Clip length cap (s) | `--max-clip-len` | — | `22` (must stay under 25) |
| Min clip length (s) | `--min-clip-len` | — | `15` (0 keeps any length) |
| Pre-roll (s) | `--pre-roll` | — | `2` |
| Max clips per VOD | `--max-clips` | — | `8` |
| Slur-zone pad (s) | `--pad` | — | `30` |
| Prefer Kick quality | `--quality` | — | `720p30` |

## License

MIT — see `LICENSE`. Built by Luis Contreras (Equinox) for his own
streams; now the pipeline behind his clipping agency.
