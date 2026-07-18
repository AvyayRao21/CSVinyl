# CSVinyl

**CSV in → your own record crate out.** Turn a Spotify playlist (exported as
CSV) into a folder of properly tagged, high-quality MP3s — album art,
metadata, and play order included — ready to drag and drop onto any MP3
player. Your music, owned locally: vinyl for the digital age.

Built for the digital-minimalism crowd: people moving music off their phones
and subscriptions onto dedicated MP3 players they actually own.

> **Read [DISCLAIMER.md](DISCLAIMER.md) before using this tool.** You are
> responsible for how you use it and for complying with the laws and terms of
> service that apply to you.

## What it does

1. You export a playlist from Spotify as a CSV using
   [Exportify](https://exportify.net/) (free, no install).
2. This tool reads the CSV and, for each song, finds the official **art
   track** on YouTube — the auto-generated upload with clean audio that starts
   at 00:00, no intros, no ads baked in — using the track's title, artist, and
   duration to verify it found the right recording.
3. It downloads the best available audio, converts it to high-quality MP3,
   embeds the square album art, and tags the file from **your CSV's metadata**
   (title, artists, album, year, genre, track number) — so your player shows
   exactly what Spotify showed.
4. Everything lands in a `downloaded music/` folder next to your CSV, along
   with a `.m3u8` playlist file preserving your original playlist order.

## Features

- **Smart matching** — duration verification against the CSV (±5 s), a
  red-flag filter that rejects remixes/covers/karaoke/sped-up versions (while
  still downloading them when your playlist *actually contains* them), title
  scoring, and artist-channel preference. A fallback ladder handles songs the
  primary search can't find, and every result is graded high/low confidence.
- **Dry run** — match all songs and write the report *without downloading
  anything*, so you can review every decision first. Matches are remembered
  and reused by the real run.
- **Manual overrides** — for the rare song the search gets wrong, put the
  YouTube link you want in `overrides.csv`; it beats everything else.
- **Fully resumable** — progress is tracked per track in `download_log.json`.
  Interrupt anytime; rerunning skips everything already done. Failed tracks
  retry on the next run, or use `--retry-failed` / `--redo "Song Name"`.
- **Report** — `report.csv` lists every track's outcome, confidence, method,
  durations, and video ID for easy spot-checking.
- **Bot-safe by design** — strictly sequential downloads with randomized
  cooldowns and automatic long backoff on rate limiting. A big playlist takes
  hours on purpose; that's what keeps your IP out of trouble.
- **MP3-player-friendly output** — ID3v2.3 tags (what old/cheap players read
  best), square-cropped embedded art, Windows-safe filenames, `.m3u8` playlist
  in original order, optional `--number-files` to bake play order into
  filenames.

## Requirements

- **Windows** (currently; the script invokes `yt-dlp.exe` / `ffmpeg.exe`)
- **Python 3.10+** — [python.org](https://www.python.org/downloads/), check
  "Add Python to PATH" during install
- **mutagen** — `pip install -r requirements.txt`
- **yt-dlp** — download `yt-dlp.exe` from the official
  [yt-dlp GitHub page](https://github.com/yt-dlp/yt-dlp) (direct .exe link
  under "Recommended downloads") into this project's folder
- **FFmpeg** — download a full Windows build (e.g. from
  [gyan.dev](https://www.gyan.dev/ffmpeg/builds/)) and copy `ffmpeg.exe` and
  `ffprobe.exe` into this project's folder

The binaries are **not** included in this repository — you download them from
their official sources, and they sit next to `music_downloader.py`.

## The GUI

Double-click **`Start GUI.bat`** (or run `py web_gui.py`). It starts a local
server and opens the page at `http://127.0.0.1:8765`. **The page only works
while that console window stays open** — closing it stops the tool (finished
downloads are always safe).

The GUI is a local web page (nothing leaves your machine) with the whole workflow
made clickable: pick your CSV (Browse&hellip; opens a native file dialog), see
every track's status/confidence/method live in a table, start a dry run or
real run, stop safely after the current track, and per row: open the matched
YouTube video to check it, **redo** a track, or **override** it with a
YouTube link you choose. A single-song form (iTunes lookup + confirm) is
built in. The GUI drives the exact same engine and manifest as the CLI — you
can switch between them freely, and bot-safety (strictly sequential, random
cooldowns) is enforced server-side no matter what the browser asks for.

## Usage (CLI)

Export your playlist with [Exportify](https://exportify.net/), then:

```
py music_downloader.py "path\to\my playlist.csv"
```

That's it for small playlists. **For big playlists, the recommended
workflow:**

```
# 1. Match everything, download nothing (takes a while; interruptible):
py music_downloader.py "my playlist.csv" --dry-run

# 2. Open report.csv -- spot-check the low-confidence rows. For any wrong
#    match, add a line to overrides.csv (see below), then re-check with:
py music_downloader.py "my playlist.csv" --dry-run --redo "That One Song"

# 3. The real run (overnight for 1000+ songs; interruptible, resumes):
py music_downloader.py "my playlist.csv"
```

### Single-song mode (no CSV needed)

Added a few songs to your life after the big download? Skip the whole
Spotify → Exportify → CSV loop:

```
py music_downloader.py --song "As It Was" --artist "Harry Styles" --out "path\to\downloaded music"
```

Metadata (album, genre, year, track number — and the duration used to verify
the match) comes from a free iTunes Search API lookup; the tool shows you
what it found and waits for Enter before downloading (skip with `-y`). Point
`--out` at your existing library folder and the song joins the same
manifest — resume, `--redo`, and `overrides.csv` all work. If iTunes doesn't
know the song, it falls back to your title/artist plus whatever metadata
YouTube provides, and tells you the match couldn't be duration-verified.

### All options

| Flag | What it does |
| --- | --- |
| `--song "Title" --artist "Name"` | Single-song mode (see above); `--out DIR` picks the destination, `-y` / `--yes` skips the confirmation prompt |
| `--dry-run` | Search and match every track, download nothing; matches are saved and reused by the next real run |
| `--limit N` | Only process the first N tracks |
| `--force` | Reprocess even tracks marked done |
| `--retry-failed` | Process only tracks whose last attempt failed |
| `--retry-low` | Process only failed and low-confidence tracks (low-confidence files are redownloaded) |
| `--redo "Track Name"` | Reset one track and reprocess it (repeatable) |
| `--number-files` | Name files `0001 - Song.mp3` (playlist position) to force play order on any player — decide **before** the big run |
| `--retag-only` | Re-apply CSV metadata to already-downloaded files; no network |
| `--no-update` | Skip the yt-dlp self-update check |

### overrides.csv

Create `overrides.csv` next to your playlist CSV when you want to hand-pick
the YouTube video for specific songs:

```csv
Track Name,Artist Name(s),YouTube URL or ID
Some Buried Song,Some Artist,https://www.youtube.com/watch?v=XXXXXXXXXXX
```

Overrides beat every automatic decision. If a song was already downloaded
from a different video, rerunning replaces it with your choice.

### Files the tool creates (next to your CSV)

| File | Purpose |
| --- | --- |
| `downloaded music/` | Your MP3s + the `.m3u8` playlist file |
| `download_log.json` | Per-track progress manifest — powers resume; safe to delete only if you want to start over |
| `report.csv` | Human-readable outcome of every track — read this after each run |

## How matching works (short version)

The primary search targets YouTube **art tracks** via the description phrase
`"Provided to YouTube by"` plus the quoted song title and artist. Candidates
must land within ±5 seconds of the CSV's duration; titles containing words
like *remix, cover, live, karaoke, sped, slowed* that are **not** in your
CSV's title are rejected (so "Song (Remix)" in your playlist still downloads
the remix, but "Song" never accidentally gets one); channels named after the
artist are preferred; the plainest matching title wins. If nothing clean is
found, a fallback ladder (broader search, then closest duration) kicks in,
and anything that used it is marked **low confidence** in the report for you
to spot-check.

## Sleep, crashes, and power cuts (long-run survival)

- Progress is saved to `download_log.json` **after every single track**, and a
  song is only marked done after it is fully converted and tagged. A crash or
  power cut can only ever cost you the one track in flight — rerun (or press
  Start again) and it picks up exactly where it died.
- While a run is active the tool **holds Windows awake** automatically (the
  display may still turn off; the download keeps going). Exception: closing a
  laptop lid usually forces sleep anyway — leave it open, or change the lid
  action in Windows power settings for the night.
- If the PC does sleep mid-run, nothing is lost: on wake the current track's
  download usually retries and continues; at worst that one track fails and
  is retried on the next run.
- Practical tip for the big run: keep the machine plugged in, and put your
  playlist CSV (and therefore the `downloaded music/` folder) somewhere
  **outside OneDrive/Dropbox** — cloud sync fighting to upload 10+ GB of MP3s
  mid-download slows everything and can eat your storage quota.

## Troubleshooting

- **Downloads suddenly failing / weird errors** — YouTube changed something.
  The tool self-updates yt-dlp at the start of each run; make sure you didn't
  pass `--no-update`. If it persists, check the yt-dlp releases page.
- **A song matched the wrong video** — add the right link to `overrides.csv`
  and rerun (or `--redo "Song Name"`).
- **HTTP 429 / rate limited** — the tool backs off for several minutes
  automatically. If it keeps happening, stop for a few hours. Do not try to
  parallelize this tool; it is sequential on purpose.
- **Player shows wrong order** — copy the `.m3u8` file to the player along
  with the music, or redownload with `--number-files`.

## Acknowledgements

- [yt-dlp](https://github.com/yt-dlp/yt-dlp) — the download engine
- [FFmpeg](https://ffmpeg.org/) — audio conversion and art embedding
- [Exportify](https://exportify.net/) — Spotify playlist → CSV
- [mutagen](https://mutagen.readthedocs.io/) — ID3 tagging

## License

[PolyForm Noncommercial 1.0.0](LICENSE) — free for personal and any other
noncommercial use: use it, study it, modify it, share it. **Commercial use,
including selling copies or derivatives, is not permitted.** See
[DISCLAIMER.md](DISCLAIMER.md) for usage terms.
