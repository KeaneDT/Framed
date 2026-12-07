"""End-to-end tests for the Shows backend against a throwaway app directory and a fake TMDB / fake mpv."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)


def touch(path, size=1024):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\0" * size)
    old = time.time() - 3600           # not "still downloading"
    os.utime(path, (old, old))


def fake_tmdb(path, **params):
    q = (params.get("query") or "").lower()
    if path == "/search/tv":
        if "3 body problem" in q:
            return {"results": [{"id": 108545, "name": "3 Body Problem", "original_name": "3 Body Problem",
                                 "first_air_date": "2024-03-21", "popularity": 90, "origin_country": ["US"]},
                                {"id": 3, "name": "Three-Body", "original_name": "三体", "first_air_date": "2023-01-15",
                                 "popularity": 40, "origin_country": ["CN"]}]}
        if "breaking bad" in q:
            return {"results": [{"id": 1396, "name": "Breaking Bad", "original_name": "Breaking Bad",
                                 "first_air_date": "2008-01-20", "popularity": 200, "origin_country": ["US"]}]}
        if "doctor who" in q:
            return {"results": [{"id": 57243, "name": "Doctor Who", "original_name": "Doctor Who",
                                 "first_air_date": "2005-03-26", "popularity": 100},
                                {"id": 899, "name": "Doctor Who", "original_name": "Doctor Who",
                                 "first_air_date": "1963-11-23", "popularity": 60}]}
        return {"results": []}
    parts = path.strip("/").split("/")
    if parts[0] == "tv" and len(parts) == 2:
        tid = int(parts[1])
        spec = {108545: ("3 Body Problem", {0: 1, 1: 8, 2: 8}), 1396: ("Breaking Bad", {0: 1, 1: 7})}[tid]
        name, seasons = spec
        out = {"id": tid, "name": name, "overview": f"About {name}", "genres": [{"name": "Drama"}], "vote_average": 8.1,
               "vote_count": 100, "status": "Returning Series" if tid == 108545 else "Ended",
               "first_air_date": "2024-03-21" if tid == 108545 else "2008-01-20",
               "seasons": [{"season_number": n} for n in seasons], "created_by": [{"name": "Someone"}],
               "networks": [{"name": "Net"}], "poster_path": None, "backdrop_path": None,
               "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]},
               "aggregate_credits": {"cast": [{"name": "Actor A", "total_episode_count": 8}]},
               "videos": {"results": []}, "external_ids": {"imdb_id": "tt1"}, "number_of_seasons": len(seasons) - 1,
               "number_of_episodes": sum(seasons.values())}
        for key in (params.get("append_to_response") or "").split(","):
            if key.startswith("season/"):
                n = int(key.split("/")[1])
                out[key] = season_payload(tid, n, seasons[n])
        return out
    if parts[0] == "tv" and parts[2] == "season":
        tid, n = int(parts[1]), int(parts[3])
        seasons = {108545: {0: 1, 1: 8, 2: 8}, 1396: {0: 1, 1: 7}}[tid]
        return season_payload(tid, n, seasons[n])
    raise AssertionError(f"unexpected TMDB call {path}")


def season_payload(tid, n, count):
    eps = []
    for e in range(1, count + 1):
        future = tid == 108545 and n == 2 and e > 4
        eps.append({"id": tid * 1000 + n * 100 + e, "season_number": n, "episode_number": e, "name": f"Ep {n}x{e}",
                    "overview": "o", "air_date": "2099-01-01" if future else "2024-03-21", "runtime": 50,
                    "still_path": None})
    return {"season_number": n, "episodes": eps}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    shows_dir = tmp_path / "Shows"
    films_dir = tmp_path / "Films"
    os.makedirs(app_dir / "templates")
    os.makedirs(films_dir)
    for f in ("app.py", "namecore.py", "showparse.py", "shows.py"):
        shutil.copy(os.path.join(SRC, f), app_dir / f)
    shutil.copy(os.path.join(SRC, "templates", "index.html"), app_dir / "templates" / "index.html")
    (app_dir / "config.json").write_text(json.dumps({
        "FILMS_DIR": str(films_dir), "SHOWS_DIR": str(shows_dir), "TMDB_API_KEY": "test", "MPV_PATH": sys.executable}))

    # the tree
    pack1 = shows_dir / "3.Body.Problem.S01.COMPLETE.1080p.NF.WEB.H264-GRP[RLS]"
    for i in range(1, 9):
        touch(str(pack1 / f"3.Body.Problem.S01E{i:02d}.1080p.WEB.H264-GRP.mkv"), 2048)
    touch(str(pack1 / "NEW upcoming releases.txt"), 71)
    pack2 = shows_dir / "3 Body Problem S02 1080p WEB"
    for i in (1, 2, 3):
        touch(str(pack2 / f"3.Body.Problem.S02E{i:02d}.mkv"), 2048)
    bb = shows_dir / "Breaking Bad (2008)"
    for i in range(1, 5):
        touch(str(bb / "Season 1" / f"Breaking.Bad.S01E{i:02d}.mkv"), 2048)
    touch(str(bb / "Season 1" / "Subs" / "Breaking.Bad.S01E01" / "2_English.srt"), 100)
    touch(str(bb / "Extras" / "Featurette.mkv"), 2048)
    touch(str(bb / "Specials" / "Breaking.Bad.S00E01.mkv"), 2048)
    touch(str(shows_dir / "Loose.Show.S01E01.mkv"), 2048)
    touch(str(shows_dir / "Loose.Show.S01E02.mkv"), 2048)
    touch(str(shows_dir / ".e797fe3be07c17a60fae0b8e2f278d0389aa2391.parts"), 5000)
    touch(str(shows_dir / "Other.Show.S01E01.mkv.part"), 5000)

    webview = types.ModuleType("webview")
    webview.windows = []
    monkeypatch.setitem(sys.modules, "webview", webview)
    for m in ("app", "shows", "namecore", "showparse"):
        sys.modules.pop(m, None)
    monkeypatch.chdir(SRC)            # app.py resolves templates/ and static/ from the working directory
    monkeypatch.syspath_prepend(str(app_dir))
    spec = importlib.util.spec_from_file_location("framed_app", app_dir / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import shows
    shows.CTX.tmdb_get = fake_tmdb
    shows.CTX.ffprobe_available = lambda: False

    mod.app.testing = True
    return types.SimpleNamespace(app=mod.app, client=mod.app.test_client(), shows=shows, root=shows_dir,
                                 app_dir=app_dir, mod=mod)


def get(env, url):
    r = env.client.get(url)
    assert r.status_code == 200, r.data
    return r.get_json()


def post(env, url, body):
    r = env.client.post(url, json=body)
    return r.status_code, r.get_json()


def by_title(env, title):
    return next(s for s in get(env, "/api/shows")["shows"] if s["title"].lower().startswith(title.lower()))


# ---------------------------------------------------------------------------------------
def test_scan_groups_and_matches(env):
    report = env.shows.scan({})
    assert report["shows"] == 3 and not report["errors"]
    shows = {s["title"]: s for s in get(env, "/api/shows")["shows"]}
    assert set(shows) == {"3 Body Problem", "Breaking Bad", "Loose Show"}
    tbp = by_title(env, "3 Body")
    assert tbp["tmdb_id"] == 108545 and tbp["match_state"] == "matched"
    d = get(env, f"/api/shows/{tbp['id']}")
    s1 = next(s for s in d["seasons"] if s["season"] == 1)
    s2 = next(s for s in d["seasons"] if s["season"] == 2)
    assert s1["in_library"] == 8 and s1["missing"] == 0
    assert s2["in_library"] == 3
    states = [e["state"] for e in s2["episodes"]]
    assert states[:3] == ["present"] * 3 and states[3:] == ["unaired"] * 5 or states.count("unaired") == 4
    # the partial files and the spam txt were ignored
    assert env.shows.status()["shows_root_exists"] is True
    loose = by_title(env, "Loose")
    assert loose["match_state"] == "needs_match" and loose["files_present"] == 2
    bb = get(env, f"/api/shows/{by_title(env, 'Breaking')['id']}")
    assert len(bb["extras"]) == 1
    assert any(s["is_special"] and s["in_library"] == 1 for s in bb["seasons"])


def test_rescan_is_idempotent_and_read_only(env):
    before = sorted(str(p) for p in env.root.rglob("*"))
    env.shows.scan({})
    n1 = len(get(env, "/api/shows")["shows"])
    env.shows.scan({})
    assert len(get(env, "/api/shows")["shows"]) == n1
    assert before == sorted(str(p) for p in env.root.rglob("*"))      # nothing renamed, moved or created


def test_detail_has_no_watch_state(env):
    env.shows.scan({})
    sid = by_title(env, "3 Body")["id"]
    d = get(env, f"/api/shows/{sid}")
    blob = json.dumps(d).lower()
    for word in ("watched", "next_up", "position", "resume", "plays", "history"):
        assert word not in blob, word
    assert "first_episode" in d
    s = by_title(env, "3 Body")
    assert "watched" not in json.dumps(s).lower() and "progress" not in json.dumps(s).lower()


def test_play_opens_first_episode_plainly(env, monkeypatch):
    env.shows.scan({})
    sid = by_title(env, "Breaking")["id"]
    d = get(env, f"/api/shows/{sid}")
    first = d["first_episode"]
    assert (first["season"], first["episode"]) == (1, 1)
    seen = {}

    def fake_play(path, fullscreen, extra=None):
        seen["path"], seen["extra"] = path, list(extra or [])
        return {"status": "success", "dual": False, "moved": False, "fullscreen": False}, 200, None
    env.shows.CTX.play_file = fake_play
    code, body = post(env, "/api/shows/play", {"file_id": first["file_id"]})
    assert code == 200 and body["status"] == "success"
    assert seen["path"].endswith("Breaking.Bad.S01E01.mkv")
    assert any(a.startswith("--force-media-title=Breaking Bad - S01E01") for a in seen["extra"])
    # nothing about tracking reaches mpv
    assert not any("ipc" in a or a.startswith("--start") for a in seen["extra"])
    # a resume flag from an old client is ignored
    code, body = post(env, "/api/shows/play", {"file_id": first["file_id"], "resume": True})
    assert code == 200 and not any(a.startswith("--start") for a in seen["extra"])


def test_removed_routes_and_userdata_untouched(env):
    env.shows.scan({})
    for route in ("watched", "skip", "season_viewed", "forget", "export"):
        r = env.client.post(f"/api/shows/{route}", json={})
        assert r.status_code in (404, 405), route
    # a pre-existing watch table in userdata.db is neither read nor changed
    import sqlite3
    with env.shows.user() as u:
        u.execute("CREATE TABLE IF NOT EXISTS watch_state (show_key TEXT, season INT, episode INT, watched INT)")
        u.execute("INSERT INTO watch_state VALUES ('tmdb:1396',1,1,1)")
        u.commit()
    before = sorted(sqlite3.connect(str(env.shows.USER_DB)).execute("SELECT * FROM watch_state").fetchall()) \
        if hasattr(env.shows, "USER_DB") else None
    env.shows.scan({})
    sid = by_title(env, "Breaking")["id"]
    d = get(env, f"/api/shows/{sid}")
    assert "watched" not in json.dumps(d).lower()
    with env.shows.user() as u:
        rows = u.execute("SELECT * FROM watch_state").fetchall()
    assert len(rows) == 1
    if before is not None:
        assert [tuple(r) for r in rows] == before


def test_delete_episode_and_season(env):
    env.shows.scan({})
    sid = by_title(env, "Breaking")["id"]
    d = get(env, f"/api/shows/{sid}")
    s1 = next(s for s in d["seasons"] if s["season"] == 1)
    fid = s1["episodes"][0]["file"]["id"]
    code, pv = post(env, "/api/shows/delete_preview", {"scope": "episode", "show_id": sid, "file_id": fid})
    assert code == 200 and pv["count"] == 1 and pv["size"] >= 2048 + 100
    assert pv["release_hint"] is False
    assert "unwatched" not in pv
    code, res = post(env, "/api/shows/delete", {"scope": "episode", "show_id": sid, "file_id": fid})
    assert code == 200 and res["deleted"] == 1
    assert not (env.root / "Breaking Bad (2008)" / "Season 1" / "Breaking.Bad.S01E01.mkv").exists()
    assert not (env.root / "Breaking Bad (2008)" / "Season 1" / "Subs" / "Breaking.Bad.S01E01").exists()   # sidecars go too
    d = get(env, f"/api/shows/{sid}")
    assert (d["first_episode"]["season"], d["first_episode"]["episode"]) == (1, 2)      # Play moves on to what is left
    # delete the rest of the season: files and the emptied season folder go
    code, res = post(env, "/api/shows/delete", {"scope": "season", "show_id": sid, "season": 1})
    assert code == 200
    assert not (env.root / "Breaking Bad (2008)" / "Season 1").exists()
    assert (env.root / "Breaking Bad (2008)" / "Specials").exists()
    assert env.root.exists()                                       # the root itself is never touched


def test_delete_watched_scope_is_gone(env):
    env.shows.scan({})
    sid = by_title(env, "3 Body")["id"]
    code, res = post(env, "/api/shows/delete_preview", {"scope": "watched", "show_id": sid, "season": 1})
    assert code == 200 and res["count"] == 0
    code, res = post(env, "/api/shows/delete", {"scope": "watched", "show_id": sid, "season": 1})
    assert code == 404                                   # an unknown scope deletes nothing
    assert (env.root / "3.Body.Problem.S01.COMPLETE.1080p.NF.WEB.H264-GRP[RLS]" / "3.Body.Problem.S01E01.1080p.WEB.H264-GRP.mkv").exists()


def test_delete_whole_show_removes_it(env):
    env.shows.scan({})
    sid = by_title(env, "3 Body")["id"]
    code, pv = post(env, "/api/shows/delete_preview", {"scope": "show", "show_id": sid})
    assert pv["count"] == 11 and pv["release_hint"] is True and pv["leftover_count"] >= 1
    code, res = post(env, "/api/shows/delete", {"scope": "show", "show_id": sid})
    assert code == 200 and res["deleted"] == 11
    assert not (env.root / "3.Body.Problem.S01.COMPLETE.1080p.NF.WEB.H264-GRP[RLS]").exists()   # leftovers went with it
    assert not (env.root / "3 Body Problem S02 1080p WEB").exists()
    assert not any(s["title"].lower().startswith("3 body") for s in get(env, "/api/shows")["shows"])
    # a new season arrives later: the show comes back, as a plain new show
    touch(str(env.root / "3 Body Problem S03 1080p" / "3.Body.Problem.S03E01.mkv"), 2048)
    env.shows.scan({})
    s = by_title(env, "3 Body")
    assert s["files_present"] == 1


def test_delete_refuses_outside_and_playing(env, monkeypatch):
    env.shows.scan({})
    sid = by_title(env, "Breaking")["id"]
    assert not env.shows.inside_root(str(env.root))
    assert not env.shows.inside_root(str(env.root / ".." / "app"))
    assert env.shows.inside_root(str(env.root / "Breaking Bad (2008)"))
    # tamper with a stored path: the guard must refuse
    with env.shows.lib() as c:
        c.execute("UPDATE episode_files SET rel_path='../app/app.py' WHERE show_id=? AND ep_start=2 AND kind='episode'", (sid,))
        c.commit()
    d = get(env, f"/api/shows/{sid}")
    row = [e for s in d["seasons"] for e in s["episodes"] if e["file"] and e["file"]["name"] == "app.py"]
    assert row
    code, res = post(env, "/api/shows/delete", {"scope": "episode", "show_id": sid, "file_id": row[0]["file"]["id"]})
    assert code == 400 and (env.app_dir / "app.py").exists()


def test_drive_offline_is_not_a_delete(env):
    env.shows.scan({})
    sid = by_title(env, "Breaking")["id"]
    before = get(env, f"/api/shows/{sid}")["files_present"]
    shutil.move(str(env.root), str(env.root) + "_gone")
    report = env.shows.scan({})
    assert report["offline"] is True
    assert get(env, f"/api/shows/{sid}")["files_present"] == before


def test_fix_match_keeps_override(env):
    env.shows.scan({})
    loose = by_title(env, "Loose")
    code, body = post(env, "/api/shows/fix_match", {"show_id": loose["id"], "tmdb_id": 1396})
    assert code == 200, body
    s = by_title(env, "Breaking")        # the Loose Show row now carries Breaking Bad's TMDB id and merges
    assert s["show_key"] == "tmdb:1396"
    with env.shows.user() as u:
        assert u.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 1


def test_films_endpoints_still_work(env):
    r = env.client.get("/api/movies")
    assert r.status_code == 200 and r.get_json() == []
    r = env.client.get("/api/status")
    j = r.get_json()
    assert "shows_rev" in j and "library_exists" in j
