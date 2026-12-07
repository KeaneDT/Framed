import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from showparse import (  # noqa: E402
    is_extra_path, is_partial, parse_episode, parse_show_name, season_from_dir, show_group_key,
)


# ---- show names (folders and loose files) ------------------------------------------------
@pytest.mark.parametrize("raw,title,year,country,seasons", [
    # a typical season pack
    ("3.Body.Problem.S01.COMPLETE.1080p.NF.WEB.H264-SomeGroup[RLS]",
     "3 Body Problem", None, None, [1]),
    ("Breaking Bad (2008) Season 1-5 Complete", "Breaking Bad", 2008, None, []),
    ("Doctor Who (2005)", "Doctor Who", 2005, None, []),
    ("Doctor.Who.2005.S01.720p.BluRay.x264", "Doctor Who", 2005, None, [1]),
    ("1883", "1883", None, None, []),
    ("1923.S01.1080p.WEB.h264-GRP", "1923", None, None, [1]),
    ("24.S08.1080p", "24", None, None, [8]),
    ("Station 19 S03 1080p", "Station 19", None, None, [3]),
    ("The Office (US) S02", "The Office", None, "US", [2]),
    ("The.Office.US.S02.1080p.BluRay.x265-GRP", "The Office US", None, None, [2]),
    ("Rick.and.Morty.S07E01.1080p.WEB.h264-ETHEL.mkv", "Rick and Morty", None, None, [7]),
    ("[SubsPlease] Frieren - 12 (1080p) [ABC123].mkv", "Frieren", None, None, []),
    ("The.Daily.Show.2024.03.15.720p.WEB.mkv", "The Daily Show", None, None, []),
    ("Chernobyl.2019.1080p.BluRay.x264", "Chernobyl", 2019, None, []),
    ("Sherlock Complete Series 1080p BluRay", "Sherlock", None, None, []),
    ("Planet.Earth.II.2016.2160p.UHD", "Planet Earth II", 2016, None, []),
    ("Dark.S01.GERMAN.DL.1080p.NF.WEB-DL", "Dark", None, None, [1]),
    ("www.UIndex.org - Fargo S05E01 1080p", "Fargo", None, None, [5]),
    ("Game.of.Thrones.S01-S08.1080p", "Game of Thrones", None, None, [1, 2, 3, 4, 5, 6, 7, 8]),
    ("Better Call Saul", "Better Call Saul", None, None, []),
    ("S.W.A.T. (2017)", "S.W.A.T.", 2017, None, []),
])
def test_parse_show_name(raw, title, year, country, seasons):
    n = parse_show_name(raw)
    assert (n.title, n.year, n.country, n.seasons) == (title, year, country, seasons)


def test_group_key_merges_pack_folders_of_one_show():
    a = parse_show_name("3.Body.Problem.S01.COMPLETE.1080p.NF.WEB.H264-GRP[RLS]")
    b = parse_show_name("3 Body Problem S02 1080p WEB")
    c = parse_show_name("3 Body Problem (2024)")
    assert show_group_key(a) == show_group_key(b) == show_group_key(c)
    assert show_group_key(parse_show_name("Doctor Who (2005)")) == show_group_key(parse_show_name("Doctor Who (1963)"))


# ---- episodes ----------------------------------------------------------------------------
def ep(name, parent=None):
    r = parse_episode(name, parent)
    return None if r is None else (r.kind, r.season, r.ep_start, r.ep_end, r.date)


@pytest.mark.parametrize("name,parent,expected", [
    ("3.Body.Problem.S01E01.1080p.WEB.H264-StereotypedGazelleOfWondrousPassion.mkv", None, ("se", 1, 1, 1, None)),
    ("3.Body.Problem.S01E08.1080p.WEB.H264-StereotypedGazelleOfWondrousPassion.mkv", None, ("se", 1, 8, 8, None)),
    ("Show.S01E01E02.mkv", None, ("se", 1, 1, 2, None)),
    ("Show.S01E01-E02.mkv", None, ("se", 1, 1, 2, None)),
    ("Show.S01E01-02.mkv", None, ("se", 1, 1, 2, None)),
    ("Show S01E05-E06 1080p.mkv", None, ("se", 1, 5, 6, None)),
    ("Show.S01E01-1080p.mkv", None, ("se", 1, 1, 1, None)),
    ("Show.S01E10.720p-GRP.mkv", None, ("se", 1, 10, 10, None)),
    ("Show.S02E10.1080p.x264.mkv", None, ("se", 2, 10, 10, None)),
    ("show.1x02.avi", None, ("se", 1, 2, 2, None)),
    ("Show - 1x05 - Title.mkv", None, ("se", 1, 5, 5, None)),
    ("Season 1 Episode 5.mkv", None, ("se", 1, 5, 5, None)),
    ("Show S00E03 Special.mkv", None, ("se", 0, 3, 3, None)),
    ("s03e12.mkv", None, ("se", 3, 12, 12, None)),
    ("Show - 105.mkv", 1, ("se", 1, 5, 5, None)),
    ("Show 1080p.mkv", 1, None),
    ("Show.2019.1080p.mkv", None, None),
    ("E05.mkv", 2, ("se", 2, 5, 5, None)),
    ("Episode 7.mkv", 3, ("se", 3, 7, 7, None)),
    ("[Group] Show - 023v2 [1080p].mkv", None, ("abs", None, 23, 23, None)),
    ("[SubsPlease] Frieren - 12 (1080p) [ABC123].mkv", None, ("abs", None, 12, 12, None)),
    ("Show - 2019.mkv", None, None),
    ("The.Daily.Show.2024.03.15.720p.mkv", None, ("date", None, None, None, "2024-03-15")),
    ("Show.1920x1080.mkv", None, None),
    ("Movie.Name.2001.1080p.BluRay.x264.mkv", None, None),
])
def test_parse_episode(name, parent, expected):
    assert ep(name, parent) == expected


# ---- folders, extras, partial files ------------------------------------------------------
@pytest.mark.parametrize("name,expected", [
    ("Season 2", 2), ("Season.02", 2), ("Season 10", 10), ("S03", 3), ("S01 COMPLETE", 1),
    ("2nd Season", 2), ("Specials", 0), ("Season 0", 0), ("Season 1 (1080p)", 1),
    ("Show", None), ("Sherlock", None), ("Extras", None),
])
def test_season_from_dir(name, expected):
    assert season_from_dir(name) == expected


@pytest.mark.parametrize("parts,expected", [
    (("Extras", "x.mkv"), True),
    (("Season 1", "Show.S01E01.mkv"), False),
    (("Show.S01E01.Sample.mkv",), True),
    (("Sample", "a.mkv"), True),
    (("Featurettes", "b.mkv"), True),
    (("Season 1", "Behind The Scenes", "c.mkv"), True),
    (("Show.S01E01.1080p.mkv",), False),
    (("Samurai.Jack.S01E01.mkv",), False),
])
def test_is_extra_path(parts, expected):
    assert is_extra_path(parts) is expected


@pytest.mark.parametrize("name,expected", [
    (".e797fe3be07c17a60fae0b8e2f278d0389aa2391.parts", True),
    ("a.mkv.part", True), ("a.mkv.!qB", True), ("a.crdownload", True), (".hidden.mkv", True),
    ("x.mkv", False), ("Show.S01E01.mkv", False),
])
def test_is_partial(name, expected):
    assert is_partial(name) is expected
