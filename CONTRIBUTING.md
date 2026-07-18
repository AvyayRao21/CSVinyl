# Contributing

Thanks for your interest! This is a small personal project, but issues and
pull requests are welcome.

## Ground rules

- **Read [DISCLAIMER.md](DISCLAIMER.md) first.** Contributions that aim to
  enable mass piracy, defeat DRM, or evade platform enforcement will not be
  accepted.
- **Never commit binaries or music.** `yt-dlp.exe`, `ffmpeg*.exe`, MP3s,
  personal playlist CSVs, `download_log.json`, and `report.csv` are all
  gitignored — keep it that way.
- **Bot safety is non-negotiable.** Downloads are strictly sequential with
  randomized cooldowns. PRs that parallelize YouTube requests or strip the
  cooldowns will be rejected — they get users' IPs flagged.

## Development notes

- Python 3.10+, one dependency (`pip install -r requirements.txt`).
- Test with `sample/sample playlist.csv` (6 tracks covering: plain hits, a
  multi-artist track with parentheses, and an original + acoustic version
  pair). Never test with a huge playlist.
- Useful during development: `--dry-run` (no downloads), `--limit N`,
  `--no-update`, and `--redo "Track Name"`.
- Matching philosophy: the duration check (±5 s vs the CSV) is the primary
  correctness gate; title scoring is a *preference*, never an exclusion; the
  "- Topic" channel suffix must never be trusted as a ranking signal (karaoke
  labels have it too).
- Keep `CHANGELOG.md` and the README flags table in sync with any CLI change.
