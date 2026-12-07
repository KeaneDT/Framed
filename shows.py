"""TV shows for Framed: scanning, TMDB matching, episode catalogue, playback, delete. (No watch tracking.)

Design rules (see the plan doc):
  * The scan only READS the shows folder. It never renames, moves or deletes anything.
  * Library data (shows, TMDB episode catalogue, files on disk) lives in library.db and can be
    rebuilt. Manual fixes live in userdata.db and are never rebuilt or pruned.
  * Delete is per file (with empty-folder cleanup), takes ids from the page (never paths) and
    re-checks every path against the shows root.

app.py injects everything this module needs through init(ctx), so there is no import cycle.
"""
import datetime
import difflib
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from flask import jsonify, request, send_file

from namecore import RELEASE_TAG_RE, SUBTITLE_EXTENSIONS, VIDEO_EXTENSIONS, _norm_title, _split_video_ext
from showparse import (
    is_extra_path, is_partial, parse_episode, parse_show_name, season_from_dir, show_group_key,
)

CTX = None                      # set by init()
_lock = threading.RLock()       # guards library writes that must not interleave (scan vs delete)
_rev = {"n": 0}                 # bumped whenever shows data changes; the page polls it via /api/status

JUNK_DIR_LIMIT = 5 * 1024 * 1024   # a folder with no video and less than this left is "leftovers"
TEXT_SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt"}


# ======================================================================================
# Setup, config, databases
# ======================================================================================
def init(ctx):
    global CTX
    CTX = ctx
    init_dbs()


def cfg(key, default=None):
    return CTX.config.get(key, default)


def now() -> int:
    return int(time.time())


def bump():
    _rev["n"] += 1


def shows_root() -> Path:
    return Path(str(cfg("SHOWS_DIR", "")).strip() or ".").expanduser()


def root_online() -> bool:
    try:
        return bool(str(cfg("SHOWS_DIR", "")).strip()) and shows_root().is_dir()
    except OSError:
        return False


def abs_path(rel: str) -> str:
    return str(shows_root().joinpath(*[p for p in rel.split("/") if p]))


def inside_root(target) -> bool:
    """Path guard for everything destructive or executable: strictly inside the shows root."""
    try:
        root = shows_root().resolve()
        t = Path(target).resolve()
    except Exception:
        return False
    if t == root:
        return False
    try:
        return t.is_relative_to(root)
    except AttributeError:
        return str(t).startswith(str(root) + os.sep)


def _userdata_path() -> str:
    return os.path.join(CTX.app_dir, "userdata.db")


def lib():
    return CTX.get_db()


def user():
    conn = sqlite3.connect(_userdata_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


LIB_SCHEMA = """
CREATE TABLE IF NOT EXISTS shows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_key TEXT UNIQUE, title TEXT, year INTEGER, country TEXT,
    tmdb_id INTEGER, match_state TEXT DEFAULT 'pending', match_note TEXT DEFAULT '',
    status TEXT DEFAULT '', metadata JSON, has_poster INTEGER DEFAULT 0, has_backdrop INTEGER DEFAULT 0,
    folders TEXT DEFAULT '[]', first_seen_at INTEGER DEFAULT 0, last_scan_at INTEGER DEFAULT 0,
    catalogue_fetched_at INTEGER DEFAULT 0, last_file_seen_at INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS episodes (
    show_id INTEGER, season INTEGER, episode INTEGER, tmdb_episode_id INTEGER, title TEXT,
    overview TEXT, air_date TEXT, runtime INTEGER, still_path TEXT,
    PRIMARY KEY (show_id, season, episode)
);
CREATE TABLE IF NOT EXISTS episode_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT, show_id INTEGER, rel_path TEXT UNIQUE,
    size INTEGER DEFAULT 0, mtime INTEGER DEFAULT 0, kind TEXT, ref_kind TEXT,
    season INTEGER, ep_start INTEGER, ep_end INTEGER, abs_ep INTEGER, air_date TEXT,
    duration REAL DEFAULT 0, resolution TEXT DEFAULT '', audio TEXT DEFAULT '', hdr INTEGER DEFAULT 0,
    video_codec TEXT DEFAULT '', has_subs INTEGER DEFAULT 0, probed_at INTEGER DEFAULT 0, added_at INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_episode_files_show ON episode_files(show_id);
"""
USER_SCHEMA = """
-- userdata.db keeps only manual fixes now. Older watch tables in an existing file are left untouched and unused.
CREATE TABLE IF NOT EXISTS overrides (okey TEXT PRIMARY KEY, value TEXT);
"""
SCHEMA_VERSION = 1


def init_dbs():
    with closing(lib()) as c:
        c.executescript(LIB_SCHEMA)
        if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        c.commit()
    with closing(user()) as c:
        c.executescript(USER_SCHEMA)
        if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        c.commit()


def show_key_of(row) -> str:
    return f"tmdb:{row['tmdb_id']}" if row["tmdb_id"] else f"local:{row['group_key']}"


# ======================================================================================
# Scanning (read-only)
# ======================================================================================
def _walk_files(top: str):
    """Yield (abs_path, rel_parts_below_top, DirEntry stat) for every file under top."""
    stack = [(top, ())]
    while stack:
        path, parts = stack.pop()
        try:
            it = os.scandir(path)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append((e.path, parts + (e.name,)))
                    elif e.is_file(follow_symlinks=False):
                        yield e.path, parts + (e.name,), e.stat()
                except OSError:
                    continue


def collect_groups(root: Path):
    """Walk the shows folder and group video files into logical shows.

    Returns {group_key: {"title","year","country","folders":set,"files":[...]}}.
    A show can span several top-level folders (one pack per season); they merge by title.
    """
    groups = {}
    raw = []   # (top_name or None, abs_path, parts, size, mtime)
    try:
        entries = list(os.scandir(root))
    except OSError:
        return groups
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                if e.name.startswith((".", "$")):
                    continue
                for p, parts, st in _walk_files(e.path):
                    raw.append((e.name, p, parts, st.st_size, int(st.st_mtime)))
            elif e.is_file(follow_symlinks=False):
                raw.append((None, e.path, (e.name,), e.stat().st_size, int(e.stat().st_mtime)))
        except OSError:
            continue

    cutoff = time.time() - 120
    recent = []
    files = []
    for top, p, parts, size, mtime in raw:
        name = parts[-1]
        ext = os.path.splitext(name)[1].lower()
        if ext not in VIDEO_EXTENSIONS or is_partial(name):
            continue
        if any(part.startswith(".") for part in parts[:-1]):
            continue
        if mtime > cutoff:
            recent.append((p, size))
        files.append((top, p, parts, size, mtime))
    if recent:                      # a file still being written changes size between two looks
        time.sleep(0.5)
        unstable = set()
        for p, size in recent:
            try:
                if os.stat(p).st_size != size:
                    unstable.add(p)
            except OSError:
                unstable.add(p)
        files = [f for f in files if f[1] not in unstable]

    for top, p, parts, size, mtime in files:
        if top is None:
            name_info = parse_show_name(parts[-1])
            sub_parts = parts
        else:
            name_info = parse_show_name(top)
            sub_parts = parts
        title = name_info.title or (top or os.path.splitext(parts[-1])[0])
        key = show_group_key(name_info) or _norm_title(title)
        g = groups.setdefault(key, {"title": title, "year": name_info.year, "country": name_info.country,
                                    "folders": set(), "files": [], "years": set()})
        if name_info.year:
            g["years"].add(name_info.year)
            g["year"] = g["year"] or name_info.year
        if top:
            g["folders"].add(top)
        g["files"].append(_describe_file(root, top, p, sub_parts, size, mtime, name_info))
    # shows that are the same title but one folder carries a year and the others do not -> merge
    merged = {}
    for key, g in groups.items():
        year = g["year"]
        k2 = f"{key}|{year}" if year else key
        if k2 in merged:
            m = merged[k2]
            m["folders"] |= g["folders"]
            m["files"] += g["files"]
        else:
            merged[k2] = g
    yeared = {}
    for k2, g in merged.items():
        if g["year"]:
            yeared.setdefault(show_group_key_from(k2), []).append(k2)
    for k2 in list(merged):
        base = k2
        if "|" not in k2 and base in yeared and len(yeared[base]) == 1:
            target = merged[yeared[base][0]]
            target["folders"] |= merged[k2]["folders"]
            target["files"] += merged[k2]["files"]
            del merged[k2]
    return merged


def show_group_key_from(k: str) -> str:
    return k.split("|")[0]


def _describe_file(root, top, abs_p, parts, size, mtime, name_info):
    rel = os.path.relpath(abs_p, root).replace("\\", "/")
    below_top = parts[1:] if False else parts          # parts are already relative to the top folder
    dir_parts = list(below_top[:-1])
    filename = below_top[-1]
    parent_season = None
    for d in reversed(dir_parts):
        s = season_from_dir(d)
        if s is not None:
            parent_season = s
            break
    if parent_season is None and top and len(name_info.seasons) == 1:
        parent_season = name_info.seasons[0]
    extra = is_extra_path(tuple(dir_parts) + (filename,))
    ref = None if extra else parse_episode(filename, parent_season)
    d = {"rel": rel, "size": size, "mtime": mtime, "name": filename, "kind": "episode", "ref_kind": None,
         "season": parent_season, "ep_start": None, "ep_end": None, "abs_ep": None, "air_date": None}
    if extra:
        d["kind"] = "extra"
    elif ref is None:
        d["kind"] = "unmatched"
    elif ref.kind == "se":
        d.update(ref_kind="se", season=ref.season, ep_start=ref.ep_start, ep_end=ref.ep_end,
                 kind="special" if ref.season == 0 else "episode")
    elif ref.kind == "date":
        d.update(ref_kind="date", air_date=ref.date, season=None)
    elif ref.kind == "abs":
        d.update(ref_kind="abs", abs_ep=ref.ep_start, season=None)
    return d


def scan(progress=None):
    """Scan the shows folder, update library.db, match new shows on TMDB, fetch catalogues."""
    if not root_online():
        return {"offline": True, "shows": 0, "files": 0, "matched": 0}
    progress = progress or CTX.update_progress
    progress.update({"phase": "Scanning shows", "done": 0, "total": 0, "label": ""})
    root = shows_root()
    groups = collect_groups(root)
    ts = now()
    stats = {"offline": False, "shows": len(groups), "files": 0, "matched": 0, "needs_match": 0, "errors": []}
    to_resolve = []

    with _lock, closing(lib()) as c:
        known = {r["group_key"]: r for r in c.execute("SELECT * FROM shows")}
        seen_ids = set()
        for gk, g in groups.items():
            row = known.get(gk)
            if row is None:
                cur = c.execute(
                    "INSERT INTO shows (group_key, title, year, country, folders, first_seen_at, last_scan_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (gk, g["title"], g["year"], g["country"], json.dumps(sorted(g["folders"])), ts, ts))
                sid = cur.lastrowid
            else:
                sid = row["id"]
                c.execute("UPDATE shows SET folders=?, last_scan_at=?, year=COALESCE(year, ?) WHERE id=?",
                          (json.dumps(sorted(g["folders"])), ts, g["year"], sid))
            seen_ids.add(sid)
            existing = {r["rel_path"]: r for r in c.execute("SELECT * FROM episode_files WHERE show_id=?", (sid,))}
            keep = set()
            for f in g["files"]:
                path = abs_path(f["rel"])
                if not os.path.exists(path):       # deleted since the walk: never resurrect it
                    continue
                keep.add(f["rel"])
                old = existing.get(f["rel"])
                same = old is not None and old["size"] == f["size"] and old["mtime"] == f["mtime"]
                has_subs = 1 if _has_sidecar_subs(path) else 0
                if old is None:
                    c.execute(
                        "INSERT OR REPLACE INTO episode_files (show_id, rel_path, size, mtime, kind, ref_kind, season, "
                        "ep_start, ep_end, abs_ep, air_date, has_subs, added_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, f["rel"], f["size"], f["mtime"], f["kind"], f["ref_kind"], f["season"], f["ep_start"],
                         f["ep_end"], f["abs_ep"], f["air_date"], has_subs, ts))
                else:
                    c.execute(
                        "UPDATE episode_files SET show_id=?, size=?, mtime=?, kind=?, ref_kind=?, season=?, ep_start=?, "
                        "ep_end=?, abs_ep=?, air_date=?, has_subs=?" + ("" if same else ", probed_at=0, duration=0") +
                        " WHERE id=?",
                        (sid, f["size"], f["mtime"], f["kind"], f["ref_kind"], f["season"], f["ep_start"], f["ep_end"],
                         f["abs_ep"], f["air_date"], has_subs, old["id"]))
            for rel, old in existing.items():
                if rel not in keep:
                    c.execute("DELETE FROM episode_files WHERE id=?", (old["id"],))
            if keep:
                c.execute("UPDATE shows SET last_file_seen_at=? WHERE id=?", (ts, sid))
            stats["files"] += len(keep)
        # files of shows that disappeared from the walk (folder renamed or deleted outside Framed)
        for gk, row in known.items():
            if row["id"] not in seen_ids:
                c.execute("DELETE FROM episode_files WHERE show_id=?", (row["id"],))
        c.commit()
        to_resolve = [r["id"] for r in c.execute("SELECT id FROM shows ORDER BY title COLLATE NOCASE")]

    # TMDB: match unmatched shows, refresh stale catalogues
    total = len(to_resolve)
    for i, sid in enumerate(to_resolve):
        with closing(lib()) as c:
            row = c.execute("SELECT * FROM shows WHERE id=?", (sid,)).fetchone()
            nfiles = c.execute("SELECT COUNT(*) FROM episode_files WHERE show_id=?", (sid,)).fetchone()[0]
        if row is None:
            continue
        progress.update({"phase": "Matching shows", "done": i + 1, "total": total, "label": row["title"]})
        if nfiles == 0:
            continue                                # archived: nothing to match or refresh
        try:
            ensure_match_and_catalogue(sid)
        except Exception as e:                       # one bad show must never abort the scan
            stats["errors"].append(f"{row['title']}: {e}")
    _dedupe_by_tmdb()
    with _lock, closing(lib()) as c:
        for r in c.execute("SELECT id FROM shows"):
            _resolve_file_refs(c, r["id"])
        c.commit()
        stats["matched"] = c.execute("SELECT COUNT(*) FROM shows WHERE tmdb_id IS NOT NULL").fetchone()[0]
        stats["needs_match"] = c.execute("SELECT COUNT(*) FROM shows WHERE match_state='needs_match'").fetchone()[0]
        _prune_stale_shows(c)
        c.commit()
    bump()
    kick_probe()
    return stats


def _has_sidecar_subs(path: str) -> bool:
    return bool(find_sidecars(path, subs_only=True))


def find_sidecars(video_path: str, subs_only=False):
    """Files that belong to one video: subtitles and .nfo sharing its name, plus Subs/<name>/ items."""
    p = Path(video_path)
    stem = p.stem
    found = []
    try:
        for sib in p.parent.iterdir():
            if sib == p:
                continue
            ext = sib.suffix.lower()
            if sib.is_file() and sib.name.startswith(stem) and (
                    ext in SUBTITLE_EXTENSIONS or (not subs_only and ext == ".nfo")):
                found.append(sib)
            elif sib.is_dir() and sib.name.lower() in ("subs", "sub", "subtitles"):
                for item in sib.iterdir():
                    if item.name == stem or item.name.startswith(stem + ".") or item.name.startswith(stem):
                        found.append(item)
    except OSError:
        pass
    return found


def _prune_stale_shows(c):
    """Forget shows that have had no files for 30 days."""
    cutoff = now() - 30 * 86400
    for r in c.execute("SELECT * FROM shows WHERE last_file_seen_at < ?", (cutoff,)).fetchall():
        n = c.execute("SELECT COUNT(*) FROM episode_files WHERE show_id=?", (r["id"],)).fetchone()[0]
        if n == 0:
            c.execute("DELETE FROM episodes WHERE show_id=?", (r["id"],))
            c.execute("DELETE FROM shows WHERE id=?", (r["id"],))


def _dedupe_by_tmdb():
    """Two show rows with the same TMDB id (e.g. a folder was renamed) become one."""
    with _lock, closing(lib()) as c:
        dup = c.execute("SELECT tmdb_id FROM shows WHERE tmdb_id IS NOT NULL GROUP BY tmdb_id HAVING COUNT(*)>1").fetchall()
        for d in dup:
            rows = c.execute("SELECT s.*, (SELECT COUNT(*) FROM episode_files f WHERE f.show_id=s.id) AS n "
                             "FROM shows s WHERE tmdb_id=? ORDER BY n DESC, first_seen_at ASC", (d["tmdb_id"],)).fetchall()
            keep, rest = rows[0], rows[1:]
            for r in rest:
                c.execute("UPDATE episode_files SET show_id=? WHERE show_id=?", (keep["id"], r["id"]))
                c.execute("DELETE FROM episodes WHERE show_id=?", (r["id"],))
                c.execute("DELETE FROM shows WHERE id=?", (r["id"],))
        c.commit()


def _resolve_file_refs(c, show_id):
    """Turn date-based and absolute-numbered file refs into (season, episode) using the catalogue."""
    eps = c.execute("SELECT season, episode, air_date FROM episodes WHERE show_id=? ORDER BY season, episode",
                    (show_id,)).fetchall()
    if not eps:
        return
    by_date = {e["air_date"]: (e["season"], e["episode"]) for e in eps if e["air_date"]}
    flat = [(e["season"], e["episode"]) for e in eps if e["season"] > 0]
    for f in c.execute("SELECT * FROM episode_files WHERE show_id=? AND ref_kind IN ('date','abs')", (show_id,)):
        target = None
        if f["ref_kind"] == "date":
            target = by_date.get(f["air_date"])
        elif f["ref_kind"] == "abs" and f["abs_ep"] and 0 < f["abs_ep"] <= len(flat):
            target = flat[f["abs_ep"] - 1]
        if target:
            c.execute("UPDATE episode_files SET season=?, ep_start=?, ep_end=?, kind='episode' WHERE id=?",
                      (target[0], target[1], target[1], f["id"]))
    # manual file overrides win over everything
    with closing(user()) as u:
        ov = {r["okey"]: r["value"] for r in u.execute("SELECT * FROM overrides WHERE okey LIKE 'file:%'")}
    for f in c.execute("SELECT * FROM episode_files WHERE show_id=?", (show_id,)):
        v = ov.get("file:" + f["rel_path"])
        if v:
            try:
                s, e = [int(x) for x in v.split(",")]
                c.execute("UPDATE episode_files SET season=?, ep_start=?, ep_end=?, kind=? WHERE id=?",
                          (s, e, e, "special" if s == 0 else "episode", f["id"]))
            except ValueError:
                pass


# ======================================================================================
# Probing (background, lazy)
# ======================================================================================
_probe_state = {"running": False}


def kick_probe():
    if _probe_state["running"] or not CTX.ffprobe_available():
        return
    _probe_state["running"] = True
    threading.Thread(target=_probe_worker, daemon=True).start()


def _probe_worker():
    try:
        while True:
            with closing(lib()) as c:
                rows = c.execute("SELECT id, rel_path FROM episode_files WHERE probed_at=0 AND kind IN "
                                 "('episode','special','unmatched') LIMIT 24").fetchall()
            if not rows:
                break
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(lambda r: (r["id"], CTX.probe(Path(abs_path(r["rel_path"])))), rows))
            with closing(lib()) as c:
                for fid, s in results:
                    c.execute("UPDATE episode_files SET duration=?, resolution=?, audio=?, hdr=?, video_codec=?, "
                              "probed_at=? WHERE id=?",
                              (float(s.get("duration") or 0), s.get("resolution", ""), s.get("audio", ""),
                               1 if s.get("hdr") else 0, s.get("video_codec", ""), now(), fid))
                    if s.get("has_embedded_subs"):
                        c.execute("UPDATE episode_files SET has_subs=1 WHERE id=?", (fid,))
                c.commit()
            bump()
    except Exception as e:
        print(f"[Shows] probe worker stopped: {e}")
    finally:
        _probe_state["running"] = False


# ======================================================================================
# TMDB: matching and catalogue
# ======================================================================================
def tmdb_ready() -> bool:
    key = cfg("TMDB_API_KEY")
    return bool(key) and key != "YOUR_TMDB_API_KEY_HERE"


def _title_ratio(a, b):
    return difflib.SequenceMatcher(None, _norm_title(a), _norm_title(b)).ratio()


def tmdb_search_tv(title, year=None):
    params = {"query": title, "include_adult": "false"}
    if year:
        params["first_air_date_year"] = year
    return CTX.tmdb_get("/search/tv", **params).get("results") or []


def choose_match(title, year, country, search=tmdb_search_tv):
    """Return (tmdb_result | None, note). Ambiguous or weak results return None and a reason."""
    variants = [title]
    stripped = re.sub(r"\s+(US|UK|AU|CA|NZ)$", "", title, flags=re.I)
    if stripped != title:
        variants.append(stripped)
        country = country or title[len(stripped):].strip().upper()
    if "-" in title:
        variants.append(title.replace("-", " "))
    found = {}
    for q in variants:
        for yr in ([year, None] if year else [None]):
            try:
                for r in search(q, yr):
                    found[r["id"]] = r
            except Exception as e:
                raise RuntimeError(f"TMDB search failed: {e}")
            if found:
                break
        if found:
            break
    cands = []
    for r in found.values():
        ratio = max(_title_ratio(v, r.get("name") or "") for v in variants + [title]) \
            if r.get("name") else 0
        ratio = max(ratio, max(_title_ratio(v, r.get("original_name") or "") for v in variants))
        if ratio >= 0.88:
            cands.append((ratio, r))
    if not cands:
        return None, "No confident TMDB match"
    cands.sort(key=lambda c: (-round(c[0], 2), -(c[1].get("popularity") or 0)))
    top = [c for c in cands if c[0] >= cands[0][0] - 0.02]
    if len(top) == 1:
        return top[0][1], ""
    if year:
        by_year = [c for c in top if (c[1].get("first_air_date") or "")[:4] == str(year)]
        if len(by_year) == 1:
            return by_year[0][1], ""
    if country:
        by_country = [c for c in top if country in (c[1].get("origin_country") or [])]
        if len(by_country) == 1:
            return by_country[0][1], ""
    if (top[0][1].get("popularity") or 0) >= 3 * max(top[1][1].get("popularity") or 0, 0.0001):
        return top[0][1], ""
    return None, "Several shows share this title"


def ensure_match_and_catalogue(show_id, force_catalogue=False):
    if not tmdb_ready():
        return
    with closing(lib()) as c:
        row = c.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
    with closing(user()) as u:
        ov = u.execute("SELECT value FROM overrides WHERE okey=?", ("show:" + row["group_key"],)).fetchone()
    tmdb_id = row["tmdb_id"]
    if ov:
        tmdb_id = int(ov["value"])
        state = "manual"
    else:
        state = row["match_state"]
    if not tmdb_id and state != "needs_match":
        result, note = choose_match(row["title"], row["year"], row["country"])
        with _lock, closing(lib()) as c:
            if result:
                c.execute("UPDATE shows SET tmdb_id=?, match_state='matched', match_note='' WHERE id=?",
                          (result["id"], show_id))
                tmdb_id, state = result["id"], "matched"
            else:
                c.execute("UPDATE shows SET match_state='needs_match', match_note=? WHERE id=?", (note, show_id))
            c.commit()
    elif ov and row["tmdb_id"] != tmdb_id:
        with _lock, closing(lib()) as c:
            c.execute("UPDATE shows SET tmdb_id=?, match_state='manual', catalogue_fetched_at=0 WHERE id=?",
                      (tmdb_id, show_id))
            c.commit()
        row = dict(row, tmdb_id=tmdb_id, catalogue_fetched_at=0)
    if not tmdb_id:
        return
    with closing(lib()) as c:
        row = c.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
    if force_catalogue or _catalogue_stale(row):
        fetch_catalogue(show_id, tmdb_id)


def _catalogue_stale(row) -> bool:
    age = now() - (row["catalogue_fetched_at"] or 0)
    if not row["catalogue_fetched_at"]:
        return True
    status = (row["status"] or "").lower()
    if status in ("ended", "canceled", "cancelled"):
        return age > 30 * 86400
    return age > 86400


def _certification(d):
    by = {r.get("iso_3166_1"): r.get("rating") for r in (d.get("content_ratings", {}) or {}).get("results", []) or []}
    for cc in ("US", "GB", "AU", "SG"):
        if by.get(cc):
            return by[cc]
    return ""


def fetch_catalogue(show_id, tmdb_id):
    """Fetch show details and every season's episode list from TMDB and store them."""
    d = CTX.tmdb_get(f"/tv/{tmdb_id}", append_to_response="content_ratings,aggregate_credits,videos,external_ids")
    season_numbers = [s["season_number"] for s in d.get("seasons") or []]
    episodes = []

    def take(sd):
        for e in (sd or {}).get("episodes") or []:
            episodes.append((e.get("season_number"), e.get("episode_number"), e.get("id"), e.get("name") or "",
                             e.get("overview") or "", e.get("air_date") or "", e.get("runtime") or 0,
                             e.get("still_path") or ""))

    for i in range(0, len(season_numbers), 18):          # TMDB allows up to 20 appended items per request
        chunk = season_numbers[i:i + 18]
        try:
            r = CTX.tmdb_get(f"/tv/{tmdb_id}", append_to_response=",".join(f"season/{n}" for n in chunk))
            got = [r.get(f"season/{n}") for n in chunk]
            if not all(got):
                raise ValueError("missing appended season")
            for sd in got:
                take(sd)
        except Exception:
            for n in chunk:                                # fall back to one request per season
                take(CTX.tmdb_get(f"/tv/{tmdb_id}/season/{n}"))

    creators = [p["name"] for p in d.get("created_by") or []]
    cast = sorted((d.get("aggregate_credits", {}) or {}).get("cast") or [],
                  key=lambda p: -(p.get("total_episode_count") or 0))[:10]
    videos = (d.get("videos", {}) or {}).get("results", []) or []
    trailer = next((f"https://www.youtube.com/watch?v={v['key']}" for v in videos
                    if v.get("type") == "Trailer" and v.get("site") == "YouTube"), None)
    nxt = d.get("next_episode_to_air") or {}
    meta = {
        "tmdb_id": tmdb_id, "overview": d.get("overview") or "No synopsis available.",
        "tagline": d.get("tagline") or "", "genres": [g["name"] for g in d.get("genres") or []],
        "rating": d.get("vote_average") or 0, "vote_count": d.get("vote_count") or 0,
        "status": d.get("status") or "", "first_air_date": d.get("first_air_date") or "",
        "last_air_date": d.get("last_air_date") or "", "creators": creators,
        "cast": [p["name"] for p in cast], "networks": [n["name"] for n in d.get("networks") or []],
        "certification": _certification(d), "trailer_url": trailer,
        "imdb_id": (d.get("external_ids") or {}).get("imdb_id") or "",
        "number_of_seasons": d.get("number_of_seasons") or 0, "number_of_episodes": d.get("number_of_episodes") or 0,
        "origin_country": d.get("origin_country") or [], "name": d.get("name") or "",
        "next_episode": {"season": nxt.get("season_number"), "episode": nxt.get("episode_number"),
                         "air_date": nxt.get("air_date")} if nxt else None,
    }
    first = (d.get("first_air_date") or "")[:4]
    art = os.path.join(CTX.app_dir, "cache", "shows", str(tmdb_id))
    os.makedirs(art, exist_ok=True)
    flags = {}
    for kind, key, width in (("poster", "poster_path", "w500"), ("backdrop", "backdrop_path", "w1280")):
        remote = d.get(key)
        flags[kind] = 0
        if not remote:
            continue
        target = os.path.join(art, kind + ".jpg")
        if os.path.exists(target) and now() - os.path.getmtime(target) < 30 * 86400:
            flags[kind] = 1
            continue
        try:
            img = CTX.session.get(f"https://image.tmdb.org/t/p/{width}{remote}", timeout=20)
            img.raise_for_status()
            with open(target, "wb") as fh:
                fh.write(img.content)
            flags[kind] = 1
        except Exception as e:
            print(f"[Shows] {kind} download failed for {d.get('name')}: {e}")
            flags[kind] = 1 if os.path.exists(target) else 0
    with _lock, closing(lib()) as c:
        c.execute("DELETE FROM episodes WHERE show_id=?", (show_id,))
        c.executemany("INSERT OR REPLACE INTO episodes (show_id, season, episode, tmdb_episode_id, title, overview, "
                      "air_date, runtime, still_path) VALUES (?,?,?,?,?,?,?,?,?)",
                      [(show_id,) + e for e in episodes if e[0] is not None and e[1] is not None])
        c.execute("UPDATE shows SET metadata=?, status=?, catalogue_fetched_at=?, has_poster=?, has_backdrop=?, "
                  "year=COALESCE(?, year), title=? WHERE id=?",
                  (json.dumps(meta), meta["status"], now(), flags["poster"], flags["backdrop"],
                   int(first) if first.isdigit() else None, d.get("name") or "", show_id))
        _resolve_file_refs(c, show_id)
        c.commit()
    bump()


# ======================================================================================
# Views: episode rows
# ======================================================================================
def _today() -> str:
    return datetime.date.today().isoformat()


def _ranges(nums):
    out, nums = [], sorted(nums)
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f"E{nums[i]:02d}" if i == j else f"E{nums[i]:02d}-E{nums[j]:02d}")
        i = j + 1
    return ", ".join(out)


def build_view(show, cat, files, include_rows=True):
    """Join the TMDB catalogue and the files on disk for one show (no watch tracking)."""
    today = _today()
    cat_map = {(e["season"], e["episode"]): e for e in cat}
    file_by_ep, multi_tail = {}, set()
    for f in files:
        if f["kind"] in ("episode", "special") and f["season"] is not None and f["ep_start"] is not None:
            hi = f["ep_end"] or f["ep_start"]
            for e in range(f["ep_start"], hi + 1):
                file_by_ep[(f["season"], e)] = f
                if e != f["ep_start"]:
                    multi_tail.add((f["season"], e))
    keys = set(cat_map) | set(file_by_ep)

    seasons = {}
    for k in sorted(keys):
        if k in multi_tail:
            continue
        s, e = k
        f = file_by_ep.get(k)
        cr = cat_map.get(k)
        hi = (f["ep_end"] or e) if f else e
        air = cr["air_date"] if cr else ""
        aired = bool(air) and air <= today
        if f:
            state = "present"
        elif cr and not aired:
            state = "unaired"
        else:
            state = "missing"
        title = cr["title"] if cr else (os.path.splitext(f["rel_path"].rsplit("/", 1)[-1])[0] if f else f"Episode {e}")
        if f and hi > e and cr:
            titles = [cat_map.get((s, x), {}).get("title") for x in range(e, hi + 1)]
            title = " / ".join(t for t in titles if t) or title
        seasons.setdefault(s, []).append({
            "season": s, "episode": e, "ep_end": hi, "title": title,
            "overview": (cr["overview"] if cr else "") or "", "air_date": air or "",
            "runtime": (cr["runtime"] if cr else 0) or 0, "has_still": bool(cr and cr["still_path"]),
            "state": state, "aired": aired, "in_catalogue": bool(cr),
            "file": ({"id": f["id"], "size": f["size"], "resolution": f["resolution"], "audio": f["audio"],
                      "hdr": bool(f["hdr"]), "has_subs": bool(f["has_subs"]), "duration": f["duration"],
                      "name": f["rel_path"].rsplit("/", 1)[-1]} if f else None),
        })

    season_out = []
    for s in sorted(seasons):
        rows = seasons[s]
        season_out.append({
            "season": s, "is_special": s == 0, "episodes": rows if include_rows else [],
            "count": len(rows), "in_library": sum(1 for r in rows if r["state"] == "present"),
            "missing": sum(1 for r in rows if r["state"] == "missing"),
        })

    # what Play opens: the first episode on disk, in order (regular seasons before specials)
    present = sorted((r for rows in seasons.values() for r in rows if r["state"] == "present"),
                     key=lambda r: (r["season"] == 0, r["season"], r["episode"]))
    first = ({"season": present[0]["season"], "episode": present[0]["episode"], "title": present[0]["title"],
              "file_id": present[0]["file"]["id"]} if present else None)
    return {"seasons": season_out, "first_episode": first}


def _load_show_inputs(c, show):
    cat = [dict(r) for r in c.execute("SELECT * FROM episodes WHERE show_id=?", (show["id"],))]
    files = [dict(r) for r in c.execute("SELECT * FROM episode_files WHERE show_id=?", (show["id"],))]
    return cat, files


def _show_head(show, files):
    meta = {}
    try:
        meta = json.loads(show["metadata"]) if show["metadata"] else {}
    except Exception:
        meta = {}
    return {
        "id": show["id"], "show_key": show_key_of(show), "title": show["title"], "year": show["year"],
        "tmdb_id": show["tmdb_id"], "match_state": show["match_state"], "match_note": show["match_note"] or "",
        "has_poster": bool(show["has_poster"]), "has_backdrop": bool(show["has_backdrop"]),
        "status": show["status"] or "", "first_seen_at": show["first_seen_at"], "metadata": meta,
        "folders": json.loads(show["folders"] or "[]"),
    }


def _downloaded_seconds(cat, files):
    """Total running time of the episode files on disk. Falls back to the catalogue runtime (or 45 min) per
    episode when a file's duration is unknown (for example when ffprobe is not installed)."""
    runtimes = sorted(e["runtime"] for e in cat if e.get("runtime"))
    typical = (runtimes[len(runtimes) // 2] * 60) if runtimes else 45 * 60
    total = 0
    for f in files:
        if f["kind"] not in ("episode", "special", "unmatched"):
            continue
        d = f.get("duration") or 0
        if not d:
            span = ((f.get("ep_end") or f.get("ep_start") or 1) - (f.get("ep_start") or 1) + 1) if f.get("ep_start") else 1
            d = typical * max(span, 1)
        total += d
    return int(total)


_RES_IN_NAME = re.compile(r"(?<![0-9a-z])(2160|1440|1080|720|576|480)[pi](?![a-z])", re.I)


def _dominant_resolution(files):
    """The quality label for a show card: the most common probed resolution among the files on disk,
    or the one written in the file names when ffprobe has not run."""
    from collections import Counter
    seen = Counter()
    for f in files:
        if f["kind"] not in ("episode", "special", "unmatched"):
            continue
        r = (f.get("resolution") or "").strip()
        if not r or r.lower() == "unknown":
            m = _RES_IN_NAME.search(f.get("rel_path") or "")
            r = f"{m.group(1)}p" if m else ""
        if r:
            seen[r] += 1
    return seen.most_common(1)[0][0] if seen else ""


def list_shows():
    out = []
    with closing(lib()) as c:
        for show in c.execute("SELECT * FROM shows ORDER BY title COLLATE NOCASE").fetchall():
            cat, files = _load_show_inputs(c, show)
            n_files = sum(1 for f in files if f["kind"] in ("episode", "special", "unmatched"))
            if n_files == 0:
                continue                      # nothing on disk: not shown any more
            head = _show_head(show, files)
            head["metadata"] = {k: head["metadata"].get(k) for k in
                                ("genres", "rating", "certification", "status", "number_of_seasons", "next_episode")}
            head.update(files_present=n_files,
                        total_size=sum(f["size"] for f in files),
                        total_seconds=_downloaded_seconds(cat, files),
                        resolution=_dominant_resolution(files))
            head["seasons_in_library"] = sorted({f["season"] for f in files if f["season"]})
            out.append(head)
    return out


def show_detail(show_id):
    with closing(lib()) as c:
        show = c.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
        if not show:
            return None
        cat, files = _load_show_inputs(c, show)
        view = build_view(show, cat, files)
        head = _show_head(show, files)
    head.update(view)
    head["extras"] = [{"id": f["id"], "name": f["rel_path"].rsplit("/", 1)[-1], "size": f["size"]}
                      for f in files if f["kind"] == "extra"]
    head["unmatched_files"] = [{"id": f["id"], "name": f["rel_path"].rsplit("/", 1)[-1], "size": f["size"],
                                "duration": f["duration"], "resolution": f["resolution"]}
                               for f in files if f["kind"] == "unmatched"]
    head["files_present"] = sum(1 for f in files if f["kind"] in ("episode", "special", "unmatched"))
    head["total_size"] = sum(f["size"] for f in files)
    head["release_hint"] = any(_looks_like_release(f["rel_path"]) for f in files)
    head["catalogue"] = bool(cat)
    return head


def _looks_like_release(rel: str) -> bool:
    top = rel.split("/")[0] if "/" in rel else rel
    return bool(RELEASE_TAG_RE.search(re.sub(r"[._]", " ", top))) or "[" in top


def _sub_args(path):
    args = []
    seen = 0
    for sc in find_sidecars(path, subs_only=True):
        items = [sc] if sc.is_file() else [x for x in sc.iterdir() if x.is_file()]
        for it in items:
            if it.suffix.lower() in TEXT_SUB_EXTS and seen < 12:
                args.append(f"--sub-file={it}")
                seen += 1
    if args:
        args.append("--slang=en,eng")
    return args


def play_episode(file_id, app_fullscreen=False):
    """Open one episode in mpv. Nothing is tracked: no progress, no resume, no watched state."""
    with closing(lib()) as c:
        f = c.execute("SELECT * FROM episode_files WHERE id=?", (file_id,)).fetchone()
        show = c.execute("SELECT * FROM shows WHERE id=?", (f["show_id"],)).fetchone() if f else None
        ep = c.execute("SELECT title FROM episodes WHERE show_id=? AND season=? AND episode=?",
                       (f["show_id"], f["season"], f["ep_start"])).fetchone() if f and f["season"] is not None else None
    if not f or not show:
        return {"status": "error", "message": "That episode is no longer in the library."}, 404
    path = abs_path(f["rel_path"])
    if not inside_root(path) or not os.path.exists(path):
        return {"status": "error", "message": "File not found. Is the drive connected?"}, 404
    label = show["title"]
    if f["season"] is not None:
        label += f" - S{f['season']:02d}E{f['ep_start']:02d}" + (f"-E{f['ep_end']:02d}" if (f['ep_end'] or 0) > f['ep_start'] else "")
        if ep and ep["title"]:
            label += f" - {ep['title']}"
    extra = [f"--force-media-title={label}"] + _sub_args(path)
    payload, code, proc = CTX.play_file(path, app_fullscreen, extra)
    return payload, code


# ======================================================================================
# Delete
# ======================================================================================
def _force_remove(path: Path):
    def _retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.is_dir():
        if hasattr(shutil.rmtree, "__wrapped__") or True:
            try:
                shutil.rmtree(path, onexc=_retry)
            except TypeError:
                shutil.rmtree(path, onerror=_retry)
    else:
        try:
            path.unlink()
        except PermissionError:
            os.chmod(path, stat.S_IWRITE)
            path.unlink()


def _subtree(path: Path, exclude):
    """All files under path, with sizes, minus anything in exclude."""
    out = []
    for dp, _dn, fn in os.walk(path):
        for n in fn:
            p = Path(dp) / n
            if str(p) in exclude:
                continue
            try:
                out.append((p, p.stat().st_size))
            except OSError:
                out.append((p, 0))
    return out


def plan_prune(start_dirs, removed):
    """Which folders become removable once `removed` files are gone, and what leftovers go with them.

    A folder is removable when nothing in it is a video file and under 5 MB is left. The walk climbs
    from each start dir to its parent and stops at the shows root or at the first folder worth keeping.
    """
    root = shows_root().resolve()
    removed = {str(p) for p in removed}
    dirs, leftovers, seen = [], [], set()
    for d in sorted({Path(x) for x in start_dirs}, key=lambda p: -len(p.parts)):
        cur = d
        while True:
            try:
                rc = cur.resolve()
            except OSError:
                break
            if rc == root or not str(rc).startswith(str(root) + os.sep) or str(cur) in seen:
                break
            if not cur.is_dir():
                cur = cur.parent
                continue
            rest = _subtree(cur, removed)
            if any(p.suffix.lower() in VIDEO_EXTENSIONS and not is_partial(p.name) for p, _ in rest) \
                    or sum(s for _, s in rest) >= JUNK_DIR_LIMIT:
                break
            if any(is_partial(p.name) for p, _ in rest):
                break
            seen.add(str(cur))
            dirs.append(cur)
            leftovers += [(p, s) for p, s in rest]
            removed |= {str(p) for p, _ in rest}
            cur = cur.parent
    return dirs, leftovers


def _collect_targets(scope, show_id, file_id=None, season=None):
    """Return (show_row, [file rows]) for a delete scope, computed from the database only."""
    with closing(lib()) as c:
        show = c.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
        if not show:
            return None, []
        files = [dict(r) for r in c.execute("SELECT * FROM episode_files WHERE show_id=?", (show_id,))]
    if scope == "episode":
        files = [f for f in files if f["id"] == file_id]
    elif scope == "season":
        files = [f for f in files if f["season"] == season and f["kind"] in ("episode", "special", "extra")]
    elif scope == "show":
        pass
    else:
        files = []
    return show, files


def delete_preview(scope, show_id, file_id=None, season=None):
    show, files = _collect_targets(scope, show_id, file_id, season)
    if not show:
        return {"status": "error", "message": "Show not found"}, 404
    paths, items, total = [], [], 0
    for f in files:
        p = Path(abs_path(f["rel_path"]))
        if not inside_root(p):
            return {"status": "error", "message": "Refusing to touch a path outside the shows folder."}, 400
        extra = find_sidecars(str(p))
        paths.append(p)
        size = f["size"] + sum(x.stat().st_size for x in extra if x.is_file())
        total += size
        items.append({"name": f["rel_path"], "size": size})
        paths += extra
    dirs_to_check = {p.parent for p in paths}
    dirs, leftovers = plan_prune(dirs_to_check, paths)
    release = any(_looks_like_release(f["rel_path"]) for f in files) or any(
        is_partial(x.name) for d in dirs_to_check if d.is_dir() for x in d.iterdir() if x.is_file())
    return {"status": "ok", "scope": scope, "show_id": show_id, "title": show["title"], "count": len(files),
            "files": items[:200], "size": total + sum(s for _, s in leftovers),
            "leftover_count": len(leftovers),
            "leftover_size": sum(s for _, s in leftovers),
            "folders_removed": [str(d.name) for d in dirs], "release_hint": release}, 200


def delete_execute(scope, show_id, file_id=None, season=None):
    show, files = _collect_targets(scope, show_id, file_id, season)
    if not show:
        return {"status": "error", "message": "Show not found"}, 404
    if not files and scope != "show":
        return {"status": "error", "message": "Nothing to delete."}, 404
    targets = []
    for f in files:
        p = Path(abs_path(f["rel_path"]))
        if not inside_root(p):
            return {"status": "error", "message": "Refusing to delete outside the shows folder."}, 400
        targets.append((f, p))
    freed, deleted, error = 0, 0, ""
    parents = set()
    with _lock:
        for f, p in targets:
            try:
                sidecars = find_sidecars(str(p))
                if p.exists():
                    _force_remove(p)
                for sc in sidecars:
                    if sc.exists() and inside_root(sc):
                        _force_remove(sc)
                with closing(lib()) as c:
                    c.execute("DELETE FROM episode_files WHERE id=?", (f["id"],))
                    c.commit()
                freed += f["size"]
                deleted += 1
                parents.add(p.parent)
            except PermissionError:
                error = "A file is in use. Close it (is it still playing?) and try again."
                break
            except OSError as e:
                error = str(e)
                break
        removed_dirs, leftovers = [], 0
        if not error:
            dirs, lo = plan_prune(parents, [])
            for d in dirs:
                try:
                    if d.exists() and inside_root(d):
                        _force_remove(d)
                        removed_dirs.append(d.name)
                except OSError:
                    pass
            leftovers = len(lo)
            if scope == "show":
                for top in json.loads(show["folders"] or "[]"):
                    d = shows_root() / top
                    if d.is_dir() and inside_root(d) and not any(
                            p.suffix.lower() in VIDEO_EXTENSIONS for p, _ in _subtree(d, set())):
                        try:
                            _force_remove(d)
                            removed_dirs.append(d.name)
                        except OSError:
                            pass
            # a show with nothing left on disk simply goes away
            with closing(lib()) as c:
                left = c.execute("SELECT COUNT(*) FROM episode_files WHERE show_id=? AND kind IN "
                                 "('episode','special','unmatched')", (show_id,)).fetchone()[0]
                if left == 0:
                    c.execute("DELETE FROM episode_files WHERE show_id=?", (show_id,))
                    c.execute("DELETE FROM episodes WHERE show_id=?", (show_id,))
                    c.execute("DELETE FROM shows WHERE id=?", (show_id,))
                c.commit()
    bump()
    if error:
        return {"status": "error", "message": error, "deleted": deleted, "freed": freed}, 500
    return {"status": "success", "deleted": deleted, "freed": freed, "removed_folders": removed_dirs,
            "leftovers": leftovers}, 200


# ======================================================================================
# Artwork
# ======================================================================================
def _art_path(tmdb_id, kind):
    return os.path.join(CTX.app_dir, "cache", "shows", str(int(tmdb_id)), kind + ".jpg")


def still_file(tmdb_id, season, episode, still_path):
    d = os.path.join(CTX.app_dir, "cache", "stills", str(int(tmdb_id)))
    os.makedirs(d, exist_ok=True)
    target = os.path.join(d, f"{int(season)}x{int(episode)}.jpg")
    if os.path.exists(target):
        return target
    try:
        r = CTX.session.get(f"https://image.tmdb.org/t/p/w300{still_path}", timeout=15)
        r.raise_for_status()
        with open(target, "wb") as fh:
            fh.write(r.content)
        return target
    except Exception:
        return None


# ======================================================================================
# Flask routes
# ======================================================================================
def register(app):
    def ok(payload=None, **kw):
        out = {"status": "success"}
        out.update(payload or {})
        out.update(kw)
        return jsonify(out)

    def err(msg, code=400):
        return jsonify({"status": "error", "message": msg}), code

    @app.route("/api/shows")
    def api_shows():
        return jsonify({"shows": list_shows(), "root_online": root_online(), "root": str(cfg("SHOWS_DIR", "")),
                        "rev": _rev["n"]})

    @app.route("/api/shows/<int:sid>")
    def api_show(sid):
        d = show_detail(sid)
        return jsonify(d) if d else err("Show not found", 404)

    @app.route("/api/shows/art/<int:tmdb_id>/<kind>")
    def api_show_art(tmdb_id, kind):
        if kind not in ("poster", "backdrop"):
            return "Not found", 404
        p = _art_path(tmdb_id, kind)
        if not os.path.exists(p):
            return "Not found", 404
        r = send_file(p)
        r.headers["Cache-Control"] = "public, max-age=3600"
        return r

    @app.route("/api/shows/still/<int:sid>/<int:season>/<int:episode>")
    def api_show_still(sid, season, episode):
        with closing(lib()) as c:
            row = c.execute("SELECT s.tmdb_id, e.still_path FROM shows s JOIN episodes e ON e.show_id=s.id "
                            "WHERE s.id=? AND e.season=? AND e.episode=?", (sid, season, episode)).fetchone()
        if not row or not row["tmdb_id"] or not row["still_path"]:
            return "Not found", 404
        p = still_file(row["tmdb_id"], season, episode, row["still_path"])
        if not p:
            return "Not found", 404
        r = send_file(p)
        r.headers["Cache-Control"] = "public, max-age=86400"
        return r

    @app.route("/api/shows/play", methods=["POST"])
    def api_shows_play():
        b = request.json or {}
        payload, code = play_episode(int(b.get("file_id") or 0), bool(b.get("app_fullscreen")))
        return jsonify(payload), code

    @app.route("/api/shows/delete_preview", methods=["POST"])
    def api_shows_delete_preview():
        b = request.json or {}
        payload, code = delete_preview(b.get("scope"), int(b.get("show_id") or 0), b.get("file_id"), b.get("season"))
        return jsonify(payload), code

    @app.route("/api/shows/delete", methods=["POST"])
    def api_shows_delete():
        b = request.json or {}
        payload, code = delete_execute(b.get("scope"), int(b.get("show_id") or 0), b.get("file_id"), b.get("season"))
        return jsonify(payload), code

    @app.route("/api/shows/refresh", methods=["POST"])
    def api_shows_refresh():
        sid = int((request.json or {}).get("show_id") or 0)
        try:
            ensure_match_and_catalogue(sid, force_catalogue=True)
        except Exception as e:
            return err(str(e), 500)
        return ok()

    @app.route("/api/shows/search_tmdb")
    def api_shows_search():
        q = (request.args.get("query") or "").strip()
        if not q or not tmdb_ready():
            return jsonify([])
        try:
            return jsonify(CTX.tmdb_get("/search/tv", query=q, include_adult="false").get("results") or [])
        except Exception:
            return jsonify([])

    @app.route("/api/shows/fix_match", methods=["POST"])
    def api_shows_fix_match():
        b = request.json or {}
        sid, tmdb_id = int(b.get("show_id") or 0), int(b.get("tmdb_id") or 0)
        with closing(lib()) as c:
            show = c.execute("SELECT * FROM shows WHERE id=?", (sid,)).fetchone()
        if not show or not tmdb_id:
            return err("Show or TMDB id missing")
        with closing(user()) as u:
            u.execute("INSERT OR REPLACE INTO overrides VALUES (?,?)", ("show:" + show["group_key"], str(tmdb_id)))
            u.commit()
        with _lock, closing(lib()) as c:
            c.execute("UPDATE shows SET tmdb_id=?, match_state='manual', match_note='', catalogue_fetched_at=0 WHERE id=?",
                      (tmdb_id, sid))
            c.commit()
        try:
            fetch_catalogue(sid, tmdb_id)
        except Exception as e:
            return err(f"Matched, but TMDB details failed: {e}", 502)
        _dedupe_by_tmdb()
        bump()
        return ok()

    @app.route("/api/shows/folder", methods=["POST"])
    def api_shows_folder():
        sid = int((request.json or {}).get("show_id") or 0)
        with closing(lib()) as c:
            show = c.execute("SELECT * FROM shows WHERE id=?", (sid,)).fetchone()
            f = c.execute("SELECT rel_path FROM episode_files WHERE show_id=? ORDER BY season, ep_start LIMIT 1",
                          (sid,)).fetchone() if show else None
        if not f:
            return err("Nothing on disk for this show", 404)
        target = Path(abs_path(f["rel_path"])).parent
        if not inside_root(target) and target != shows_root():
            return err("Folder is outside the shows folder", 400)
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", os.path.normpath(str(target))], creationflags=0x08000000)
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return ok()
        except Exception as e:
            return err(str(e), 500)

    @app.route("/api/shows/scan", methods=["POST"])
    def api_shows_scan():
        threading.Thread(target=CTX.run_scan, daemon=True).start()
        return ok()


def status():
    return {"shows_rev": _rev["n"],
            "shows_root_exists": root_online() if str(cfg("SHOWS_DIR", "")).strip() else None}
