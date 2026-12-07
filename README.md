# Framed

A fast, good-looking desktop app for your own film and TV library. Point it at your folders and it builds a poster wall with posters, ratings, cast and trailers from [TMDB](https://www.themoviedb.org/), then plays everything in [mpv](https://mpv.io/). It runs entirely on your machine, with no account and no cloud. TV shows are read in place and never renamed or moved. For films, Framed tidies folder names (see below).

![Version](https://img.shields.io/badge/version-1.0.0-5e3d94) ![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-444) ![Python](https://img.shields.io/badge/python-3.10%2B-444) ![Metadata](https://img.shields.io/badge/metadata-TMDB-01b4e4)

Built with Flask, pywebview and SQLite. Everything stays local.

## Features

**Films**
- Poster grid with title, year, length, quality badges (1080p, 4K, HDR), subtitle flag, genres and rating.
- Details view with backdrop, cast, director, overview, trailer link and related films by the same director or cast.
- Search, genre filter and a two-level sort ("Sort by" and "Then by"): title, rating, year, length, size, recently added.
- A-Z rail, three poster sizes, and a random film picker.
- Fix a wrong match by searching TMDB and picking the right title.
- Browse page for finding new films through TMDB (search, popular, top rated, genres).

**TV shows**
- Reads season folders and loose episode files in place, without renaming or moving anything, and handles multi-episode files, specials and extras.
- Matches shows to TMDB, with seasons, episodes, stills, air dates and a "Next episode" date.
- Details view in the same layout as films, with a sideways-scrolling episode row per season.
- Play a whole show from its first episode, or any single episode.
- Delete one episode, a season or a whole show, always with a confirmation that lists exactly what will go (subtitle files and emptied folders included).
- Random show picker filtered by genre and amount of downloaded content.
- Partial downloads are ignored until they are complete, and a disconnected drive never counts as a deletion.

**Look and feel**
- Dark glass interface with one accent colour, no colour-shifting effects, and layouts that adapt to the window size.
- Keyboard friendly: `/` search, `←` `→` page through the library, `Space` play, `R` random, `F` fullscreen, `Esc` back, `?` shortcut list.

**Playback**
- Plays through mpv with subtitles picked up automatically.
- Optional dual-display mode: mpv opens fullscreen on one display while Framed moves to the other.

## Requirements

| Needed | Why |
|---|---|
| Windows 10 or 11 | The app and `build.bat` target Windows |
| [Python 3.10+](https://www.python.org/downloads/) | To run from source or build the exe |
| [mpv](https://mpv.io/installation/) | Playback |
| [ffmpeg](https://ffmpeg.org/download.html) (`ffprobe` on PATH) | Reads resolution, duration and audio info |
| A free [TMDB API key](https://www.themoviedb.org/settings/api) | Posters, cast and ratings |

## Quick start (from source)

```bat
git clone https://github.com/KeaneDT/Framed.git
cd Framed
pip install -r requirements.txt
python app.py
```

On first start open **Settings** (the gear icon):

1. **Films folder** and **Shows folder**: the folders that hold your media. Each field checks the path as you type, and **Rescan** reads the folder.
2. **MPV executable**: the path to `mpv.exe`.
3. **TMDB API key**: paste your own key. Create one for free at <https://www.themoviedb.org/settings/api>. The key is stored only in your local `config.json`, shown masked by default, and used only for requests to TMDB.
4. Press **Save**.

Settings are written to `config.json` next to the app (or next to `Framed.exe`). The library is cached in `library.db` in the same place. Both are created on first run and are ignored by git. See `config.example.json` for every option.

## Build a standalone exe

```bat
pip install -r requirements.txt
build.bat
```

This produces `dist\Framed.exe`. Keep the project folder outside OneDrive. If `icon.ico` is next to `app.py` it is used as the app icon. `config.json` and `library.db` live in `dist\` next to the exe, and rebuilding never deletes them. Close Framed before rebuilding, because Windows locks a running exe.

## Folder layout it understands

**Shows** are read exactly as they are, with nothing renamed or moved:

```
Shows\
  Breaking Bad (2008)\Season 1\Breaking.Bad.S01E01.mkv
  Some.Show.S02.1080p.WEB\Some.Show.S02E03.mkv
  Loose.Show.S01E01.mkv
```

Season and episode numbers are read from file and folder names (`S01E02`, `S01-S03`, `1x02`, and similar). If a show is matched wrongly, open it and use the search button to pick the correct TMDB entry.

**Films** live one per folder. During a scan Framed tidies film folders into the form `Title (Year) [runtime]`, which is how it identifies each film. Back up your library before the first scan if you want to keep your own naming.

## Keyboard shortcuts

| Key | Where | Action |
|---|---|---|
| `/` | Library | Focus search |
| `←` `→` | Details | Previous / next film or show |
| `Space` | Details | Play (a show starts at its first episode) |
| `Backspace` | Details | Back to the previous film / close the show |
| `[` `]` | Show details | Previous / next season |
| `R` | Library | Random film or show |
| `D` | Films | Toggle the Browse page |
| `F` | Anywhere | Fullscreen |
| `Esc` | Anywhere | Close / step back one level |
| `?` | Anywhere | Show the shortcut list |

## Settings reference

All of these can be changed in the Settings dialog. They are stored in `config.json` (see `config.example.json`).

| Key | Meaning |
|---|---|
| `FILMS_DIR` | Folder that holds your films. Empty means "none", never the current folder. |
| `SHOWS_DIR` | Folder that holds your TV shows. |
| `MPV_PATH` | Full path to `mpv.exe`. |
| `FFPROBE_PATH` | Optional path to `ffprobe.exe` if it is not on PATH. |
| `TMDB_API_KEY` | Your own TMDB API key. Leave empty to run without metadata. |
| `DUAL_DISPLAY` | On Play, open mpv on the main display and move Framed to the other one. |
| `MPV_FULLSCREEN` | Start mpv fullscreen. |
| `MPV_SCREEN` | Force a specific display number for mpv (empty = main display). |

## Troubleshooting

**No posters, cast or ratings.** Add your TMDB API key in Settings and press Rescan. Without a key Framed still lists your files but has no metadata.

**Play does nothing or shows "mpv not found".** Set the full path to `mpv.exe` in Settings. The field shows a tick when the file exists.

**Resolution, length or audio info is missing.** Install FFmpeg and make sure `ffprobe` is on your PATH, or set `FFPROBE_PATH` in `config.json`.

**A show or film is matched to the wrong title.** Open it and use the search button to pick the correct TMDB entry. The choice is remembered.

**A show is missing.** Episodes that are still downloading (`.part`, `.crdownload` and similar) are ignored until they finish. Press Rescan after the download completes.

**The shows list is empty after unplugging a drive.** Framed shows your last scan and a warning. Nothing is removed from the library while the drive is away.

**The window does not open / port in use.** Framed serves its interface on `127.0.0.1:5000`. Close other programs using that port.

**Where is my data?** `config.json`, `library.db` and `userdata.db` sit next to `Framed.exe` (or `app.py` when running from source). Delete `library.db` to rebuild the library from scratch. Your media files are not stored in it.

## Project layout

```
app.py            Flask app, films scanner, TMDB client, mpv launching, settings
shows.py          TV shows: scanning, matching, episodes, play, delete
showparse.py      File and folder name parser for shows
namecore.py       Film name helpers
templates/        index.html: the whole interface
static/           shows.js, shows.css: the Shows tab
tests/            parser, backend and headless-browser tests
build.bat         Builds dist\Framed.exe with PyInstaller
config.example.json  Every setting with safe defaults
```

## Run the tests

```bat
pip install pytest playwright
python -m playwright install chromium
python -m pytest tests
```

The tests use a throwaway app folder with a fake TMDB, so they never touch your library or your key. The UI tests need Chrome or Chromium (set `FRAMED_CHROME` to its path if it is not found).

## Privacy

Framed talks only to TMDB (metadata and artwork). Your library, your settings and your TMDB key stay on your computer.

## Credits and legal

- This product uses the TMDB API but is not endorsed or certified by TMDB. Metadata and images are provided by [TMDB](https://www.themoviedb.org/).
- Playback uses [mpv](https://mpv.io/); media info uses [FFmpeg](https://ffmpeg.org/).
- **License:** no open-source license has been chosen for this repository yet, so by default all rights are reserved by the author. If you would like to reuse the code, open an issue.
