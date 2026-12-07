"""Name-cleaning helpers shared by the film and show pipelines.

Moved verbatim out of app.py so the show parser can reuse them. Pure functions and
constants only: no Flask, no database, no network.
"""
import re
import time

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".flv", ".webm", ".mpg", ".mpeg"}
SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}
IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png']
MIN_FEATURE_SIZE = 50 * 1024 * 1024

CURRENT_YEAR = time.localtime().tm_year
MIN_YEAR, MAX_YEAR = 1888, CURRENT_YEAR + 2

STANDARD_RE = re.compile(r"^(.*?) \((\d{4})\) \[(\d+)m\]$")
YEAR_PAREN_RE = re.compile(r"\(([12]\d{3})\)")
PLAIN_YEAR_RE = re.compile(r"\b([12]\d{3})\b")
BRACKET_RE = re.compile(r"[\[\{]([^\]\}]*)[\]\}]")
ACRONYM_RE = re.compile(r"\b(?:[A-Za-z]\.){2,}")
ACRONYM_TAIL_RE = re.compile(r"(?:\b[A-Za-z]\.){2,}$")
DOT_SEP_RE = re.compile(r"\.(?=\S)")
WHITESPACE_RE = re.compile(r"\s{2,}")
TRAIL_JUNK_RE = re.compile(r"[\s\-_\(\[]+$")


# --- NAME CLEANING -----------------------------------------------------------
def _valid_year(value) -> bool:
    try:
        return MIN_YEAR <= int(value) <= MAX_YEAR
    except (TypeError, ValueError):
        return False


def _split_video_ext(name: str):
    lower = name.lower()
    for ext in VIDEO_EXTENSIONS:
        if lower.endswith(ext):
            return name[:-len(ext)], name[-len(ext):]
    return name, ""


def _strip_brackets(text: str) -> str:
    """Drop [tags] and {tags}, but keep a bracketed year by converting it to parentheses."""
    def repl(m):
        inner = m.group(1).strip()
        return f" ({inner}) " if _valid_year(inner) else " "
    return BRACKET_RE.sub(repl, text)


def _desepatate(text: str) -> str:
    """Turn scene separators (dots, underscores) into spaces without destroying acronyms."""
    stash = []

    def protect(m):
        value = m.group(0)
        # An acronym's final dot often doubles as the separator: S.W.A.T.2003
        if m.end() < len(text) and text[m.end()].isalnum():
            value += " "
        stash.append(value)
        return f"\x00{len(stash) - 1}\x00"

    out = ACRONYM_RE.sub(protect, text)
    out = out.replace("_", " ")
    out = DOT_SEP_RE.sub(" ", out)
    out = re.sub(r"\s*\.\s*$", "", out)
    if " " not in out and "-" in out:
        out = out.replace("-", " ")
    for i, value in enumerate(stash):
        out = out.replace(f"\x00{i}\x00", value)
    return out


def _rstrip_junk(text: str) -> str:
    previous = None
    while text != previous:
        previous = text
        text = TRAIL_JUNK_RE.sub("", text)
        if text.endswith(".") and not ACRONYM_TAIL_RE.search(text):
            text = text[:-1]
    return text


def clean_name(name: str, is_dir: bool) -> str:
    """Normalise a raw folder/file name into 'Title (Year)' (+ original extension for files)."""
    base, ext = (name, "") if is_dir else _split_video_ext(name)
    base = WHITESPACE_RE.sub(" ", _desepatate(_strip_brackets(base))).strip()

    paren = [m for m in YEAR_PAREN_RE.finditer(base) if _valid_year(m.group(1))]
    plain = [m for m in PLAIN_YEAR_RE.finditer(base) if _valid_year(m.group(1))]
    match = paren[-1] if paren else (plain[-1] if plain else None)

    if match:
        title = _rstrip_junk(base[:match.start()]).strip()
        if title:
            base = f"{title} ({match.group(1)})"

    return WHITESPACE_RE.sub(" ", base).strip() + ext


# --- YEAR-LESS NAMES ---------------------------------------------------------
# Release tags that mark where the real title ends. Deliberately excludes words that are
# also common title words (cam, ts, tc, web, hd, ...) so "Cam (2018)" style titles survive.
RELEASE_TAG_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?:2160|1440|1080|720|576|480)[pi]|4k|uhd|"
    r"hdts|hd-?cam|cam-?rip|hdtc|pre-?dvd|dvd-?scr|dvd-?rip|br-?rip|bd-?rip|blu-?ray|"
    r"web-?dl|web-?rip|hd-?rip|hdtv|remux|"
    r"x26[45]|h ?26[45]|hevc|avc|xvid|divx|10-?bit|"
    r"aac(?:\d(?: \d)?)?|ac-?3|e-?ac-?3|dd[p+]?\d?(?: \d)?|dts(?:-?hd)?|atmos|truehd|"
    r"\d+(?:[.,]\d+)?\s?[gm]b"
    r")(?![A-Za-z0-9])", re.I)
SITE_PREFIX_RE = re.compile(
    r"^\s*(?:www\.)?[\w-]+\.(?:com|net|org|in|cc|to|ws|ink|blue|world|run|mx|me|tv|xyz|club|lol)\s*[-\u2013\u2014]\s*", re.I)
_LANG_WORDS = (r"hindi|tamil|telugu|malayalam|kannada|bengali|punjabi|marathi|english|eng|hin|tam|tel|"
               r"dual|multi|audio|dubbed|org|clean|esubs?|subs?|proper|repack|extended|uncut")
TRAIL_LANG_RE = re.compile(rf"[\s\-_]+(?:{_LANG_WORDS})$", re.I)
PAREN_LANG_RE = re.compile(rf"\(\s*(?:(?:{_LANG_WORDS})[\s,&+/-]*)+\)", re.I)


def guess_title(name: str, is_dir: bool = True) -> str:
    """Best-effort title from a raw name that has no usable year: cut at the first release tag."""
    base, _ = (name, "") if is_dir else _split_video_ext(name)
    base = SITE_PREFIX_RE.sub("", base)
    base = WHITESPACE_RE.sub(" ", _desepatate(_strip_brackets(base))).strip()
    base = WHITESPACE_RE.sub(" ", PAREN_LANG_RE.sub(" ", base)).strip()
    tag = RELEASE_TAG_RE.search(base)
    if tag and tag.start() > 0:
        base = base[:tag.start()]
    base = _rstrip_junk(base.strip())
    # Language / edition words trailing the title ("Kalki 2898-AD Hindi")
    while True:
        trimmed = TRAIL_LANG_RE.sub("", base)
        if trimmed == base or not trimmed.strip():
            break
        base = trimmed
    return WHITESPACE_RE.sub(" ", _rstrip_junk(base)).strip()


def _norm_title(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _sanitize_for_fs(name: str) -> str:
    """Windows forbids these in path components; keep the name usable."""
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = name.rstrip(" .")
    return WHITESPACE_RE.sub(" ", name).strip()
