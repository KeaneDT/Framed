"""Name parsing for TV shows: folder names, episode numbers, extras and partial downloads.

Pure functions only (no Flask, no database, no network), so every rule is unit tested in
tests/test_showparse.py. Film-name helpers come from namecore.py.

The scanner uses these rules:
  * the FOLDER decides which show a file belongs to (loose files use their own name),
  * the FILE NAME decides season and episode, with folder names ("Season 2") as a fallback,
  * nothing here ever touches the disk.
"""
import re
from collections import namedtuple

from namecore import (
    RELEASE_TAG_RE, SITE_PREFIX_RE, TRAIL_LANG_RE, WHITESPACE_RE, _desepatate, _norm_title,
    _rstrip_junk, _split_video_ext, _strip_brackets, _valid_year, guess_title,
)

# --------------------------------------------------------------------------------------
# Partial downloads and junk
# --------------------------------------------------------------------------------------
PARTIAL_SUFFIXES = (".part", ".parts", ".!qb", ".crdownload", ".aria2", ".tmp", ".download",
                    ".bc!", ".ut!", ".opdownload", ".partial")


def is_partial(name: str) -> bool:
    """True for files a download client is still writing (and hidden dotfiles)."""
    lower = name.lower()
    return lower.startswith(".") or lower.endswith(PARTIAL_SUFFIXES)


# --------------------------------------------------------------------------------------
# Season hints from folder names
# --------------------------------------------------------------------------------------
_SEASON_DIR_RE = re.compile(
    r"^(?:(?:season|series|staffel|saison|temporada)[ ._-]*(\d{1,2})|s(\d{1,2})|(\d{1,2})(?:st|nd|rd|th)[ ._-]season)"
    r"(?:\b.*)?$", re.I)
_SPECIALS_DIR_RE = re.compile(r"^(?:specials?|season[ ._-]*0+|s0+|sp)$", re.I)

EXTRAS_DIR_RE = re.compile(
    r"^(?:extras?|featurettes?|behind[ ._-]the[ ._-]scenes|samples?|trailers?|bonus(?:[ ._-]features?)?|"
    r"proof|deleted[ ._-]scenes?|interviews?|scenes|shorts|other|screens?(?:hots)?)$", re.I)
EXTRA_NAME_RE = re.compile(
    r"(?:^|[\W_])(?:sample|trailer|featurette|behind[ ._-]?the[ ._-]?scenes|deleted[ ._-]?scenes?)s?(?:$|[\W_])", re.I)


def season_from_dir(name: str):
    """Season number implied by a folder name, or None. 'Specials' and 'Season 0' give 0."""
    if _SPECIALS_DIR_RE.match(name.strip()):
        return 0
    m = _SEASON_DIR_RE.match(name.strip())
    if m:
        return int(next(g for g in m.groups() if g is not None))
    return None


def is_extra_path(parts) -> bool:
    """parts = path components below the show folder, file name last."""
    *dirs, filename = parts
    if any(EXTRAS_DIR_RE.match(d.strip()) for d in dirs):
        return True
    stem, _ = _split_video_ext(filename)
    return bool(EXTRA_NAME_RE.search(stem))


# --------------------------------------------------------------------------------------
# Episode numbers
# --------------------------------------------------------------------------------------
# kind: 'se' (season+episodes), 'date' (daily show), 'abs' (absolute number, anime)
EpisodeRef = namedtuple("EpisodeRef", "kind season ep_start ep_end date")

_SE_RE = re.compile(r"(?<![A-Za-z0-9])S(\d{1,2})[ ]?E(\d{1,3})", re.I)
_SE_TAIL_RE = re.compile(r"[ ]?(?:-[ ]?E?|E|&[ ]?E?|\+[ ]?E?)(\d{1,3})(?![\dpPiIxX])", re.I)
_X_RE = re.compile(r"(?<![\dA-Za-z])(\d{1,2})x(\d{2,3})(?![\dA-Za-z])", re.I)
_LONG_RE = re.compile(r"(?<![A-Za-z0-9])Season[ ]?(\d{1,2})[ ,]*(?:Episode|Ep|E)[ ]?(\d{1,3})(?!\d)", re.I)
_BARE3_RE = re.compile(r"(?<![\dA-Za-z])(\d)(\d{2})(?![\dA-Za-z])")
_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[ .\-_](\d{2})[ .\-_](\d{2})(?!\d)")
_ABS_RE = re.compile(r"(?:^|[ ]-[ ]|(?:^|[ ])(?:Episode|Ep|E)[ ]?)(\d{1,4})(?:v\d)?(?=[ ]|$|\()", re.I)

_MAX_SPAN = 6   # S01E01-E10 is a typo or a pack, not one file


def _normalise_stem(stem: str) -> str:
    text = _strip_brackets(stem)
    text = _desepatate(text)
    return WHITESPACE_RE.sub(" ", text).strip()


def parse_episode(filename: str, parent_season=None):
    """Return an EpisodeRef for a video file name, or None when no episode number is found.

    parent_season: season implied by the folder the file sits in (from season_from_dir), used
    only for the weak 'bare 102' pattern and to complete 'E05'-only names.
    """
    stem, _ = _split_video_ext(filename)
    text = _normalise_stem(stem)

    m = _SE_RE.search(text)
    if m:
        season, first = int(m.group(1)), int(m.group(2))
        eps, tail = [first], text[m.end():]
        while True:
            t = _SE_TAIL_RE.match(tail)
            if not t:
                break
            eps.append(int(t.group(1)))
            tail = tail[t.end():]
        lo, hi = min(eps), max(eps)
        if hi - lo >= _MAX_SPAN:      # S01E01-E10 is a typo or a pack, not one file
            hi = lo
        return EpisodeRef("se", season, lo, hi, None)

    m = _LONG_RE.search(text) or _X_RE.search(text)
    if m:
        ep = int(m.group(2))
        return EpisodeRef("se", int(m.group(1)), ep, ep, None)

    m = _DATE_RE.search(text)
    if m and _valid_year(m.group(1)) and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        return EpisodeRef("date", None, None, None, f"{m.group(1)}-{m.group(2)}-{m.group(3)}")

    if parent_season is not None:
        # strip resolution/codec tokens first so "1080p" or "x264" never reads as an episode
        cleaned = RELEASE_TAG_RE.sub(" ", text)
        m = re.search(r"(?<![\dA-Za-z])(?:Episode|Ep|E)[ ]?(\d{1,3})(?![\dA-Za-z])", cleaned, re.I)
        if m:
            ep = int(m.group(1))
            return EpisodeRef("se", parent_season, ep, ep, None)
        for m in _BARE3_RE.finditer(cleaned):
            if int(m.group(1)) == parent_season:
                ep = int(m.group(2))
                return EpisodeRef("se", parent_season, ep, ep, None)

    m = _ABS_RE.search(RELEASE_TAG_RE.sub(" ", text))
    if m:
        n = int(m.group(1))
        if not _valid_year(n):    # "Show - 2019" is a year, "Show - 023" an absolute number
            return EpisodeRef("abs", None, n, n, None)
    return None


# --------------------------------------------------------------------------------------
# Show titles
# --------------------------------------------------------------------------------------
ShowName = namedtuple("ShowName", "title year country seasons")

_CUT_TOKENS = [
    # season / episode markers: S01, S01E02, S01-S03, S01.S02, Season 1, Seasons 1-3, 1x02
    re.compile(r"(?<![A-Za-z0-9])S\d{1,2}(?:[ ]?E\d{1,3}|[ ]?-[ ]?S?\d{1,2}|(?:[ ]S\d{1,2})*)(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])Seasons?[ ]?\d", re.I),
    re.compile(r"(?<![A-Za-z0-9])\d{1,2}x\d{2,3}(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])Complete(?:[ ](?:Series|Season|Collection|Seasons))?(?![A-Za-z0-9])", re.I),
    # absolute episode numbers: "Show - 023"
    re.compile(r"[ ]-[ ]\d{2,4}(?:v\d)?(?=[ ]|$|\()"),
]
_DATE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(?:19|20)\d{2}[ .\-_]\d{2}[ .\-_]\d{2}(?![A-Za-z0-9])")
_PAREN_YEAR_RE = re.compile(r"\(((?:19|20)\d{2})\)")
_PLAIN_YEAR_RE = re.compile(r"(?<![A-Za-z0-9])((?:19|20)\d{2})(?![A-Za-z0-9])")
_COUNTRY_RE = re.compile(r"\((US|UK|AU|CA|NZ|FR|DE|JP|KR)\)", re.I)
_SEASONS_IN_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9])S(\d{1,2})(?:E\d{1,3})?(?:[ ]?-[ ]?S?(\d{1,2}))?(?![A-Za-z0-9])", re.I)


def parse_show_name(raw: str) -> ShowName:
    """Title, optional year, optional country tag and season hints from a folder or file name.

    A year is only a hint for disambiguation ("Doctor Who (2005)"); a number at the very start
    of the name is part of the title ("1883", "3 Body Problem", "24").
    """
    base, _ = _split_video_ext(raw)
    base = SITE_PREFIX_RE.sub("", base)
    text = WHITESPACE_RE.sub(" ", _desepatate(_strip_brackets(base))).strip()

    country = None
    cm = _COUNTRY_RE.search(text)
    if cm:
        country = cm.group(1).upper()
        text = (text[:cm.start()] + " " + text[cm.end():]).strip()

    cuts = []                                   # (position, is_year, year)
    for rx in _CUT_TOKENS:
        m = rx.search(text)
        if m and m.start() > 0:
            cuts.append((m.start(), False, None))
    dm = _DATE_TOKEN_RE.search(text)
    date_at = dm.start() if dm and dm.start() > 0 else None
    if date_at is not None:
        cuts.append((date_at, False, None))
    ym = None
    for m in _PAREN_YEAR_RE.finditer(text):
        if _valid_year(m.group(1)):
            ym = m
    if ym is None:
        for m in _PLAIN_YEAR_RE.finditer(text):
            if m.start() > 0 and _valid_year(m.group(1)) and (date_at is None or m.start() < date_at):
                ym = m
    year = None
    if ym is not None and ym.start() > 0:
        cuts.append((ym.start(), True, int(ym.group(1))))
    tag = RELEASE_TAG_RE.search(text)
    if tag and tag.start() > 0:
        cuts.append((tag.start(), False, None))

    if cuts:
        cuts.sort(key=lambda c: c[0])
        pos = cuts[0][0]
        # a year later than the cut still counts as a hint ("Show S01 2019 1080p" is rare, but cheap)
        year_cut = next((c for c in cuts if c[1]), None)
        year = year_cut[2] if year_cut else None
        text = text[:pos]
    title = guess_title(text, True) or _rstrip_junk(text).strip()
    title = WHITESPACE_RE.sub(" ", title).strip()

    seasons = []
    sm = _SEASONS_IN_NAME_RE.search(_desepatate(_strip_brackets(base)))
    if sm:
        a = int(sm.group(1))
        b = int(sm.group(2)) if sm.group(2) else a
        seasons = list(range(a, b + 1)) if a <= b <= a + 40 else [a]
    return ShowName(title, year, country, seasons)


def show_group_key(name: ShowName) -> str:
    """Folders and loose files with the same key belong to the same show."""
    return _norm_title(name.title)
