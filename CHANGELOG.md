# Changelog

All notable changes to this project. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); versions are informal until
the first public release.

## [1.5.0] — 2026-07-18

### Changed
- The project has a name: **CSVinyl** (CSV in → your own record crate out).
  Applied across README, GUI, launcher, and script headers.
- License changed from MIT to **PolyForm Noncommercial 1.0.0**: personal and
  noncommercial use, modification, and sharing remain free; commercial use
  and selling copies are not permitted.
- Disclaimer expanded: purpose statement, explicit intended/prohibited use,
  jurisdictional notes, indemnification, and a takedown-request contact.

## [1.4.1] — 2026-07-16

### Added
- Keep-awake guard: any run (CLI or GUI) now holds Windows awake via
  `SetThreadExecutionState` until it finishes, so multi-hour downloads
  survive the sleep timer. Display may still turn off; released on any exit.
- `Start GUI.bat` — double-click launcher for the web GUI.

## [1.4.0] — 2026-07-15

### Added
- **Web GUI** (`py web_gui.py`, stdlib only): local page at 127.0.0.1:8765
  with live track table (status/confidence/method badges, duration check,
  open-on-YouTube links), start/stop (stop finishes the current track),
  dry-run/retry/retag toggles, per-row redo and override (writes
  `overrides.csv`), native file-picker Browse, single-song form with iTunes
  confirm, live log, progress chips. Same engine and manifest as the CLI;
  strictly-sequential bot safety enforced server-side.

### Changed
- Engine refactor: the per-track pipeline moved from `main()` into
  `process_tracks()` with an event-callback interface (`track` / `msg` /
  `cooldown` / `status`) shared by CLI and GUI, plus interruptible cooldown
  sleeps for clean stop requests. CLI output is unchanged.

## [1.3.0] — 2026-07-15

### Added
- **Single-song mode**: `--song "Title" --artist "Name"` downloads one song
  with no CSV. Metadata (album, genre, year, track number, and the duration
  used for match verification) comes from a free iTunes Search API lookup,
  shown for confirmation before downloading (`-y` skips). `--out DIR` targets
  an existing library folder, sharing its manifest/resume/overrides. Falls
  back gracefully (user-provided title/artist + YouTube metadata) when iTunes
  doesn't know the song. Single-song runs never overwrite a library's
  `report.csv` / `.m3u8`.

## [1.2.0] — 2026-07-15

### Added
- `--dry-run`: match every track and write the report without downloading;
  matches are saved and reused by the next real run (which then skips
  searching entirely).
- `overrides.csv`: hand-pick the YouTube video for specific tracks; beats all
  automatic matching. Changing an override replaces an already-downloaded file.
- `--retry-failed` / `--retry-low`: reprocess only failed (or failed +
  low-confidence) tracks.
- `--redo "Track Name"`: reset and reprocess a single track (repeatable).
- `--retag-only`: re-apply CSV metadata to downloaded files without network.
- `--number-files`: `0001 - Song.mp3` naming to force playlist order on
  players that ignore playlist files.
- `.m3u8` playlist written after every run, preserving CSV (playlist) order.
- Genre tag (TCON) from Exportify's `Artist Genres` column.
- Preflight: yt-dlp self-update check (skippable with `--no-update`) and
  free-disk-space warning.
- End-of-run method summary (art_track / manual_override / … counts).

### Fixed
- **Critical:** candidate ranking previously preferred channels whose name
  ends in " - Topic". In flat search results, real artist topic channels
  display *without* that suffix while karaoke/knockoff label channels keep
  it, so the rule favored exactly the wrong uploads (e.g. a karaoke "vocal
  version" with a coincidentally matching duration). Ranking now prefers
  channels **named after the song's artist** and never trusts the "- Topic"
  suffix.

## [1.1.0] — 2026-07-13

### Added
- Red-flag title filter: candidates whose titles contain words like *remix,
  cover, live, karaoke, sped, slowed* that are absent from the CSV title are
  rejected from clean matching (kept only as a last resort, marked low
  confidence). Songs whose CSV title itself contains such words are
  unaffected.
- Title-word scoring: among duration-verified candidates, prefer the one
  missing the fewest CSV-title words, then the fewest extra words — correctly
  separates playlists containing both an original and its remix/acoustic
  version.

## [1.0.0] — 2026-07-13

### Added
- Initial CLI: Exportify CSV parsing (header-based), YouTube art-track search
  (`"Provided to YouTube by"` + title + artist), best-audio MP3 download via
  yt-dlp + FFmpeg, square-cropped embedded album art, ID3v2.3 tags written
  from the CSV (source of truth), duration verification (±5 s) with fallback
  search ladder, per-track resume manifest (`download_log.json`), end-of-run
  `report.csv`, strictly sequential downloads with randomized cooldowns and
  HTTP 429 backoff.
