#!/usr/bin/env python3
"""
CSVinyl -- local web GUI for the playlist downloader.

    py web_gui.py            -> starts http://127.0.0.1:8765 and opens browser
    py web_gui.py --no-browser --port 9000

Stdlib only. The GUI is a thin shell over music_downloader.process_tracks():
same engine, same manifest, same bot-safety (one strictly sequential worker;
the server refuses to start a second run). Stopping waits for the current
track to finish -- downloads are never killed mid-file.
"""

import argparse
import csv
import json
import subprocess
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import music_downloader as md

ROOT = Path(__file__).resolve().parent
GUI_HTML = ROOT / "gui.html"

ROW_FIELDS = ("status", "confidence", "method", "video_id", "file", "note",
              "actual_s")

PS_FILE_DIALOG = (
    "Add-Type -AssemblyName System.Windows.Forms; "
    "$f = New-Object System.Windows.Forms.OpenFileDialog; "
    "$f.Filter = 'CSV files (*.csv)|*.csv|All files (*.*)|*.*'; "
    "$f.Title = 'Pick your Exportify playlist CSV'; "
    "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.FileName }"
)


class App:
    def __init__(self):
        self.lock = threading.RLock()
        self.csv_path = None
        self.tracks = []
        self.rows = []
        self.row_by_key = {}
        self.running = False
        self.stopping = False
        self.mode = ""
        self.stop_event = threading.Event()
        self.log = deque(maxlen=500)
        self.stats = {}
        self.current = 0


APP = App()


def add_log(line):
    APP.log.append(f"{time.strftime('%H:%M:%S')}  {line}")


def web_emit(kind, **d):
    with APP.lock:
        if kind == "track":
            APP.current = d["index"]
            add_log(f"[{d['index']}/{d['total']}] {d['title']} - {d['artist']}")
        elif kind == "msg":
            add_log("      " + d["text"])
        elif kind == "cooldown":
            add_log(f"      cooldown {d['seconds']:.0f}s")
        elif kind == "status":
            row = APP.row_by_key.get(d.get("key"))
            if row:
                for f in ROW_FIELDS:
                    if f in d:
                        row[f] = d[f]


def make_row(index, t, entry):
    row = {"index": index, "key": t["key"], "title": t["title"],
           "artist": t["artist"], "duration_s": t["duration_s"]}
    for f in ROW_FIELDS:
        row[f] = entry.get(f, "" if f != "actual_s" else None)
    return row


def load_csv(path_str):
    csv_path = Path(path_str.strip().strip('"')).expanduser().resolve()
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")
    tracks = md.parse_csv(csv_path)
    md.assign_filenames(tracks)
    manifest = md.load_manifest(csv_path.parent / md.MANIFEST_NAME)
    with APP.lock:
        if APP.running:
            raise RuntimeError("Stop the current run before loading another CSV.")
        APP.csv_path = csv_path
        APP.tracks = tracks
        APP.rows, APP.row_by_key = [], {}
        for idx, t in enumerate(tracks, 1):
            row = make_row(idx, t, manifest.get(t["key"], {}))
            APP.rows.append(row)
            APP.row_by_key[t["key"]] = row
        APP.current = 0
        APP.stats = {}
        add_log(f"Loaded {csv_path.name}: {len(tracks)} tracks")
    return {"count": len(tracks)}


def make_opts(o):
    return SimpleNamespace(
        dry_run=bool(o.get("dry_run")),
        force=bool(o.get("force")),
        retry_failed=bool(o.get("retry_failed")),
        retry_low=bool(o.get("retry_low")),
        retag_only=bool(o.get("retag_only")),
        redo=[],
        no_update=not o.get("update_ytdlp"),
    )


def start_run(o):
    with APP.lock:
        if APP.running:
            raise RuntimeError("A run is already in progress.")
        if not APP.csv_path:
            raise RuntimeError("Load a CSV first.")
        APP.running, APP.stopping = True, False
        APP.stop_event = threading.Event()
        opts = make_opts(o)
        APP.mode = ("dry run" if opts.dry_run else
                    "retag" if opts.retag_only else "download")
    threading.Thread(target=_csv_worker, args=(opts,), daemon=True).start()


def _csv_worker(opts):
    try:
        csv_path = APP.csv_path
        out_dir = csv_path.parent / md.OUT_DIR_NAME
        out_dir.mkdir(exist_ok=True)
        manifest_path = csv_path.parent / md.MANIFEST_NAME
        manifest = md.load_manifest(manifest_path)
        overrides = md.parse_overrides(csv_path.parent)
        if overrides:
            web_emit("msg", text=f"{len(overrides)} overrides loaded from overrides.csv")
        md.preflight(opts, APP.tracks, manifest, out_dir,
                     notify=lambda m: web_emit("msg", text=m))
        stats = md.process_tracks(APP.tracks, manifest, manifest_path, out_dir,
                                  overrides, opts, web_emit,
                                  stop_event=APP.stop_event)
        md.write_report(csv_path.parent / md.REPORT_NAME, APP.tracks, manifest)
        md.write_m3u(out_dir, csv_path, APP.tracks, manifest)
        with APP.lock:
            APP.stats = stats
        add_log(f"Run finished -- downloaded {stats['done']}, "
                f"matched {stats['resolved']}, retagged {stats['retagged']}, "
                f"skipped {stats['skipped']}, failed {stats['failed']}, "
                f"low-confidence {stats['low_conf']}. Report + playlist updated.")
    except Exception as e:
        add_log(f"ERROR: {e}")
    finally:
        with APP.lock:
            APP.running, APP.stopping = False, False


def single_lookup(song, artist):
    info = md.itunes_lookup(song, artist)
    if not info:
        return {"found": False}
    return {"found": True, "info": info}


def start_single(o):
    song, artist = o.get("song", "").strip(), o.get("artist", "").strip()
    if not song or not artist:
        raise ValueError("Song and artist are both required.")
    info = o.get("info") or None
    with APP.lock:
        if APP.running:
            raise RuntimeError("A run is already in progress.")
        if not APP.csv_path:
            raise RuntimeError("Load your library CSV first -- single songs "
                               "download into its folder.")
        t = md.make_single_track(song, artist, info)
        md.assign_filenames([t])
        if t["key"] not in APP.row_by_key:
            row = make_row(len(APP.rows) + 1, t, {})
            APP.rows.append(row)
            APP.row_by_key[t["key"]] = row
        APP.running, APP.stopping = True, False
        APP.stop_event = threading.Event()
        APP.mode = "single song"
    opts = SimpleNamespace(dry_run=False, force=bool(o.get("force")),
                           retry_failed=False, retry_low=False,
                           retag_only=False, redo=[], no_update=True)
    threading.Thread(target=_single_worker, args=(t, opts), daemon=True).start()


def _single_worker(t, opts):
    try:
        base_dir = APP.csv_path.parent
        out_dir = base_dir / md.OUT_DIR_NAME
        out_dir.mkdir(exist_ok=True)
        manifest_path = base_dir / md.MANIFEST_NAME
        manifest = md.load_manifest(manifest_path)
        overrides = md.parse_overrides(base_dir)
        md.process_tracks([t], manifest, manifest_path, out_dir, overrides,
                          opts, web_emit, stop_event=APP.stop_event)
        add_log("Single-song run finished.")
    except Exception as e:
        add_log(f"ERROR: {e}")
    finally:
        with APP.lock:
            APP.running, APP.stopping = False, False


def redo_track(key):
    with APP.lock:
        if APP.running:
            raise RuntimeError("Stop the run first.")
        row = APP.row_by_key.get(key)
        t = next((x for x in APP.tracks if x["key"] == key), None)
        if row is None:
            raise ValueError("Unknown track.")
        manifest_path = APP.csv_path.parent / md.MANIFEST_NAME
        manifest = md.load_manifest(manifest_path)
        entry = manifest.pop(key, None)
        md.save_manifest(manifest_path, manifest)
        fname = (entry or {}).get("file") or (t and t["filename"] + ".mp3")
        if fname:
            (APP.csv_path.parent / md.OUT_DIR_NAME / fname).unlink(missing_ok=True)
        for f in ROW_FIELDS:
            row[f] = "" if f != "actual_s" else None
        add_log(f"Reset: {row['title']} -- will reprocess on the next run")


def set_override(key, url):
    vid = md.extract_video_id(url)
    if not vid:
        raise ValueError("That doesn't look like a YouTube URL or 11-character ID.")
    with APP.lock:
        row = APP.row_by_key.get(key)
        if row is None:
            raise ValueError("Unknown track.")
        path = APP.csv_path.parent / "overrides.csv"
        rows = []
        if path.exists():
            with open(path, newline="", encoding="utf-8-sig") as f:
                rows = [r for r in csv.reader(f) if any(c.strip() for c in r)]
        if not rows:
            rows = [["Track Name", "Artist Name(s)", "YouTube URL or ID"]]
        # drop any existing override for this song, then append the new one
        rows = [rows[0]] + [r for r in rows[1:]
                            if not (r and r[0].strip().lower() ==
                                    row["title"].strip().lower())]
        rows.append([row["title"], row["artist"], vid])
        with open(path, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
        add_log(f"Override saved: {row['title']} -> {vid} (applies on next run)")


def state_dict():
    with APP.lock:
        return {
            "running": APP.running,
            "stopping": APP.stopping,
            "mode": APP.mode,
            "csv": str(APP.csv_path) if APP.csv_path else "",
            "csv_name": APP.csv_path.name if APP.csv_path else "",
            "out_dir": str(APP.csv_path.parent / md.OUT_DIR_NAME) if APP.csv_path else "",
            "total": len(APP.rows),
            "current": APP.current,
            "rows": APP.rows,
            "log": list(APP.log)[-250:],
            "stats": APP.stats,
        }


def browse_for_csv():
    p = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command",
                        PS_FILE_DIALOG],
                       capture_output=True, text=True, timeout=300)
    path = (p.stdout or "").strip()
    return {"path": path}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the console quiet
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, GUI_HTML.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self._send(200, state_dict())
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"ok": False, "error": "bad JSON"})
            return
        try:
            if self.path == "/api/load":
                result = load_csv(body.get("csv_path", ""))
            elif self.path == "/api/browse":
                result = browse_for_csv()
            elif self.path == "/api/start":
                start_run(body)
                result = {}
            elif self.path == "/api/stop":
                with APP.lock:
                    if APP.running:
                        APP.stopping = True
                        APP.stop_event.set()
                        add_log("Stop requested -- finishing the current track...")
                result = {}
            elif self.path == "/api/redo":
                redo_track(body.get("key", ""))
                result = {}
            elif self.path == "/api/override":
                set_override(body.get("key", ""), body.get("url", ""))
                result = {}
            elif self.path == "/api/single_lookup":
                result = single_lookup(body.get("song", ""), body.get("artist", ""))
            elif self.path == "/api/single_start":
                start_single(body)
                result = {}
            else:
                self._send(404, {"ok": False, "error": "not found"})
                return
            self._send(200, {"ok": True, **(result or {})})
        except Exception as e:
            self._send(200, {"ok": False, "error": str(e)})


def main():
    ap = argparse.ArgumentParser(description="Web GUI for the playlist downloader")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"CSVinyl GUI: {url}  (Ctrl+C to quit)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye. Any finished downloads are already saved.")


if __name__ == "__main__":
    main()
