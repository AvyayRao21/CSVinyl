#!/usr/bin/env python3
"""
CSVinyl -- CSV playlist -> MP3 downloader.

Point it at an Exportify CSV; it finds each song's YouTube "art track"
(the ad-free auto-generated topic-channel upload), downloads the best
audio as MP3 with square-cropped embedded album art, and tags every file
from the CSV metadata (the CSV is the source of truth).

Usage:
    py music_downloader.py "path\\to\\playlist.csv" [--limit N] [--force]

Output goes to a "downloaded music" folder next to the CSV.
Progress is tracked in download_log.json next to the CSV (safe to
interrupt and rerun -- finished songs are skipped). A report.csv is
written at the end listing every track's outcome and confidence.
"""

import argparse
import csv
import json
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
YTDLP = ROOT / "yt-dlp.exe"
FFPROBE = ROOT / "ffprobe.exe"

DURATION_TOL_S = 5.0          # max |downloaded - CSV| duration before we distrust a result
SEARCH_RESULTS = 5            # candidates fetched per search (one request via --flat-playlist)
COOLDOWN_RANGE = (4.0, 12.0)  # random sleep between songs (bot safety -- do not lower)
INTRA_SLEEP = (1.0, 3.0)      # random sleep between requests for the same song

MANIFEST_NAME = "download_log.json"
REPORT_NAME = "report.csv"
OUT_DIR_NAME = "downloaded music"

# Header-name candidates (lowercased) for locating CSV columns. Exportify has
# shipped a few header variants over the years; match generously.
COLUMN_CANDIDATES = {
    "title": ["track name", "song name", "name", "title"],
    "artist": ["artist name(s)", "artist name", "artist names", "artists", "artist"],
    "album": ["album name", "album"],
    "albumartist": ["album artist name(s)", "album artist name", "album artist"],
    "date": ["album release date", "release date", "date"],
    "duration_ms": ["track duration (ms)", "duration (ms)", "duration_ms", "duration"],
    "tracknumber": ["track number"],
    "discnumber": ["disc number"],
    "uri": ["track uri", "spotify uri", "uri"],
    "genre": ["artist genres", "genres", "genre"],
}


def log(msg=""):
    print(msg, flush=True)


def run_tool(args, timeout=600):
    """Run a subprocess with list args (never a shell string)."""
    return subprocess.run(
        [str(a) for a in args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def run_ytdlp(args, timeout=600):
    """Run yt-dlp; on an HTTP 429 (rate limit) cool down for minutes and retry once."""
    p = run_tool(args, timeout)
    combined = (p.stdout or "") + (p.stderr or "")
    if p.returncode != 0 and ("HTTP Error 429" in combined or "Too Many Requests" in combined):
        wait = random.uniform(300, 480)
        log(f"      !! YouTube rate limit (429). Cooling down {wait / 60:.1f} min before retrying...")
        time.sleep(wait)
        p = run_tool(args, timeout)
    return p


def sanitize_filename(name):
    """Make a CSV track name safe as a Windows filename."""
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = re.sub(r"\s+", " ", name).strip().strip(". ")
    if not name:
        name = "untitled"
    if name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL",
                                      *(f"COM{i}" for i in range(1, 10)),
                                      *(f"LPT{i}" for i in range(1, 10))}:
        name = "_" + name
    return name[:150]


def clean_query_term(s):
    """Strip characters that would break the quoted YouTube search phrase."""
    return s.replace('"', "").strip()


# ---------------------------------------------------------------- CSV parsing

def find_columns(header):
    lowered = [h.strip().lower() for h in header]
    cols = {}
    for key, names in COLUMN_CANDIDATES.items():
        for name in names:
            if name in lowered:
                cols[key] = lowered.index(name)
                break
    return cols


def parse_csv(csv_path):
    """Return a list of track dicts from an Exportify-style CSV."""
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(f) if any(cell.strip() for cell in r)]
    if not rows:
        sys.exit("CSV is empty.")

    header, data = rows[0], rows[1:]
    cols = find_columns(header)

    if "title" not in cols or "artist" not in cols:
        log("WARNING: could not recognize 'Track Name' / 'Artist Name(s)' headers.")
        log(f"         Headers found: {header}")
        log("         Falling back to columns 1 and 2 (song, artist). Verify the output!")
        cols = {"title": 0, "artist": 1}
        # If row 0 doesn't look like data, keep treating it as a header.
        data = rows[1:] if not rows[0][0].strip().lower().startswith("spotify:") else rows

    def cell(row, key):
        i = cols.get(key)
        return row[i].strip() if i is not None and i < len(row) else ""

    tracks = []
    for row in data:
        title, artist = cell(row, "title"), cell(row, "artist")
        if not title:
            continue
        dur_s = None
        raw = cell(row, "duration_ms")
        if raw:
            try:
                dur_s = float(raw) / 1000.0
            except ValueError:
                pass
        raw_genre = cell(row, "genre")
        tracks.append({
            "title": title,
            "artist": artist,                      # full comma-separated list, used for tags
            "first_artist": artist.split(",")[0].strip(),  # used for the search query
            "album": cell(row, "album"),
            "albumartist": cell(row, "albumartist"),
            "date": cell(row, "date"),
            "tracknumber": cell(row, "tracknumber"),
            "discnumber": cell(row, "discnumber"),
            "genre": raw_genre.split(",")[0].strip().title() if raw_genre else "",
            "duration_s": dur_s,
            "key": (cell(row, "uri") or f"{title}::{artist}").lower(),
        })
    return tracks


def assign_filenames(tracks, numbered=False):
    """Deterministic, collision-free output names (stable across resumed runs).

    numbered=True prefixes the playlist position ("0001 - Song.mp3") so any
    player -- even ones that ignore .m3u8 playlists -- plays in playlist order.
    Toggling it between runs changes every filename, so pick it BEFORE a big run.
    """
    used = set()
    for idx, t in enumerate(tracks, 1):
        title = f"{idx:04d} - {t['title']}" if numbered else t["title"]
        base = sanitize_filename(title)
        if base.lower() in used:
            base = sanitize_filename(f"{title} ({t['first_artist']})")
        n = 2
        while base.lower() in used:
            base = sanitize_filename(f"{title} ({t['first_artist']}) {n}")
            n += 1
        used.add(base.lower())
        t["filename"] = base


# ------------------------------------------------------- single-song metadata

def itunes_lookup(title, artist):
    """Fetch metadata for one song from the free iTunes Search API (no key).

    This replaces the CSV as the metadata source in single-song mode. The
    duration it returns is what lets the matcher keep its +-5 s verification
    gate. Returns a dict of CSV-equivalent fields, or None if not found."""
    query = urllib.parse.urlencode({
        "term": f"{title} {artist}", "media": "music", "entity": "song",
        "limit": 10,
    })
    req = urllib.request.Request(
        f"https://itunes.apple.com/search?{query}",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            results = json.loads(resp.read().decode("utf-8")).get("results", [])
    except Exception as e:
        log(f"      iTunes lookup failed ({e}) -- continuing without it")
        return None
    if not results:
        return None
    qt, qa = _tokens(title), _tokens(artist)

    def score(r):
        tt = _tokens(r.get("trackName", ""))
        at = _tokens(r.get("artistName", ""))
        return (len(qa & at), -len(qt - tt), -len(tt - qt))

    best = max(results, key=score)
    ms = best.get("trackTimeMillis")
    return {
        "title": best.get("trackName") or title,
        "artist": best.get("artistName") or artist,
        "album": best.get("collectionName", ""),
        "albumartist": best.get("collectionArtistName") or best.get("artistName", ""),
        "date": (best.get("releaseDate") or "")[:10],
        "genre": best.get("primaryGenreName", ""),
        "tracknumber": str(best.get("trackNumber") or ""),
        "discnumber": str(best.get("discNumber") or ""),
        "duration_s": ms / 1000.0 if ms else None,
    }


def make_single_track(title, artist, info=None):
    """The track dict parse_csv() would have produced, from iTunes metadata
    (info) or, failing that, the bare title/artist. Shared by CLI and GUI."""
    t = info or {"title": title, "artist": artist, "album": "", "albumartist": "",
                 "date": "", "genre": "", "tracknumber": "", "discnumber": "",
                 "duration_s": None}
    t["first_artist"] = t["artist"].split(",")[0].strip()
    t["key"] = f"{t['title']}::{t['artist']}".lower()
    return t


def build_single_track(args):
    """Make the same track dict parse_csv() would produce, from --song/--artist
    plus an iTunes metadata lookup (with graceful degradation)."""
    title, artist = args.song.strip(), args.artist.strip()
    info = itunes_lookup(title, artist)
    if info:
        mins, secs = (divmod(int(info["duration_s"]), 60)
                      if info["duration_s"] else (0, 0))
        log("Found on iTunes:")
        log(f"  {info['title']} -- {info['artist']}")
        log(f"  album: {info['album'] or '?'} | genre: {info['genre'] or '?'} | "
            f"released: {info['date'] or '?'} | length: {mins}:{secs:02d}")
        if not args.yes:
            try:
                input("Press Enter to accept this match (Ctrl+C to cancel)... ")
            except (KeyboardInterrupt, EOFError):
                sys.exit("\nCancelled.")
    else:
        log("Not found on iTunes -- using your title/artist as-is. Album/genre "
            "will come from YouTube's own metadata where available, and the "
            "match can't be duration-verified (check it yourself afterward).")
    return make_single_track(title, artist, info)


# ------------------------------------------------------------ manual overrides

def extract_video_id(s):
    """Accept a full YouTube URL (watch/youtu.be/shorts/embed) or a bare 11-char ID."""
    s = s.strip()
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    return None


def parse_overrides(dirpath):
    """Optional overrides.csv next to the playlist CSV: the user's manual fix
    for songs the search can't find. Columns: Track Name, Artist Name(s)
    (optional), and YouTube URL or ID. Track URI also accepted as the matcher.
    Overrides are checked BEFORE any searching and win over everything."""
    path = dirpath / "overrides.csv"
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(f) if any(cell.strip() for cell in r)]
    if len(rows) < 2:
        return {}
    header = [h.strip().lower() for h in rows[0]]

    def col(names):
        return next((header.index(n) for n in names if n in header), None)

    ti = col(["track name", "song name", "title"])
    ai = col(["artist name(s)", "artist name", "artists", "artist"])
    ui = col(["track uri", "spotify uri", "uri"])
    vi = col(["youtube url or id", "youtube url", "youtube", "url", "link",
              "video id", "video", "id"])
    if vi is None or (ti is None and ui is None):
        log("WARNING: overrides.csv headers not recognized -- file ignored. Need "
            "'Track Name' (and optionally 'Artist Name(s)' / 'Track URI') plus "
            "'YouTube URL or ID'.")
        return {}

    overrides = {}
    for row in rows[1:]:
        def cell(i):
            return row[i].strip() if i is not None and i < len(row) else ""
        vid = extract_video_id(cell(vi))
        if not vid:
            if cell(vi):
                log(f"WARNING: overrides.csv row for '{cell(ti)}' has an "
                    f"unrecognizable YouTube URL/ID -- ignored.")
            continue
        if cell(ui):
            overrides[cell(ui).lower()] = vid
        if cell(ti):
            overrides[f"{cell(ti)}::{cell(ai)}".lower()] = vid
    return overrides


def override_for(t, overrides):
    """Look up a track's override by URI key, title+artist, or bare title."""
    for k in (t["key"],
              f"{t['title']}::{t['artist']}".lower(),
              f"{t['title']}::{t['first_artist']}".lower(),
              f"{t['title']}::".lower()):
        if k in overrides:
            return overrides[k]
    return None


# ------------------------------------------------------------- YouTube search

def search(query):
    """One flat-playlist search request -> list of candidate dicts."""
    p = run_ytdlp([
        YTDLP, f"ytsearch{SEARCH_RESULTS}:{query}",
        "--flat-playlist", "--no-warnings", "--sleep-requests", "1.25",
        "--print", "%(id)s\t%(title)s\t%(duration)s\t%(channel)s",
    ], timeout=180)
    cands = []
    for line in (p.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 4 or not parts[0].strip():
            continue
        try:
            dur = float(parts[2])
        except ValueError:
            dur = None
        cands.append({"id": parts[0], "title": parts[1], "duration": dur,
                      "channel": parts[3]})
    return cands


# Words that mark a candidate as NOT the original recording -- unless the CSV
# title itself contains them (e.g. a song officially titled "... (Remix)").
# Duration alone can't catch these: official remixes are often released with
# "Provided to YouTube by" descriptions and near-identical run times.
RED_FLAG_WORDS = {
    "remix", "cover", "live", "karaoke", "instrumental", "acoustic",
    "sped", "slowed", "reverb", "nightcore", "8d", "mashup", "medley",
    "acapella", "remake", "parody", "reaction", "loop", "extended",
}


def _tokens(s):
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def red_flags(candidate_title, csv_title):
    """Red-flag words in the candidate title that the CSV title doesn't have."""
    return RED_FLAG_WORDS & (_tokens(candidate_title) - _tokens(csv_title))


def channel_matches_artist(channel, csv_artists):
    """True if the channel is (one of) the song's artists. In --flat-playlist
    results a real artist topic channel shows as just the artist name (the
    " - Topic" suffix is often stripped), while karaoke/knockoff label channels
    ("Party Tyme - Topic") keep theirs -- so the ARTIST NAME is the trustworthy
    signal, never the "- Topic" suffix itself."""
    ch = channel.strip().lower()
    if ch.endswith(" - topic"):
        ch = ch[: -len(" - topic")].strip()
    return ch in {a.strip().lower() for a in csv_artists.split(",") if a.strip()}


def pick(cands, target_s, csv_title, csv_artists):
    """Split candidates into best clean pick and best flagged pick.

    Returns (clean, flagged): `clean` is the best candidate within duration
    tolerance whose title has no red-flag words; `flagged` is the best
    duration-matching candidate that only survives with a flagged title
    (kept as a last resort). Either may be None.
    """
    for c in cands:
        c["flags"] = red_flags(c["title"], csv_title)
        # CSV-title words the candidate lacks: separates versions of the same
        # song (e.g. "... - 2017 Acoustic" vs the original). A PREFERENCE only,
        # never an exclusion -- a lone candidate still wins with missing words.
        c["missing"] = len(_tokens(csv_title) - _tokens(c["title"]))
        c["extra"] = len(_tokens(c["title"]) - _tokens(csv_title))
        c["artist_ch"] = channel_matches_artist(c["channel"], csv_artists)
    if target_s is None:
        # No duration to verify against -- trust search order, avoid flags.
        clean = next((c for c in cands if not c["flags"]), None)
        return clean, (cands[0] if cands and clean is None else None)
    within = [c for c in cands
              if c["duration"] is not None and abs(c["duration"] - target_s) <= DURATION_TOL_S]
    # best title-word match wins, then channels named after the artist (real
    # art tracks; NEVER trust a "- Topic" suffix -- karaoke labels have those
    # too), then plainest title (fewest extra words -- canonical version, and
    # skips "Artist - Song [Official Video]"-style uploads), then closest
    # duration
    within.sort(key=lambda c: (c["missing"],
                               0 if c["artist_ch"] else 1,
                               c["extra"],
                               abs(c["duration"] - target_s)))
    clean = next((c for c in within if not c["flags"]), None)
    flagged = next((c for c in within if c["flags"]), None)
    return clean, flagged


def resolve_track(t):
    """Fallback ladder. Returns (candidate|None, method, confidence)."""
    title_q = clean_query_term(t["title"])
    artist_q = clean_query_term(t["first_artist"])

    art_query = f'"provided to youtube by" "{title_q}" "{artist_q}"'
    cands1 = search(art_query)
    clean, flagged = pick(cands1, t["duration_s"], t["title"], t["artist"])
    if clean and t["duration_s"] is not None:
        return clean, "art_track", "high"
    if clean:
        return clean, "art_track (no CSV duration to verify)", "low"

    time.sleep(random.uniform(*INTRA_SLEEP))
    cands2 = search(f'"{title_q}" "{artist_q}" "official audio"')
    clean2, flagged2 = pick(cands2, t["duration_s"], t["title"], t["artist"])
    if clean2:
        return clean2, "official_audio", "low"

    # Nothing clean anywhere: fall back to a duration-matching but
    # title-flagged candidate (e.g. only a remix was found).
    last_resort = flagged or flagged2
    if last_resort:
        words = ", ".join(sorted(last_resort["flags"]))
        return last_resort, f"duration_match_flagged_title ({words})", "low"

    everything = [c for c in cands1 + cands2 if c["duration"] is not None]
    if everything and t["duration_s"] is not None:
        everything.sort(key=lambda c: (1 if c["flags"] else 0,
                                       abs(c["duration"] - t["duration_s"])))
        return everything[0], "closest_duration", "low"
    if cands1 or cands2:
        return (cands1 or cands2)[0], "first_result", "low"
    return None, "no_results", None


# ---------------------------------------------------------- download & tagging

def download(video_id, out_base):
    """Download one video as MP3 with embedded square-cropped cover art."""
    template = str(out_base).replace("%", "%%") + ".%(ext)s"
    p = run_ytdlp([
        YTDLP, f"https://www.youtube.com/watch?v={video_id}",
        "-f", "bestaudio", "-x", "--audio-format", "mp3", "--audio-quality", "0",
        "--embed-thumbnail", "--embed-metadata",
        # art-track thumbnails are 16:9 letterboxed; crop the centered square
        "--ppa", "EmbedThumbnail+ffmpeg_o:-c:v mjpeg -qmin 1 -q:v 1 -vf crop=ih:ih",
        "--ffmpeg-location", ROOT,
        "-o", template,
        "--no-playlist", "--no-warnings", "--force-overwrites", "--retries", "3",
        "--sleep-requests", "1.25",
    ], timeout=900)
    mp3 = Path(str(out_base) + ".mp3")
    ok = p.returncode == 0 and mp3.exists()
    err = ""
    if not ok:
        err = (p.stderr or p.stdout or "yt-dlp failed").strip().splitlines()[-1:]
        err = err[0] if err else "yt-dlp failed"
    return ok, mp3, err


def probe_duration(path):
    p = run_tool([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                  "-of", "default=noprint_wrappers=1:nokey=1", path], timeout=60)
    try:
        return float(p.stdout.strip())
    except (ValueError, AttributeError):
        return None


def retag(mp3_path, t):
    """Overwrite ID3 tags from the CSV row. ID3v2.3 for old-player compatibility."""
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3, ID3NoHeaderError
    try:
        tags = EasyID3(str(mp3_path))
    except ID3NoHeaderError:
        ID3().save(str(mp3_path))
        tags = EasyID3(str(mp3_path))
    mapping = {
        "title": t["title"], "artist": t["artist"], "album": t["album"],
        "albumartist": t["albumartist"], "date": t["date"],
        "tracknumber": t["tracknumber"], "discnumber": t["discnumber"],
        "genre": t["genre"],
    }
    for key, value in mapping.items():
        if value:
            tags[key] = value
    tags.save(v2_version=3)


# -------------------------------------------------------------------- manifest

def load_manifest(path):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log(f"WARNING: {path.name} is corrupt; starting a fresh manifest.")
    return {}


def save_manifest(path, manifest):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def write_report(path, tracks, manifest):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Track", "Artist", "Status", "Confidence", "Method",
                    "CSV Duration (s)", "Downloaded (s)", "Video ID", "File", "Note"])
        for t in tracks:
            e = manifest.get(t["key"], {})
            w.writerow([
                t["title"], t["artist"], e.get("status", "not attempted"),
                e.get("confidence", ""), e.get("method", ""),
                f"{t['duration_s']:.0f}" if t["duration_s"] else "",
                f"{e['actual_s']:.0f}" if e.get("actual_s") else "",
                e.get("video_id", ""), e.get("file", ""), e.get("note", ""),
            ])


def write_m3u(out_dir, csv_path, tracks, manifest):
    """Playlist file in CSV (= Spotify playlist) order, for players that keep
    files sorted some other way. Relative filenames, UTF-8 .m3u8."""
    lines = ["#EXTM3U"]
    for t in tracks:
        e = manifest.get(t["key"], {})
        if e.get("status") != "done":
            continue
        fname = e.get("file") or (t["filename"] + ".mp3")
        if not (out_dir / fname).exists():
            continue
        dur = int(e.get("actual_s") or t["duration_s"] or -1)
        lines.append(f"#EXTINF:{dur},{t['first_artist']} - {t['title']}")
        lines.append(fname)
    m3u_path = out_dir / (csv_path.stem + ".m3u8")
    m3u_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return m3u_path


def preflight(args, tracks, manifest, out_dir, notify=log):
    """yt-dlp self-update (a stale yt-dlp is the #1 future failure mode) and a
    disk-space sanity check before long runs."""
    if not args.no_update and not args.retag_only:
        p = run_tool([YTDLP, "-U"], timeout=180)
        text = (p.stdout or "").strip() or (p.stderr or "").strip()
        if text:
            notify(f"yt-dlp update check: {text.splitlines()[-1]}")
    if args.dry_run or args.retag_only:
        return
    pending = [t for t in tracks if manifest.get(t["key"], {}).get("status") != "done"]
    need = len(pending) * 7 * 2 ** 20  # ~7 MB per track
    free = shutil.disk_usage(out_dir).free
    if free < need:
        notify(f"WARNING: ~{need / 2**30:.1f} GiB needed for {len(pending)} pending tracks "
               f"but only {free / 2**30:.1f} GiB free on the output drive. Downloads may "
               f"fail; free space and rerun -- the manifest resumes where it stopped.")


# ---------------------------------------------------------------- core engine

def _keep_awake(enable):
    """Stop Windows from sleeping while a run is active (the display may still
    turn off -- only system sleep is held off). Cleared when the run ends or
    the process dies; a closed laptop lid still overrides this."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if enable else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass  # never let a power-management nicety break a run


def _pause(seconds, stop_event=None):
    """Sleep that a GUI stop request can cut short."""
    end = time.time() + seconds
    while time.time() < end:
        if stop_event is not None and stop_event.is_set():
            return
        time.sleep(min(0.5, max(0.0, end - time.time())))


def process_tracks(tracks, manifest, manifest_path, out_dir, overrides, opts,
                   emit, stop_event=None, stats=None):
    """The per-track pipeline, shared by the CLI and the web GUI.

    opts needs: dry_run, force, retry_failed, retry_low, retag_only, redo.
    emit(kind, **data) receives "track" / "msg" / "cooldown" / "status" events
    ("status" mirrors what was just written to the manifest, for live UIs).
    stop_event (threading.Event) halts between tracks -- never mid-download.
    Pass stats={} in so partial counts survive a KeyboardInterrupt.

    Holds Windows awake for the duration (multi-hour runs must survive the
    sleep timer), releasing on ANY exit."""
    _keep_awake(True)
    try:
        return _process_tracks(tracks, manifest, manifest_path, out_dir,
                               overrides, opts, emit, stop_event, stats)
    finally:
        _keep_awake(False)


def _process_tracks(tracks, manifest, manifest_path, out_dir, overrides, opts,
                    emit, stop_event, stats):
    if stats is None:
        stats = {}
    for k in ("done", "failed", "skipped", "low_conf", "resolved", "retagged"):
        stats.setdefault(k, 0)
    redo_names = {n.strip().lower() for n in opts.redo}
    seen_keys = set()
    total = len(tracks)

    for i, t in enumerate(tracks, 1):
        if stop_event is not None and stop_event.is_set():
            emit("msg", text="stop requested -- halting (all progress is saved)")
            break
        emit("track", index=i, total=total, title=t["title"], artist=t["artist"])
        if t["key"] in seen_keys:
            emit("msg", text="duplicate row in CSV, skipped")
            continue
        seen_keys.add(t["key"])

        entry = manifest.get(t["key"]) or {}
        mp3_path = out_dir / (t["filename"] + ".mp3")

        if t["title"].strip().lower() in redo_names:
            manifest.pop(t["key"], None)
            mp3_path.unlink(missing_ok=True)
            entry = {}
            emit("msg", text="--redo: previous result cleared")

        is_done = entry.get("status") == "done" and mp3_path.exists()
        ov = override_for(t, overrides)

        if opts.retag_only:
            if is_done:
                try:
                    retag(mp3_path, t)
                    stats["retagged"] += 1
                    emit("msg", text="retagged from CSV")
                except Exception as e:
                    emit("msg", text=f"retag FAILED: {e}")
            else:
                emit("msg", text="not downloaded yet, nothing to retag")
            continue

        if opts.retry_failed or opts.retry_low:
            is_failed = entry.get("status") == "failed"
            is_low = is_done and entry.get("confidence") == "low"
            if not (is_failed or (opts.retry_low and is_low)):
                stats["skipped"] += 1
                emit("msg", text="skipped (retry mode)")
                continue
            if is_low:
                manifest.pop(t["key"], None)
                mp3_path.unlink(missing_ok=True)
                entry, is_done = {}, False
                emit("msg", text="low confidence: cleared for redownload")

        if opts.dry_run and entry.get("status") == "resolved" and not opts.force:
            stats["skipped"] += 1
            emit("msg", text="already matched, skipped")
            continue

        if is_done and not opts.force:
            if ov and ov != entry.get("video_id"):
                if opts.dry_run:
                    stats["skipped"] += 1
                    emit("msg", text="override differs from downloaded version -- "
                                     "the next real run will redownload it")
                    continue
                manifest.pop(t["key"], None)
                mp3_path.unlink(missing_ok=True)
                entry = {}
                emit("msg", text="override differs from downloaded version -- redoing")
            else:
                stats["skipped"] += 1
                emit("msg", text="already downloaded, skipped")
                continue

        # ---- resolve: override > saved dry-run match > search ladder
        made_requests = False
        if ov:
            cand = {"id": ov, "title": "(manual override)", "duration": None,
                    "channel": ""}
            method, confidence = "manual_override", "high"
            emit("msg", text=f"manual override -> video {ov}")
        elif entry.get("status") == "resolved" and entry.get("video_id") \
                and not opts.force:
            cand = {"id": entry["video_id"],
                    "title": entry.get("match_title", ""),
                    "duration": entry.get("match_duration"), "channel": ""}
            method = entry.get("method", "art_track")
            confidence = entry.get("confidence", "high")
            emit("msg", text=f"using saved dry-run match: "
                             f"{cand['title'] or cand['id']} ({method}, "
                             f"{confidence} confidence)")
        else:
            made_requests = True
            cand, method, confidence = resolve_track(t)
            if cand is None:
                stats["failed"] += 1
                manifest[t["key"]] = {"status": "failed", "method": method,
                                      "note": "no search results",
                                      "title": t["title"], "artist": t["artist"]}
                save_manifest(manifest_path, manifest)
                emit("status", key=t["key"], status="failed", method=method,
                     note="no search results")
                emit("msg", text="FAILED: no search results")
                if i < total:
                    pause = random.uniform(*COOLDOWN_RANGE)
                    emit("cooldown", seconds=pause)
                    _pause(pause, stop_event)
                continue
            emit("msg", text=f"match: {cand['title']} | {cand['channel']} | "
                             f"{cand['duration'] or '?'}s ({method}, "
                             f"{confidence} confidence)")

        if opts.dry_run:
            stats["resolved"] += 1
            if confidence == "low":
                stats["low_conf"] += 1
            manifest[t["key"]] = {
                "status": "resolved", "confidence": confidence, "method": method,
                "video_id": cand["id"], "match_title": cand.get("title", ""),
                "match_duration": cand.get("duration"),
                "note": f"dry-run match: {cand.get('title', '')}".strip(),
                "title": t["title"], "artist": t["artist"],
            }
            save_manifest(manifest_path, manifest)
            emit("status", key=t["key"], status="resolved", confidence=confidence,
                 method=method, video_id=cand["id"],
                 note=manifest[t["key"]]["note"])
            emit("msg", text="match saved (dry run, nothing downloaded)")
        else:
            if made_requests:
                _pause(random.uniform(*INTRA_SLEEP), stop_event)
            ok, mp3, err = download(cand["id"], out_dir / t["filename"])
            made_requests = True
            if not ok:
                stats["failed"] += 1
                manifest[t["key"]] = {"status": "failed", "method": method,
                                      "video_id": cand["id"], "note": err,
                                      "title": t["title"], "artist": t["artist"]}
                save_manifest(manifest_path, manifest)
                emit("status", key=t["key"], status="failed", method=method,
                     video_id=cand["id"], note=err)
                emit("msg", text=f"FAILED: {err}")
                if i < total:
                    pause = random.uniform(*COOLDOWN_RANGE)
                    emit("cooldown", seconds=pause)
                    _pause(pause, stop_event)
                continue

            actual = probe_duration(mp3)
            note = ""
            if actual is not None and t["duration_s"] is not None \
                    and abs(actual - t["duration_s"]) > DURATION_TOL_S:
                if method == "manual_override":
                    # the user chose this video deliberately; note, don't downgrade
                    note = (f"manual override; duration {actual:.0f}s vs "
                            f"CSV {t['duration_s']:.0f}s")
                else:
                    confidence = "low"
                    note = (f"downloaded duration {actual:.0f}s differs from "
                            f"CSV {t['duration_s']:.0f}s")

            try:
                retag(mp3, t)
            except Exception as e:  # tagging failure shouldn't lose the download
                note = (note + "; " if note else "") + f"tagging failed: {e}"

            manifest[t["key"]] = {
                "status": "done", "confidence": confidence, "method": method,
                "video_id": cand["id"], "file": mp3.name, "actual_s": actual,
                "note": note, "title": t["title"], "artist": t["artist"],
                "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            save_manifest(manifest_path, manifest)
            emit("status", key=t["key"], status="done", confidence=confidence,
                 method=method, video_id=cand["id"], file=mp3.name,
                 actual_s=actual, note=note)
            stats["done"] += 1
            if confidence == "low":
                stats["low_conf"] += 1
            emit("msg", text=f"saved: {mp3.name} ({actual:.0f}s)"
                             + (f" [check: {note}]" if note else ""))

        if made_requests and i < total:
            pause = random.uniform(*COOLDOWN_RANGE)
            emit("cooldown", seconds=pause)
            _pause(pause, stop_event)
    return stats


def cli_emit(kind, **d):
    """Render engine events as the CLI's console output."""
    if kind == "track":
        log(f"[{d['index']}/{d['total']}] {d['title']} - {d['artist']}")
    elif kind == "msg":
        log("      " + d["text"])
    elif kind == "cooldown":
        log(f"      cooldown {d['seconds']:.1f}s")
    # "status" events are for live UIs; the CLI's msg lines already cover them


# ------------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(
        description="Download a CSV playlist -- or a single song -- as tagged MP3s.")
    ap.add_argument("csv_path", nargs="?", default=None,
                    help="Exportify CSV file (omit when using --song)")
    ap.add_argument("--song", metavar="TITLE",
                    help="single-song mode: song title (requires --artist, no CSV; "
                         "metadata comes from a free iTunes lookup)")
    ap.add_argument("--artist", metavar="NAME",
                    help="single-song mode: artist name")
    ap.add_argument("--out", metavar="DIR",
                    help='single-song mode: output folder (default: ".\\downloaded '
                         'music"; point it at your existing library folder to share '
                         "its manifest/resume/overrides)")
    ap.add_argument("--yes", "-y", action="store_true",
                    help="single-song mode: skip the metadata confirmation prompt")
    ap.add_argument("--limit", type=int, default=0, help="only process the first N tracks")
    ap.add_argument("--force", action="store_true", help="redownload even if marked done")
    ap.add_argument("--dry-run", action="store_true",
                    help="search and match every track but download NOTHING; matches are "
                         "saved and reused by the next real run (which then skips searching)")
    ap.add_argument("--retry-failed", action="store_true",
                    help="process only tracks whose last attempt failed; skip everything else")
    ap.add_argument("--retry-low", action="store_true",
                    help="process only failed and low-confidence tracks (low-confidence "
                         "files are deleted and redownloaded)")
    ap.add_argument("--redo", action="append", default=[], metavar="TRACK",
                    help="reset this track (exact track name) and reprocess it; repeatable")
    ap.add_argument("--number-files", action="store_true",
                    help='prefix filenames with playlist position ("0001 - Song.mp3") to '
                         "force playlist order on any player; decide BEFORE the big run")
    ap.add_argument("--retag-only", action="store_true",
                    help="re-apply CSV metadata to already-downloaded files (no network)")
    ap.add_argument("--no-update", action="store_true",
                    help="skip the yt-dlp self-update check")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    for exe in (YTDLP, FFPROBE, ROOT / "ffmpeg.exe"):
        if not exe.exists():
            sys.exit(f"Missing {exe.name} in {ROOT} -- it must sit next to this script.")

    single_mode = bool(args.song)
    if single_mode:
        if not args.artist:
            ap.error("--song requires --artist")
        if args.csv_path:
            ap.error("use either a CSV or --song, not both")
        all_tracks = [build_single_track(args)]
        out_dir = (Path(args.out).resolve() if args.out
                   else Path.cwd() / OUT_DIR_NAME)
        base_dir = out_dir.parent
        csv_path = None
    else:
        if not args.csv_path:
            ap.error("give a playlist CSV, or use --song TITLE --artist NAME")
        csv_path = Path(args.csv_path).resolve()
        if not csv_path.exists():
            sys.exit(f"CSV not found: {csv_path}")
        all_tracks = parse_csv(csv_path)
        out_dir = csv_path.parent / OUT_DIR_NAME
        base_dir = csv_path.parent

    assign_filenames(all_tracks, numbered=args.number_files)
    tracks = all_tracks[: args.limit] if args.limit else all_tracks

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = base_dir / MANIFEST_NAME
    manifest = load_manifest(manifest_path)
    overrides = parse_overrides(base_dir)
    redo_names = {n.strip().lower() for n in args.redo}

    if single_mode:
        log(f"Single song: {tracks[0]['title']} -- {tracks[0]['artist']}"
            + (" (DRY RUN -- no download)" if args.dry_run else ""))
    else:
        log(f"Playlist: {csv_path.name} -- {len(tracks)} tracks"
            + (" (DRY RUN -- no downloads)" if args.dry_run else ""))
    log(f"Output:   {out_dir}")
    if overrides:
        log(f"Overrides: {len(overrides)} loaded from overrides.csv")
    preflight(args, tracks, manifest, out_dir)
    log()

    stats = {}
    try:
        process_tracks(tracks, manifest, manifest_path, out_dir, overrides,
                       args, cli_emit, stats=stats)
    except KeyboardInterrupt:
        log("\nInterrupted -- progress saved. Rerun the same command to resume.")

    # Single-song mode must not clobber a library's full report/playlist files
    # (they describe the whole CSV, which we don't have here).
    report_path = m3u_path = None
    if not single_mode:
        report_path = base_dir / REPORT_NAME
        write_report(report_path, all_tracks, manifest)
        m3u_path = write_m3u(out_dir, csv_path, all_tracks, manifest)
    log()
    if args.retag_only:
        log(f"Done: {stats['retagged']} files retagged from CSV.")
    elif args.dry_run:
        log(f"Dry run done: {stats['resolved']} matched ({stats['low_conf']} "
            f"low-confidence), {stats['skipped']} skipped, {stats['failed']} failed.")
    else:
        log(f"Done: {stats['done']} downloaded ({stats['low_conf']} low-confidence), "
            f"{stats['skipped']} skipped, {stats['failed']} failed.")

    method_counts = {}
    for t in all_tracks:
        e = manifest.get(t["key"])
        if e and e.get("status") in ("done", "resolved"):
            m = e.get("method", "?")
            method_counts[m] = method_counts.get(m, 0) + 1
    if method_counts:
        log("Methods: " + ", ".join(f"{m} x{n}" for m, n in
                                    sorted(method_counts.items(), key=lambda kv: -kv[1])))
    if report_path:
        log(f"Report:   {report_path}")
    if m3u_path:
        log(f"Playlist: {m3u_path}")
    if stats["low_conf"] or stats["failed"]:
        if single_mode:
            log("Check the file -- this one was low-confidence or failed.")
        else:
            log("Check the low-confidence/failed rows in the report and spot-check those files.")


if __name__ == "__main__":
    main()
