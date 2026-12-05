# Equinox Clipper

Turn a full stream VOD into captioned vertical clips, ready to post.

This is the pipeline I built for my own Kick streams (GTA 6) and now use
for my clipping agency: download the VOD, transcribe it in chunks, mine
the transcript for the moments where something is actually being said,
screen them, cut 25–35 second clips, and burn in word-by-word karaoke
captions — landscape baseline plus a 9:16 vertical reframe.

No Opus Clip, no cloud service, no monthly fee. Python + ffmpeg, running
on your own machine.

## The pipeline

```
VOD
 ├─ 1. dl_frags.py            Kick HLS .ts fragments -> vod.mp4
 ├─ 2. transcribe_chunks.py   VOD -> transcript.jsonl (30-min chunks, resumable)
 ├─ 3. slur_screen.py         flag slur hits + exclusion zones (+-30s)
 ├─ 4. mine_density.py        speech-density windows (banter / rants / debate)
 │   mine_moments.py          debate / laughs / questions / rants, by segment
 │   rms_peaks.py             loudest seconds (cross-check only)
 │   analyze.py               loudest moments -> moments_raw.json
 ├─ 5. cut_clips.py           cut clips around the mined moments
 └─ 6. polish.py              transcribe each cut, score it, burn karaoke
                              captions, render -baseline.mp4 (16:9) and
                              -vertical.mp4 (9:16, blurred-fill reframe)
    textclips.py              quick text-only transcript of candidate clips,
                              for judging which moments are worth cutting
```

## Requirements

- Python 3.10+
- **ffmpeg** with libass (the `subtitles` filter burns the captions in).
  Check with `ffmpeg -filters | grep subtitles`. On Ubuntu/Debian:
  `sudo apt install ffmpeg`. On macOS: `brew install ffmpeg`.
- Python packages: `pip install -r requirements.txt`
  (`faster-whisper`, `numpy`, `av`)
- `curl` (for `dl_frags.py`)
- `yt-dlp` (optional, for VODs from platforms other than Kick)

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

Kick's HLS defeats yt-dlp two ways: the extractor 404s on direct
`kick.com/.../videos/<id>` URLs, and its Python HTTP stack chokes
reading the media playlist. ffmpeg on the master URL also dies partway
on flaky HLS/TLS. The working method is the fragment download:

```bash
# The base URL is the media playlist URL minus /playlist.m3u8.
# Find it in the VOD page HTML or the API `source` field.
python3 dl_frags.py "https://stream.kick.com/.../media/hls/720p30" --out frags

# Concatenate in PLAYLIST order (not alphabetical), then remux:
grep '\.ts$' frags/playlist.m3u8 | sed "s|^|file 'frags/|; s|$|'|" > concat.txt
ffmpeg -f concat -safe 0 -i concat.txt -c copy vod.mp4
```

Downloads are resumable — re-run and existing fragments are skipped.

### 2. Transcribe in chunks

```bash
python3 transcribe_chunks.py vod.mp4 --model small
# -> vod_transcript.jsonl  (one JSON object per segment, with word timestamps)
```

Transcribe in ~30-minute chunks (the default): a full 3h+ VOD
transcribed in one go gets OOM-killed on a small machine. Already
finished chunks are skipped if you re-run.

### 3. Screen, then mine the moments

```bash
# Slur screen first — review the hits in context before cutting.
python3 slur_screen.py vod_transcript.jsonl
# -> prints hits + EXCLUSION ZONES (+-30s around each hit)

# Speech density: dense continuous talk = lobby / banter / rants.
python3 mine_density.py vod_transcript.jsonl

# Same transcript, other lenses:
python3 mine_moments.py vod_transcript.jsonl   # debate, laughs, questions, rants
python3 rms_peaks.py vod.mp4                   # loudest seconds
python3 analyze.py vod.mp4                     # -> moments_raw.json
```

### 4. Cut

```bash
# Around the analyzed peaks:
python3 cut_clips.py vod.mp4 --moments moments_raw.json --outdir clips

# Or cut by hand from the mined windows (ffmpeg, -ss before -i for speed):
ffmpeg -ss 3720 -i vod.mp4 -t 32 -c:v libx264 -crf 20 -c:a aac clips/clip-01.mp4
```

### 5. Polish: captions + renders

```bash
python3 polish.py --input-dir clips --output-dir polished --model small
# -> polished/<name>-baseline.mp4   1280x720, 2.5s facecam punch-in hook
# -> polished/<name>-vertical.mp4   1080x1920 blurred-fill reframe
# -> polished/scores.md             virality scores, ranked
```

Each clip is transcribed again from the cut itself, scored on a
hook/laugh/debate/energy/share heuristic, and rendered with bold
yellow centered karaoke captions burned in. If the caption burn
fails, the clip still renders reframe-only and the failure is noted
in the output — never silently.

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
  Extract a frame mid-clip and look at it. A truncated mp4 makes
  ffprobe return no streams — that is a failure, not a pass.
- **Base-model captions are not proof.** `small` (or better) for
  anything you publish; Whisper mis-hears, and wrong captions are
  worse than no captions. The polish step falls back to reframe-only
  rather than burn wrong ones.
- **RMS peaks find combat noise, not personality.** The loudest
  moments in a ranked stream are teamfights. For funny / banter /
  debate clips, mine speech density instead — dense continuous talk
  is lobby, rants, and arguments; sparse talk is combat callouts.
- **Screen transcripts for slurs before cutting.** `slur_screen.py`
  exists because one candidate had to be excluded this way. It is a
  screen, not a verdict — read the flagged lines in context.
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

## License

MIT — see `LICENSE`. Built by Luis Contreras (Equinox) for his own
streams; now the pipeline behind his clipping agency.
