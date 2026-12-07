import os
import re
import difflib
import sys
import json
import time
import shutil
import stat
import sqlite3
import requests
import subprocess
import threading
import types
import webview
from contextlib import closing
from pathlib import Path
from flask import Flask, render_template, jsonify, request, send_file

import shows
from namecore import (
    VIDEO_EXTENSIONS, SUBTITLE_EXTENSIONS, IMAGE_EXTENSIONS, MIN_FEATURE_SIZE,
    CURRENT_YEAR, MIN_YEAR, MAX_YEAR, STANDARD_RE,
    YEAR_PAREN_RE, PLAIN_YEAR_RE, BRACKET_RE, ACRONYM_RE,
    ACRONYM_TAIL_RE, DOT_SEP_RE, WHITESPACE_RE, TRAIL_JUNK_RE,
    _valid_year, _split_video_ext, _strip_brackets, _desepatate,
    _rstrip_junk, clean_name, RELEASE_TAG_RE, SITE_PREFIX_RE,
    _LANG_WORDS, TRAIL_LANG_RE, PAREN_LANG_RE, guess_title,
    _norm_title, _sanitize_for_fs
)

# Hide child process windows on Windows
CREATE_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0

# --- GLOBAL SCAN STATE ---
is_updating = False
update_lock = threading.Lock()
update_progress = {"phase": "Idle", "done": 0, "total": 0, "label": ""}
last_scan_report = {"finished_at": 0, "renamed": 0, "imported": 0, "errors": []}

# --- CONFIGURATION ---
def app_dir():
    """Folder that holds config.json and library.db.

    When frozen by PyInstaller this is the folder containing the .exe (NOT the
    temp folder a --onefile build unpacks into, and NOT whatever the current
    working directory happens to be, which differs when launched from a
    shortcut or taskbar pin). Otherwise it is the folder containing app.py.
    """
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_FILE = os.path.join(app_dir(), "config.json")
app_config = {
    "FILMS_DIR": "",
    "MPV_PATH": r"C:\Program Files\MPV Player\mpv.exe",
    "TMDB_API_KEY": "",
    "FFPROBE_PATH": "",
    # Play: mpv on the main display, Framed moves to the other one (fullscreen).
    "DUAL_DISPLAY": True,
    "MPV_FULLSCREEN": True,
    "MPV_SCREEN": "",         # "" = the main display; 0, 1, 2... overrides mpv's display number
    # TV shows
    "SHOWS_DIR": ""
}


def load_config():
    global app_config
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                app_config.update(json.load(f))
        except Exception:
            pass
    else:
        save_config()


def save_config():
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(app_config, f, indent=4)
    except Exception as e:
        print(f"[Config] Could not write config: {e}")


load_config()


def resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


app = Flask(__name__, template_folder=resource_path('templates'), static_folder=resource_path('static'))


TMDB_BASE = "https://api.themoviedb.org/3"
_session = requests.Session()

# --- DATABASE ---
DB_FILE = os.path.join(app_dir(), "library.db")


def get_db():
    conn = sqlite3.connect(DB_FILE, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db():
    with closing(get_db()) as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS movies (
                folder TEXT PRIMARY KEY, path TEXT, title TEXT, year INTEGER,
                duration INTEGER, size INTEGER, has_poster BOOLEAN, has_backdrop BOOLEAN,
                metadata JSON
            )
        ''')
        existing = {row['name'] for row in conn.execute("PRAGMA table_info(movies)")}
        migrations = {
            "added_at": "INTEGER DEFAULT 0",
        }
        for col, ddl in migrations.items():
            if col not in existing:
                conn.execute(f"ALTER TABLE movies ADD COLUMN {col} {ddl}")
        conn.commit()


init_db()


# --- PATH SAFETY -------------------------------------------------------------
def _films_root():
    d = str(app_config.get("FILMS_DIR") or "").strip()
    # An empty setting must never mean "the current folder": scans move and rename files.
    return Path(d).expanduser() if d else Path(app_dir()) / "__no_films_folder_set__"


def _is_inside_library(target: Path) -> bool:
    """Guard destructive/exec operations so they can only touch the media library."""
    try:
        root = _films_root().resolve()
        target = Path(target).resolve()
    except Exception:
        return False
    if target == root:
        return False
    try:
        return target.is_relative_to(root)
    except AttributeError:  # Python < 3.9
        return str(target).startswith(str(root) + os.sep)




_year_lookup_cache = {}




def lookup_year_tmdb(title: str, minutes=None):
    """Find (canonical_title, year) for a year-less title via TMDB, or None if not confident.

    A match needs a near-identical title; when several films share it, the file's real runtime
    (from ffprobe) decides. Ambiguous or unverifiable cases return None, so a wrong guess never
    renames a folder.
    """
    key = (_norm_title(title), round(minutes) if minutes else None)
    if key in _year_lookup_cache:
        return _year_lookup_cache[key]
    result = _lookup_year_tmdb_uncached(title, minutes)
    _year_lookup_cache[key] = result
    return result


def _lookup_year_tmdb_uncached(title, minutes):
    api_key = app_config.get("TMDB_API_KEY")
    if not title or not api_key or api_key == "YOUR_TMDB_API_KEY_HERE":
        return None
    try:
        queries = [title]
        if "-" in title:
            queries.append(title.replace("-", " "))
        found = {}
        for q in queries:
            for r in (_tmdb_get("/search/movie", query=q, include_adult="false").get("results") or []):
                found[r["id"]] = r
            if found:
                break
        wanted = _norm_title(title)
        candidates = []
        for r in found.values():
            year = (r.get("release_date") or "")[:4]
            if not year.isdigit() or not _valid_year(year):
                continue
            ratio = max(
                difflib.SequenceMatcher(None, wanted, _norm_title(r.get("title"))).ratio(),
                difflib.SequenceMatcher(None, wanted, _norm_title(r.get("original_title"))).ratio())
            if ratio >= 0.88:
                candidates.append((ratio, r.get("popularity") or 0, r, int(year)))
        if not candidates:
            return None
        candidates.sort(key=lambda c: (-round(c[0], 2), -c[1]))
        top = [c for c in candidates if c[0] >= candidates[0][0] - 0.02][:4]

        if minutes:
            verified = []
            for ratio, pop, r, year in top:
                runtime = _tmdb_get(f"/movie/{r['id']}").get("runtime") or 0
                if runtime and abs(runtime - minutes) <= (12 if len(top) > 1 else 25):
                    verified.append((ratio, pop, r, year))
            if not verified:
                return None
            top = verified
        elif len(top) > 1 and top[0][1] < top[1][1] * 3:
            return None  # no runtime to break a tie and no clear favourite

        best = top[0]
        return (best[2].get("title") or title, best[3])
    except Exception as e:
        print(f"[Scanner] Year lookup failed for '{title}': {e}")
        return None


def clean_name_with_lookup(name: str, is_dir: bool, specs=None):
    """clean_name(), falling back to a TMDB year lookup when the name carries no year."""
    clean = clean_name(name, is_dir)
    base, ext = (clean, "") if is_dir else _split_video_ext(clean)
    if YEAR_PAREN_RE.search(base):
        return clean
    seconds = (specs or {}).get("duration") or 0
    hit = lookup_year_tmdb(guess_title(name, is_dir), seconds / 60 if seconds else None)
    return f"{hit[0]} ({hit[1]})" + ext if hit else clean




# --- MEDIA PROBING -----------------------------------------------------------
def _ffprobe_cmd():
    configured = (app_config.get("FFPROBE_PATH") or "").strip()
    if configured and os.path.exists(configured):
        return configured
    return shutil.which("ffprobe") or "ffprobe"


_ffprobe_cache = {"at": 0, "ok": False}


def ffprobe_available() -> bool:
    # /api/status is polled every few seconds; don't rescan PATH each time.
    now = time.time()
    if now - _ffprobe_cache["at"] < 30:
        return _ffprobe_cache["ok"]
    cmd = _ffprobe_cmd()
    ok = os.path.exists(cmd) if os.path.isabs(cmd) else shutil.which(cmd) is not None
    _ffprobe_cache.update({"at": now, "ok": ok})
    return ok


def _find_main_video(folder: Path):
    candidates = []
    try:
        for f in folder.rglob("*"):
            try:
                if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS and f.stat().st_size >= MIN_FEATURE_SIZE:
                    candidates.append((f.stat().st_size, f))
            except OSError:
                continue
    except Exception:
        pass
    # key= avoids comparing Path objects when two files are the same size
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


AUDIO_CODEC_LABELS = {
    "truehd": "TrueHD", "eac3": "EAC3", "ac3": "AC3", "dts": "DTS",
    "aac": "AAC", "flac": "FLAC", "opus": "Opus", "mp3": "MP3",
    "pcm_s16le": "PCM", "pcm_s24le": "PCM", "vorbis": "Vorbis",
}
CHANNEL_LABELS = {1: "Mono", 2: "Stereo", 6: "5.1", 8: "7.1"}


def _probe_tech_specs(path: Path):
    specs = {
        "duration": 0, "has_embedded_subs": False, "resolution": "Unknown",
        "audio": "Unknown", "hdr": False, "video_codec": "", "sub_languages": [],
    }
    if not path:
        return specs
    try:
        proc = subprocess.run(
            [_ffprobe_cmd(), "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=60, creationflags=CREATE_NO_WINDOW
        )
        if proc.returncode != 0:
            return specs

        data = json.loads(proc.stdout)
        try:
            specs["duration"] = float(data.get("format", {}).get("duration", 0) or 0)
        except (TypeError, ValueError):
            specs["duration"] = 0

        best_width, best_channels = 0, 0
        audio_codec = ""

        for stream in data.get("streams", []):
            kind = stream.get("codec_type")

            if kind == "video":
                # Skip embedded cover art, which would otherwise be read as an SD video track
                if stream.get("disposition", {}).get("attached_pic"):
                    continue
                if (stream.get("codec_name") or "").lower() in {"mjpeg", "png", "bmp", "gif", "webp"}:
                    continue
                width = int(stream.get("width") or 0)
                if width > best_width:
                    best_width = width
                    specs["video_codec"] = (stream.get("codec_name") or "").lower()
                    transfer = (stream.get("color_transfer") or "").lower()
                    specs["hdr"] = transfer in {"smpte2084", "arib-std-b67"}
                if not specs["duration"]:
                    try:
                        specs["duration"] = float(stream.get("duration") or 0)
                    except (TypeError, ValueError):
                        pass

            elif kind == "audio":
                channels = int(stream.get("channels") or 0)
                if channels > best_channels:
                    best_channels = channels
                    audio_codec = (stream.get("codec_name") or "").lower()

            elif kind == "subtitle":
                specs["has_embedded_subs"] = True
                lang = (stream.get("tags", {}) or {}).get("language")
                if lang and lang not in specs["sub_languages"]:
                    specs["sub_languages"].append(lang)

        if best_width >= 3800:
            specs["resolution"] = "4K"
        elif best_width >= 1900:
            specs["resolution"] = "1080p"
        elif best_width >= 1200:
            specs["resolution"] = "720p"
        elif best_width > 0:
            specs["resolution"] = "SD"

        if best_channels:
            channel_label = CHANNEL_LABELS.get(best_channels, f"{best_channels}ch")
            codec_label = AUDIO_CODEC_LABELS.get(audio_codec, audio_codec.upper() if audio_codec else "")
            specs["audio"] = f"{codec_label} {channel_label}".strip() if codec_label else channel_label

    except Exception as e:
        print(f"[Probe] {path}: {e}")
    return specs


# --- LIBRARY STANDARDISATION -------------------------------------------------
def _move_companions(video: Path, target_folder: Path):
    """Move sidecar subtitles / nfo that share the video's stem."""
    stem = video.stem
    try:
        for sibling in video.parent.iterdir():
            if sibling == video or not sibling.is_file():
                continue
            if sibling.stem == stem and sibling.suffix.lower() in SUBTITLE_EXTENSIONS | {".nfo"}:
                destination = target_folder / sibling.name
                if not destination.exists():
                    shutil.move(str(sibling), str(destination))
    except Exception as e:
        print(f"[Scanner] Could not move companion files: {e}")


def _is_tmdb_named(folder: Path, title: str, year: str) -> bool:
    """True when this folder's name is exactly the TMDB title Fix match gave it.

    The repair pass below runs clean_name() over folder names; a title such as
    "[REC]" would be mangled by it, so a name we set deliberately is left alone.
    """
    try:
        with open(folder / "metadata.json", 'r', encoding='utf-8') as f:
            meta = json.load(f)
        tmdb_title = meta.get("tmdb_title")
        if not tmdb_title:
            return False
        wanted = _sanitize_for_fs(f"{tmdb_title} ({meta.get('tmdb_year') or year})")
        return wanted == f"{title} ({year})"
    except Exception:
        return False


def _rename_in_db(old_folder: str, new_folder: str, new_path: str):
    try:
        with closing(get_db()) as conn:
            conn.execute(
                'UPDATE movies SET folder=?, path=? WHERE folder=?',
                (new_folder, new_path, old_folder)
            )
            conn.commit()
    except Exception as e:
        print(f"[Scanner] DB rename failed: {e}")


def standardize_library():
    root = _films_root()
    if not root.is_dir():
        return 0

    renamed = 0
    entries = list(root.iterdir())
    update_progress.update({"phase": "Organising files", "done": 0, "total": len(entries)})

    for index, entry in enumerate(entries):
        update_progress.update({"done": index + 1, "label": entry.name})

        # --- Loose video files sitting in the library root ---
        if entry.is_file() and entry.suffix.lower() in VIDEO_EXTENSIONS:
            try:
                if entry.stat().st_size < MIN_FEATURE_SIZE:
                    continue
            except OSError:
                continue

            specs = _probe_tech_specs(entry)
            if not specs["duration"]:
                continue

            clean_file_name = clean_name_with_lookup(entry.name, False, specs)
            base_title, ext = _split_video_ext(clean_file_name)
            if not YEAR_PAREN_RE.search(base_title):
                continue

            folder_name = _sanitize_for_fs(f"{base_title} [{round(specs['duration'] / 60)}m]")
            target_folder = root / folder_name
            try:
                target_folder.mkdir(exist_ok=True)
                destination = target_folder / _sanitize_for_fs(base_title + ext)
                if not destination.exists():
                    _move_companions(entry, target_folder)
                    shutil.move(str(entry), str(destination))
                    renamed += 1
            except Exception as e:
                print(f"[Scanner] Error moving file {entry.name}: {e}")
            continue

        if not entry.is_dir():
            continue

        # --- Folders already in "Title (Year) [NNNm]" form: repair the title only ---
        standard = STANDARD_RE.match(entry.name)
        if standard:
            old_title, year, minutes = standard.groups()
            if _is_tmdb_named(entry, old_title, year):
                continue
            repaired = clean_name(f"{old_title} ({year})", is_dir=True)
            if not YEAR_PAREN_RE.search(repaired):
                continue
            desired = _sanitize_for_fs(f"{repaired} [{minutes}m]")
            if desired == entry.name or not desired:
                continue

            target = root / desired
            if target.exists():
                continue
            try:
                old_folder = str(entry)
                entry.rename(target)
                renamed += 1
                # The old title was likely unmatchable, so force a fresh metadata lookup
                meta_file = target / "metadata.json"
                try:
                    if meta_file.exists():
                        with open(meta_file, 'r', encoding='utf-8') as f:
                            if str(json.load(f).get("tmdb_id", "N/A")) in ("N/A", "", "None"):
                                meta_file.unlink()
                except Exception:
                    pass
                video = _find_main_video(target)
                _rename_in_db(old_folder, str(target), str(video) if video else "")
            except Exception as e:
                print(f"[Scanner] Error renaming folder {entry.name}: {e}")
            continue

        # --- Unstandardised folders ---
        video = _find_main_video(entry)
        if not video:
            continue

        specs = _probe_tech_specs(video)
        if not specs["duration"]:
            continue

        clean = clean_name_with_lookup(entry.name, True, specs)
        if not YEAR_PAREN_RE.search(clean):
            continue

        final_name = _sanitize_for_fs(f"{clean} [{round(specs['duration'] / 60)}m]")
        if final_name and final_name != entry.name:
            target = root / final_name
            if not target.exists():
                try:
                    entry.rename(target)
                    renamed += 1
                except Exception as e:
                    print(f"[Scanner] Error renaming folder {entry.name}: {e}")

    return renamed


def find_unmatched_entries():
    """Folders/files the scanner cannot identify, so the UI can explain the gap."""
    root = _films_root()
    unmatched = []
    if not root.is_dir():
        return unmatched
    for entry in root.iterdir():
        try:
            if entry.is_dir():
                if STANDARD_RE.match(entry.name):
                    continue
                clean = clean_name(entry.name, is_dir=True)
                reason = "No year in the name and no confident TMDB match" if not YEAR_PAREN_RE.search(clean) \
                    else ("No video file over 50MB inside" if not _find_main_video(entry)
                          else "Could not read duration (is ffprobe installed?)")
                unmatched.append({"name": entry.name, "kind": "folder", "reason": reason})
            elif entry.is_file() and entry.suffix.lower() in VIDEO_EXTENSIONS:
                if entry.stat().st_size < MIN_FEATURE_SIZE:
                    continue
                base, _ = _split_video_ext(clean_name(entry.name, is_dir=False))
                if not YEAR_PAREN_RE.search(base):
                    unmatched.append({"name": entry.name, "kind": "file",
                                      "reason": "No year in the name and no confident TMDB match"})
        except OSError:
            continue
    return unmatched


# --- TMDB --------------------------------------------------------------------
def _default_metadata(tech):
    return {
        "tmdb_id": "N/A", "imdb_id": "", "overview": "No synopsis available.",
        "rating": 0, "vote_count": 0, "genres": [], "tagline": "",
        "director": "N/A", "cast": "N/A", "trailer_url": None, "certification": "",
        "has_embedded_subs": tech.get("has_embedded_subs", False),
        "resolution": tech.get("resolution", "Unknown"),
        "audio": tech.get("audio", "Unknown"),
        "hdr": tech.get("hdr", False),
        "video_codec": tech.get("video_codec", ""),
    }


def _extract_certification(mdata):
    results = (mdata.get("release_dates", {}) or {}).get("results", []) or []
    by_country = {r.get("iso_3166_1"): r for r in results}
    for country in ("US", "GB", "AU", "SG"):
        entry = by_country.get(country)
        if not entry:
            continue
        for release in entry.get("release_dates", []):
            certification = (release.get("certification") or "").strip()
            if certification:
                return certification
    return ""


def _tmdb_get(path, **params):
    params["api_key"] = app_config.get("TMDB_API_KEY")
    response = _session.get(f"{TMDB_BASE}{path}", params=params, timeout=10)
    if response.status_code == 429:                  # TMDB asks us to slow down: wait once, then retry
        try:
            wait = min(float(response.headers.get("Retry-After", 2)), 10)
        except ValueError:
            wait = 2
        time.sleep(wait)
        response = _session.get(f"{TMDB_BASE}{path}", params=params, timeout=10)
    response.raise_for_status()
    return response.json()


def fetch_single_movie_metadata(folder_path: str, force_tmdb_id=None):
    folder = Path(folder_path)
    if not folder.is_dir():
        return False

    match = STANDARD_RE.match(folder.name)
    if not match:
        return False

    title, year, _ = match.groups()
    api_key = app_config.get("TMDB_API_KEY")

    video_file = _find_main_video(folder)
    tech = _probe_tech_specs(video_file) if video_file else {}
    metadata = _default_metadata(tech)

    if api_key and api_key != "YOUR_TMDB_API_KEY_HERE":
        try:
            movie_id = force_tmdb_id
            if not movie_id:
                results = _tmdb_get("/search/movie", query=title, year=year).get("results") or []
                if not results:
                    # The year in the folder name may be wrong; retry without it
                    results = _tmdb_get("/search/movie", query=title).get("results") or []
                if results:
                    movie_id = results[0]["id"]

            if movie_id:
                mdata = _tmdb_get(f"/movie/{movie_id}",
                                  append_to_response="credits,videos,release_dates")

                for kind, key, width in (("poster", "poster_path", "w500"),
                                         ("backdrop", "backdrop_path", "w1280")):
                    remote = mdata.get(key)
                    if not remote:
                        continue
                    try:
                        image = _session.get(f"https://image.tmdb.org/t/p/{width}{remote}", timeout=20)
                        image.raise_for_status()
                        with open(folder / f"{kind}.jpg", 'wb') as handle:
                            handle.write(image.content)
                    except Exception as e:
                        print(f"[TMDB] {kind} download failed for {title}: {e}")

                credits = mdata.get("credits", {}) or {}
                directors = [c["name"] for c in credits.get("crew", []) if c.get("job") == "Director"]
                cast = [c["name"] for c in credits.get("cast", [])[:8]]
                videos = (mdata.get("videos", {}) or {}).get("results", []) or []
                trailer = next(
                    (f"https://www.youtube.com/watch?v={v['key']}" for v in videos
                     if v.get("type") == "Trailer" and v.get("site") == "YouTube"), None)

                release_year = (mdata.get("release_date") or "")[:4]
                metadata.update({
                    "tmdb_id": movie_id,
                    "tmdb_title": mdata.get("title") or "",
                    "tmdb_year": release_year if _valid_year(release_year) else "",
                    "imdb_id": mdata.get("imdb_id") or "",
                    "overview": mdata.get("overview") or "No synopsis available.",
                    "rating": mdata.get("vote_average") or 0,
                    "vote_count": mdata.get("vote_count") or 0,
                    "genres": [g["name"] for g in mdata.get("genres", [])],
                    "tagline": mdata.get("tagline") or "",
                    "director": ", ".join(directors) if directors else "N/A",
                    "cast": ", ".join(cast) if cast else "N/A",
                    "trailer_url": trailer,
                    "certification": _extract_certification(mdata),
                })
        except Exception as e:
            print(f"[TMDB] Error fetching metadata for {title}: {e}")

    try:
        with open(folder / "metadata.json", 'w', encoding='utf-8') as f:
            json.dump(metadata, f, indent=2)
    except Exception as e:
        print(f"[Scanner] Could not write metadata for {title}: {e}")

    return metadata


def sync_db():
    root = _films_root()
    if not root.is_dir():
        return 0

    imported = 0
    folders = [f for f in root.iterdir() if f.is_dir() and STANDARD_RE.match(f.name)]
    update_progress.update({"phase": "Updating library", "done": 0, "total": len(folders)})

    current_folders = set()
    with closing(get_db()) as conn:
        for index, folder in enumerate(folders):
            update_progress.update({"done": index + 1, "label": folder.name})
            current_folders.add(str(folder))
            meta_file = folder / "metadata.json"

            if not meta_file.exists():
                fetch_single_movie_metadata(str(folder))
                imported += 1

            try:
                with open(meta_file, 'r', encoding='utf-8') as f:
                    meta = json.load(f)
                if not isinstance(meta, dict):
                    meta = {}
            except Exception:
                meta = {}

            video_file = _find_main_video(folder)
            if not video_file:
                continue

            has_poster = any((folder / f"poster{ext}").exists() for ext in IMAGE_EXTENSIONS)
            has_backdrop = any((folder / f"backdrop{ext}").exists() for ext in IMAGE_EXTENSIONS)
            title, year, duration = STANDARD_RE.match(folder.name).groups()

            try:
                added_at = int(folder.stat().st_mtime)
                size = video_file.stat().st_size
            except OSError:
                added_at, size = int(time.time()), 0

            conn.execute('''
                INSERT INTO movies (folder, path, title, year, duration, size,
                                    has_poster, has_backdrop, metadata, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(folder) DO UPDATE SET
                    path=excluded.path, title=excluded.title, year=excluded.year,
                    duration=excluded.duration, size=excluded.size,
                    has_poster=excluded.has_poster, has_backdrop=excluded.has_backdrop,
                    metadata=excluded.metadata
            ''', (str(folder), str(video_file), title, int(year), int(duration), size,
                  has_poster, has_backdrop, json.dumps(meta), added_at))

        for row in conn.execute('SELECT folder FROM movies').fetchall():
            if row['folder'] not in current_folders:
                conn.execute('DELETE FROM movies WHERE folder = ?', (row['folder'],))
        conn.commit()

    return imported


def run_background_update():
    global is_updating
    with update_lock:
        if is_updating:
            return
        is_updating = True

    errors = []
    renamed = imported = 0
    try:
        print("[Scanner] Background update started...")
        if not ffprobe_available():
            errors.append("ffprobe was not found on PATH. New films cannot be imported without it.")
        if not _films_root().is_dir():
            errors.append(f"Film folder not found: {app_config['FILMS_DIR']}")
        renamed = standardize_library()
        imported = sync_db()
        try:
            shows_report = shows.scan(update_progress)
            if shows_report.get("errors"):
                errors.append("Shows: " + shows_report["errors"][0])
        except Exception as e:                     # a Shows problem must never break the film scan
            errors.append(f"Shows scan failed: {e}")
            print(f"[Shows] scan failed: {e}")
        print("[Scanner] Background update complete.")
    except Exception as e:
        errors.append(str(e))
        print(f"[Scanner] Error during background update: {e}")
    finally:
        last_scan_report.update({
            "finished_at": int(time.time()), "renamed": renamed,
            "imported": imported, "errors": errors,
        })
        update_progress.update({"phase": "Idle", "done": 0, "total": 0, "label": ""})
        with update_lock:
            is_updating = False


# --- ROUTES ------------------------------------------------------------------
@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/status')
def api_status():
    return jsonify({
        "is_updating": is_updating,
        "progress": update_progress,
        "last_scan": last_scan_report,
        "ffprobe": ffprobe_available(),
        "mpv_found": mpv_available(),
        "library_exists": _films_root().is_dir(),
        **shows.status(),
    })


@app.route('/api/displays')
def api_displays():
    return jsonify({"count": len(_list_monitors())})


@app.route('/api/config', methods=['GET', 'POST'])
def api_config():
    if request.method == 'POST':
        app_config.update(request.json or {})
        save_config()
        return jsonify({"status": "success"})
    return jsonify(app_config)


@app.route('/api/update', methods=['POST'])
def api_update():
    threading.Thread(target=run_background_update, daemon=True).start()
    return jsonify({"status": "started"})


@app.route('/api/check-path')
def api_check_path():
    """Does a folder / file typed in Settings exist? (read-only; used for the live check marks)"""
    raw = (request.args.get('path') or '').strip().strip('"')
    kind = request.args.get('kind', 'dir')
    if not raw:
        return jsonify({"empty": True, "exists": False})
    try:
        p = Path(raw).expanduser()
        if kind == 'file':
            ok = p.is_file() or bool(shutil.which(raw))
        else:
            ok = p.is_dir()
    except (OSError, ValueError):
        ok = False
    return jsonify({"empty": False, "exists": ok})


@app.route('/api/unmatched')
def api_unmatched():
    return jsonify(find_unmatched_entries())


@app.route('/api/refresh_movie', methods=['POST'])
def api_refresh_movie():
    folder_path = (request.json or {}).get('folder')
    if folder_path and _is_inside_library(folder_path):
        if fetch_single_movie_metadata(folder_path):
            sync_db()
            return jsonify({"status": "success"})
    return jsonify({"status": "error"}), 400


@app.route('/api/search_tmdb')
def search_tmdb():
    query = request.args.get('query')
    if not query or not app_config.get("TMDB_API_KEY"):
        return jsonify([])
    try:
        return jsonify(_tmdb_get("/search/movie", query=query).get('results', []))
    except Exception:
        return jsonify([])


@app.route('/api/search_tmdb_full')
def search_tmdb_full():
    query = request.args.get('query')
    if not query or not app_config.get("TMDB_API_KEY"):
        return jsonify({"results": []})
    try:
        return jsonify(_tmdb_get("/search/movie", query=query,
                                 page=request.args.get('page', 1)))
    except Exception:
        return jsonify({"results": []})


@app.route('/api/tmdb_details')
def tmdb_details():
    movie_id = request.args.get('id')
    if not movie_id or not app_config.get("TMDB_API_KEY"):
        return jsonify({"status": "error"}), 400
    try:
        return jsonify(_tmdb_get(f"/movie/{movie_id}", append_to_response="credits,videos"))
    except Exception:
        return jsonify({"status": "error"}), 500


_KEEP_NAMES = {"metadata.json"}


def _conform_to_tmdb(folder: str, tmdb_title: str, tmdb_year: str):
    """Rename a film's folder, video and companion files to TMDB's title.

    The folder becomes "Title (Year) [NNm]" and the video "Title (Year).ext", the
    same layout the scanner produces; subtitles and other files that shared the
    video's name follow it. Every step is undone if a later one fails (for
    example a file still open in mpv). Returns (folder, video_path, changed).
    """
    src = Path(folder)
    match = STANDARD_RE.match(src.name)
    if not match:
        return folder, None, False
    _, old_year, minutes = match.groups()
    year = tmdb_year if _valid_year(tmdb_year) else old_year
    stem = _sanitize_for_fs(f"{tmdb_title} ({year})")
    if not stem or stem.startswith("("):
        return folder, None, False
    new_name = f"{stem} [{minutes}m]"
    dest = src.parent / new_name
    same = os.path.normcase(str(dest)) == os.path.normcase(str(src))
    if dest.exists() and not same:
        raise FileExistsError(f"A folder named \"{new_name}\" already exists")

    done = []                                   # (from, to) pairs, for rollback
    try:
        video = _find_main_video(src)
        if video is not None and video.stem != stem:
            old_stem = video.stem
            for entry in sorted(src.iterdir()):
                lower = entry.name.lower()
                if (not entry.is_file() or lower in _KEEP_NAMES
                        or lower.startswith(("poster.", "backdrop."))
                        or not entry.name.startswith(old_stem)):
                    continue
                target = src / (stem + entry.name[len(old_stem):])
                if target.exists() and os.path.normcase(str(target)) != os.path.normcase(str(entry)):
                    raise FileExistsError(f"\"{target.name}\" already exists")
                entry.rename(target)
                done.append((entry, target))
        if dest.name != src.name:
            src.rename(dest)
            done.append((src, dest))
    except Exception:
        for before, after in reversed(done):
            try:
                after.rename(before)
            except Exception as e:
                print(f"[Rename] Could not undo {after} -> {before}: {e}")
        raise

    new_video = _find_main_video(dest)
    changed = bool(done)
    return str(dest), (str(new_video) if new_video else None), changed


@app.route('/api/fix_match', methods=['POST'])
def fix_match():
    try:
        data = request.json or {}
        folder = data.get('folder')
        if not folder or not _is_inside_library(folder):
            return jsonify({"status": "error", "message": "Invalid folder"}), 400

        meta = fetch_single_movie_metadata(folder, data.get('tmdb_id'))
        if not meta:
            return jsonify({"status": "error", "message": "Folder is not a recognised film"}), 400

        # Use TMDB's title for the files, not whatever the file happened to be called.
        new_folder, new_video, rename_error, renamed = folder, None, "", False
        tmdb_title = (meta.get("tmdb_title") or "").strip()
        if tmdb_title:
            try:
                new_folder, new_video, renamed = _conform_to_tmdb(folder, tmdb_title, meta.get("tmdb_year") or "")
            except Exception as e:
                new_folder, new_video, renamed = folder, None, False
                rename_error = ("A file is in use. Close it (is it still playing?) and try again."
                                if isinstance(e, PermissionError) else str(e))
                print(f"[Rename] {folder}: {e}")

        target = Path(new_folder)
        has_poster = any((target / f"poster{ext}").exists() for ext in IMAGE_EXTENSIONS)
        has_backdrop = any((target / f"backdrop{ext}").exists() for ext in IMAGE_EXTENSIONS)
        with closing(get_db()) as conn:
            if new_folder != folder:
                title, year, _ = STANDARD_RE.match(target.name).groups()
                conn.execute('DELETE FROM movies WHERE folder=?', (new_folder,))
                conn.execute(
                    'UPDATE movies SET folder=?, path=?, title=?, year=?, metadata=?, '
                    'has_poster=?, has_backdrop=? WHERE folder=?',
                    (new_folder, new_video or "", title, int(year), json.dumps(meta),
                     has_poster, has_backdrop, folder))
            else:
                if renamed and new_video:                 # files renamed inside the same folder name
                    conn.execute('UPDATE movies SET path=? WHERE folder=?', (new_video, folder))
                conn.execute(
                    'UPDATE movies SET metadata=?, has_poster=?, has_backdrop=? WHERE folder=?',
                    (json.dumps(meta), has_poster, has_backdrop, folder))
            conn.commit()
        return jsonify({"status": "success", "folder": new_folder, "renamed": renamed,
                        "title": tmdb_title, "rename_error": rename_error})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


def _has_external_subs(folder):
    try:
        return any(Path(name).suffix.lower() in SUBTITLE_EXTENSIONS for name in os.listdir(folder))
    except OSError:
        return False


@app.route('/api/movies')
def api_movies():
    with closing(get_db()) as conn:
        rows = conn.execute('SELECT * FROM movies ORDER BY title COLLATE NOCASE ASC').fetchall()

    movies = []
    for row in rows:
        movie = dict(row)
        try:
            meta = json.loads(movie['metadata']) if movie['metadata'] else {}
            if not isinstance(meta, dict):
                meta = {}
        except Exception:
            meta = {}

        # Normalise so the UI can never crash on a partially-written metadata file
        normalised = _default_metadata({})
        normalised.update(meta)
        normalised["genres"] = [g for g in (normalised.get("genres") or []) if g]
        normalised["has_subtitles"] = bool(normalised.get("has_embedded_subs")) or _has_external_subs(movie['folder'])

        movie['metadata'] = normalised
        # The watched/favourite system has been removed. A database upgraded
        # from an older version of the app may still carry these columns —
        # drop them here so the API contract stays clean regardless.
        movie.pop('watched', None)
        movie.pop('favorite', None)
        movie.pop('last_played', None)
        movies.append(movie)
    return jsonify(movies)


@app.route('/api/discover')
def api_discover():
    api_key = app_config.get("TMDB_API_KEY")
    if not api_key or api_key == "YOUR_TMDB_API_KEY_HERE":
        return jsonify({"status": "error", "message": "Invalid TMDB API Key"}), 400
    params = request.args.to_dict()
    params['language'] = 'en-US'
    try:
        return jsonify(_tmdb_get("/discover/movie", **params))
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


def _send_artwork(kind):
    folder = request.args.get('folder')
    if folder and _is_inside_library(folder):
        for ext in IMAGE_EXTENSIONS:
            candidate = os.path.join(folder, f"{kind}{ext}")
            if os.path.exists(candidate):
                response = send_file(candidate)
                response.headers['Cache-Control'] = 'no-cache'
                return response
    return "Not found", 404


@app.route('/api/poster')
def api_poster():
    return _send_artwork("poster")


@app.route('/api/backdrop')
def api_backdrop():
    return _send_artwork("backdrop")


def mpv_available() -> bool:
    mpv = app_config.get("MPV_PATH") or "mpv"
    return os.path.isfile(mpv) or shutil.which(mpv) is not None


def _list_monitors():
    """Monitors in the order mpv enumerates them (Win32 EnumDisplayMonitors).

    Each entry: {"x", "y", "w", "h", "primary"}. Returns [] off Windows or if
    anything goes wrong, which simply turns two-display play off.
    """
    if os.name != 'nt':
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)
        user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ENUMPROC, ctypes.c_void_p]
        user32.EnumDisplayMonitors.restype = wintypes.BOOL

        found = []

        def _collect(hmon, hdc, rect, lparam):
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                found.append({"x": r.left, "y": r.top, "w": r.right - r.left,
                              "h": r.bottom - r.top, "primary": bool(info.dwFlags & 1)})
            return True

        callback = ENUMPROC(_collect)          # keep a reference alive during the call
        user32.EnumDisplayMonitors(None, None, callback, None)
        return found
    except Exception:
        return []


def _dual_display_plan():
    """Decide where mpv and Framed go. None means 'play normally'.

    mpv_index  - mpv's display number for the film (main display unless overridden)
    app_monitor - the monitor Framed should step over to (any other one)
    """
    if not app_config.get("DUAL_DISPLAY", True):
        return None
    monitors = _list_monitors()
    if len(monitors) < 2:
        return None
    mpv_index = next((i for i, m in enumerate(monitors) if m["primary"]), 0)
    override = app_config.get("MPV_SCREEN", "")
    if str(override).strip().isdigit() and int(override) < len(monitors):
        mpv_index = int(override)
    app_monitor = next((m for i, m in enumerate(monitors) if i != mpv_index), None)
    if app_monitor is None:
        return None
    return {"mpv_index": mpv_index, "app_monitor": app_monitor, "monitors": monitors}


def _present_app_on(monitor, monitors, is_fullscreen) -> dict:
    """Show the Framed window fullscreen on `monitor`.

    Leaves fullscreen first when it is on another display (a fullscreen or
    maximised window cannot be moved), moves, then goes fullscreen again.
    Returns {"moved", "fullscreen"}: what actually happened, even if a step failed.
    """
    state = {"moved": False, "fullscreen": bool(is_fullscreen)}
    try:
        if not webview.windows:
            return state
        win = webview.windows[0]

        def _geometry():
            return (int(getattr(win, "x", 0) or 0), int(getattr(win, "y", 0) or 0),
                    int(getattr(win, "width", 0) or 0), int(getattr(win, "height", 0) or 0))

        def _monitor_of(x, y, w, h):
            cx, cy = x + w // 2, y + h // 2
            return next((m for m in monitors
                         if m["x"] <= cx < m["x"] + m["w"] and m["y"] <= cy < m["y"] + m["h"]), None)

        if _monitor_of(*_geometry()) is monitor:
            if not is_fullscreen:                  # already on the right display
                win.toggle_fullscreen()
                state["fullscreen"] = True
            return state

        if is_fullscreen:
            win.toggle_fullscreen()
            state["fullscreen"] = False
            time.sleep(0.4)
        try:
            win.restore()                          # a maximised window cannot be moved
        except Exception:
            pass
        time.sleep(0.15)
        _, _, w, h = _geometry()
        win.move(monitor["x"] + max(0, (monitor["w"] - w) // 2),
                 monitor["y"] + max(0, (monitor["h"] - h) // 2))
        state["moved"] = True
        time.sleep(0.25)
        win.toggle_fullscreen()                    # fullscreens on the display the window is now on
        state["fullscreen"] = True
    except Exception as e:
        print(f"[Display] Could not move Framed: {e}")
    return state


def play_file(file_path, app_fullscreen, extra_args=None):
    """Start mpv on a file, honouring the dual-display setting.

    Returns (payload, http_status, Popen or None). Callers validate the path first.
    extra_args are added before the file (the Shows tab passes the title and subtitle options).
    """
    try:
        mpv = app_config.get("MPV_PATH") or "mpv"
        if not mpv_available():
            return {"status": "error", "message": "MPV not found. Check the path in Settings."}, 500, None
        plan = _dual_display_plan()
        args = [mpv]
        if plan:
            if app_config.get("MPV_FULLSCREEN", True):
                args.append("--fs")
            args += [f"--screen={plan['mpv_index']}", f"--fs-screen={plan['mpv_index']}"]
        args += list(extra_args or [])
        args.append(file_path)

        # Framed gets out of the way first, so mpv opens last and keeps the keyboard focus.
        state = {"moved": False, "fullscreen": app_fullscreen}
        if plan:
            state = _present_app_on(plan["app_monitor"], plan["monitors"], app_fullscreen)
        elif app_fullscreen and webview.windows:
            try:                                   # one display: a fullscreen Framed would cover mpv
                webview.windows[0].toggle_fullscreen()
                state["fullscreen"] = False
                time.sleep(0.35)
            except Exception:
                pass

        # List args + no shell: a quote in a filename can no longer become a command
        proc = subprocess.Popen(args, creationflags=CREATE_NO_WINDOW)
        return {"status": "success", "dual": bool(plan), "moved": state["moved"],
                "fullscreen": state["fullscreen"]}, 200, proc
    except FileNotFoundError:
        return {"status": "error", "message": "MPV not found. Check the path in Settings."}, 500, None
    except Exception as e:
        return {"status": "error", "message": str(e)}, 500, None


@app.route('/api/play', methods=['POST'])
def api_play():
    body = request.json or {}
    file_path = body.get('path')
    app_fullscreen = bool(body.get('app_fullscreen'))
    if not file_path or not _is_inside_library(file_path) or not os.path.exists(file_path):
        return jsonify({"status": "error", "message": "File is outside the library"}), 404
    payload, code, _proc = play_file(file_path, app_fullscreen)
    return jsonify(payload), code


@app.route('/api/folder', methods=['POST'])
def api_folder():
    folder_path = (request.json or {}).get('folder')
    if not folder_path or not _is_inside_library(folder_path) or not os.path.exists(folder_path):
        return jsonify({"status": "error"}), 404
    try:
        if os.name == 'nt':
            subprocess.Popen(['explorer', os.path.normpath(folder_path)], creationflags=CREATE_NO_WINDOW)
        else:
            subprocess.Popen(['xdg-open', folder_path])
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


def _rmtree_force(path):
    """Permanent delete that also removes read-only files (common on media drives)."""
    def _clear_and_retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_and_retry)
    else:
        shutil.rmtree(path, onerror=_clear_and_retry)


@app.route('/api/delete', methods=['POST'])
def api_delete():
    folder_path = (request.json or {}).get('folder')
    if not folder_path or not _is_inside_library(folder_path):
        return jsonify({"status": "error", "message": "Refusing to delete outside the library"}), 400
    if not os.path.isdir(folder_path):
        return jsonify({"status": "error", "message": "Folder not found"}), 404
    try:
        _rmtree_force(folder_path)
        with closing(get_db()) as conn:
            conn.execute('DELETE FROM movies WHERE folder = ?', (folder_path,))
            conn.commit()
        return jsonify({"status": "success"})
    except PermissionError:
        return jsonify({"status": "error",
                        "message": "A file in that folder is in use (is it still playing?). Close it and try again."}), 500
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/fullscreen', methods=['POST'])
def api_fullscreen():
    try:
        if webview.windows:
            webview.windows[0].toggle_fullscreen()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/shutdown', methods=['POST'])
def shutdown():
    func = request.environ.get('werkzeug.server.shutdown')
    if func is not None:
        func()
    else:
        os._exit(0)
    return jsonify({"status": "shutting down"})


shows.init(types.SimpleNamespace(
    config=app_config, app_dir=app_dir(), get_db=get_db, tmdb_get=_tmdb_get, probe=_probe_tech_specs,
    ffprobe_available=ffprobe_available, play_file=play_file, update_progress=update_progress,
    session=_session, run_scan=lambda: run_background_update()))
shows.register(app)


def start_flask():
    app.run(port=5000, debug=False, use_reloader=False, threaded=True)


def start_app():
    threading.Thread(target=start_flask, daemon=True).start()
    webview.create_window(
        title='Framed',
        url='http://127.0.0.1:5000',
        width=1280,
        height=800,
        background_color='#08080a'
    )
    # Blocks until the window is closed. Shutting down here (rather than from a
    # beforeunload beacon in the page) means refreshing no longer kills the app.
    webview.start()
    os._exit(0)


if __name__ == '__main__':
    start_app()
