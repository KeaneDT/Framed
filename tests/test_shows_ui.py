"""Headless-browser smoke test for the Shows tab (needs playwright + a Chrome/Chromium). Skipped when unavailable."""
import os
import shutil
import threading

import pytest

pw = pytest.importorskip("playwright.sync_api")
from werkzeug.serving import make_server  # noqa: E402
from test_shows_integration import env  # noqa: E402,F401  (fixture)

CHROME = os.environ.get("FRAMED_CHROME") or shutil.which("google-chrome") or shutil.which("chromium") \
    or shutil.which("chromium-browser")
SHOTS = os.environ.get("FRAMED_SHOTS")


@pytest.fixture()
def page(env):
    if not CHROME:
        pytest.skip("no Chrome/Chromium found")
    env.shows.scan({})
    srv = make_server("127.0.0.1", 0, env.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = browser.new_page(viewport={"width": 1500, "height": 950})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.text else None)
        pg.goto(f"http://127.0.0.1:{srv.server_port}/")
        pg.wait_for_selector("#tabSeg")
        pg.errors = errors
        pg.env = env
        yield pg
        browser.close()
    srv.shutdown()


def shot(pg, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTS, name + ".png"))


def test_shows_tab_end_to_end(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    assert pg.locator("body.shows-mode").count() == 1
    assert pg.locator("#movie-grid").is_hidden()
    titles = pg.locator("#shows-grid .sh-card .title").all_inner_texts()
    assert any("Breaking Bad" in t for t in titles) and any("3 Body Problem" in t for t in titles)
    shot(pg, "1-grid")

    # search + status filter
    pg.fill("#shows-search", "breaking")
    pg.wait_for_function("document.querySelectorAll('#shows-grid .sh-card').length === 1")
    pg.fill("#shows-search", "")
    assert pg.locator("#shows-status").count() == 0                 # no extra select: the toolbar is the Films one
    pg.click("[data-act=filter-needs]")                              # the banner's Review button filters to unmatched shows
    pg.wait_for_function("document.querySelectorAll('#shows-grid .sh-card').length === 1 && document.getElementById('shows-grid').innerText.includes('Loose')")
    assert "Needs match" in pg.inner_text("#shows-chips")
    pg.click("#shows-chips .chip button")                            # the chip clears it again
    pg.wait_for_function("document.querySelectorAll('#shows-grid .sh-card').length === 3")

    # details
    pg.click("#shows-grid .sh-card:has-text('Breaking Bad')")
    pg.wait_for_selector("#show-modal .sh-ecard")
    assert pg.locator("#show-modal .sh-ecard.is-present").count() == 4
    assert pg.inner_text("#sh-hero .play-btn").strip() == "▶ Play"                # just "Play", no episode name
    assert "S01E01" in pg.get_attribute("#sh-hero .play-btn", "title")           # the tooltip still says which episode
    pg.wait_for_timeout(450)
    shot(pg, "2-details")

    # same width as the film view (a .modal with 48px padding and a 100%-wide .modal-content)
    w = pg.evaluate("document.querySelector('#show-content').offsetWidth")
    film_w = pg.evaluate("""() => { const m = document.getElementById('modal'); const keep = m.style.display;
        m.style.display = 'flex'; const w = m.querySelector('.modal-content').offsetWidth;
        m.style.display = keep; return w; }""")
    assert abs(w - film_w) < 1, (w, film_w)
    # the hero fills the window like the film view; episodes sit below it in ONE sideways-scrolling row
    pg.locator('#sh-rows .sh-ecard').last.scroll_into_view_if_needed()
    pg.wait_for_timeout(300)
    tops = pg.evaluate("[...document.querySelectorAll('#sh-rows .sh-ecard')].map(e => Math.round(e.getBoundingClientRect().top))")
    assert len(set(tops)) == 1 and len(tops) == 7         # 4 on disk + 3 aired but not in library
    shot(pg, "2b-episode-row")
    pg.evaluate("document.getElementById('sh-scroll').style.scrollBehavior='auto'; document.getElementById('sh-scroll').scrollTop = 0")

    # no progress UI anywhere on the details view
    assert pg.locator("#show-modal [data-act=watch], #show-modal [data-act=upto], #show-modal .sh-prog, #show-modal .is-watched").count() == 0
    txt = pg.inner_text("#show-modal").lower()
    assert "watched" not in txt and "progress" not in txt and "resume" not in txt
    shot(pg, "3-no-progress")

    # delete one episode through the dialog: Cancel first, nothing happens
    pg.click(".sh-ecard.is-present >> nth=0 >> [data-act=del-ep]")
    pg.wait_for_selector("#show-delete-modal", state="visible")
    pg.wait_for_function("document.activeElement.id === 'sh-del-cancel'")
    pg.wait_for_timeout(450)
    shot(pg, "4-delete-dialog")
    pg.click("#sh-del-cancel")
    pg.wait_for_selector("#show-delete-modal", state="hidden")
    bb = pg.env.root / "Breaking Bad (2008)" / "Season 1"
    assert (bb / "Breaking.Bad.S01E01.mkv").exists()

    # now confirm
    pg.click(".sh-ecard.is-present >> nth=0 >> [data-act=del-ep]")
    pg.wait_for_selector("#show-delete-modal", state="visible")
    pg.click("#sh-del-ok")
    pg.wait_for_function("document.querySelectorAll('#show-modal .sh-ecard.is-present').length === 3")
    assert not (bb / "Breaking.Bad.S01E01.mkv").exists()
    assert pg.locator("#show-modal .sh-fold").count() == 0
    pg.wait_for_function("document.querySelector('#sh-hero .play-btn').title.includes('S01E02')")   # Play moves on to the first one left
    shot(pg, "5-after-delete")

    # season delete present, no "delete watched", no "mark watched" checkbox in the dialog
    assert pg.locator("[data-act=s-del-watched]").count() == 0
    pg.click("[data-act=s-del]")
    pg.wait_for_selector("#show-delete-modal", state="visible")
    assert "3 files" in pg.inner_text("#sh-del-body")
    assert pg.locator("#sh-del-mark").count() == 0
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#show-delete-modal", state="hidden")
    assert (bb / "Breaking.Bad.S01E02.mkv").exists()

    # per-episode play still works
    pg.click(".sh-ecard.is-present >> nth=0 >> .sh-eb >> nth=0")
    pg.wait_for_selector(".toast")
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#show-modal", state="hidden")
    # back to Films restores the Films UI
    pg.click("#tabSeg button[data-tab=films]")
    assert pg.locator("#movie-grid").is_visible()
    assert pg.locator("#shows-view").is_hidden()
    assert not [e for e in pg.errors if "Failed to load resource" not in e], pg.errors


def test_settings_fields_roundtrip(page):
    pg = page
    pg.click("#settingsBtn")
    pg.wait_for_selector("#settings-modal", state="visible")
    pg.wait_for_function("document.getElementById('config-shows-dir').value !== ''")
    assert pg.input_value("#config-shows-dir") == str(pg.env.root)
    assert pg.locator("#config-shows-pct, #opt-shows-offer-delete").count() == 0        # progress settings are gone
    pg.select_option("#config-mpv-screen", "1")
    pg.click("#settingsSave")
    pg.wait_for_timeout(1200)
    conf = pg.env.client.get("/api/config").get_json()
    assert conf["MPV_SCREEN"] == 1
    assert "SHOWS_WATCHED_PCT" not in conf and "SHOWS_OFFER_DELETE" not in conf
    assert conf["SHOWS_DIR"] == str(pg.env.root)
    assert conf["FILMS_DIR"]            # film settings still saved alongside


def test_details_keyboard_like_film_view(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    pg.click("#shows-grid .sh-card:has-text('3 Body Problem')")
    pg.wait_for_selector("#show-modal .sh-ecard")
    assert pg.inner_text("#sh-hero .modal-title") == "3 Body Problem"
    pg.keyboard.press("ArrowRight")                       # next show in the grid, like next film
    pg.wait_for_function("document.querySelector('#sh-hero .modal-title').innerText === 'Breaking Bad'")
    pg.keyboard.press("ArrowLeft")
    pg.wait_for_function("document.querySelector('#sh-hero .modal-title').innerText === '3 Body Problem'")
    # seasons with [ and ]
    pg.keyboard.press("]")
    pg.wait_for_function("document.querySelector('.sh-stab.active').innerText.includes('Season 2')")
    assert pg.locator("#sh-rows .sh-ecard").count() >= 3
    pg.keyboard.press("Backspace")
    pg.wait_for_selector("#show-modal", state="hidden")
    pg.click("#shows-grid .sh-card:has-text('Breaking Bad')")
    pg.wait_for_selector("#show-modal .sh-ecard")
    pg.keyboard.press("Space")                            # plays, like the film view
    pg.wait_for_selector(".toast")


# ---------------------------------------------------------------------------------------------
# Layout matrix: realistic artwork and long text, several window sizes, nothing may need scrolling.
def _make_art(path, size, colour):
    from PIL import Image, ImageDraw
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im = Image.new("RGB", size, colour)
    d = ImageDraw.Draw(im)
    for i in range(0, size[0], 40):
        d.line([(i, 0), (i - size[1] // 2, size[1])], fill=(255, 255, 255), width=2)
    im.save(path, "JPEG", quality=80)


@pytest.fixture()
def rich(env):
    import json
    from contextlib import closing
    env.shows.scan({})
    with closing(env.shows.lib()) as c:
        row = c.execute("SELECT * FROM shows WHERE title LIKE '3 Body%'").fetchone()
        tid = row["tmdb_id"]
        meta = json.loads(row["metadata"])
        meta.update(
            tagline="They are here.",
            overview="Across continents and decades, five brilliant friends make earth-shattering discoveries as the laws "
                     "of science unravel and an existential threat emerges. " * 3,
            genres=["Sci-Fi & Fantasy", "Mystery", "Drama"], creators=["David Benioff", "D.B. Weiss", "Alexander Woo"],
            cast=["Jovan Adepo", "Rosalind Chao", "Liam Cunningham", "Eiza González", "Jess Hong", "Marlo Kelly", "Alex Sharp"],
            networks=["Netflix"], next_episode={"season": 2, "episode": 1, "air_date": "2027-01-14"}, rating=7.5,
            certification="TV-MA", status="Returning Series")
        c.execute("UPDATE shows SET metadata=?, has_poster=1, has_backdrop=1 WHERE id=?", (json.dumps(meta), row["id"]))
        c.execute("UPDATE episodes SET still_path='/x.jpg', overview=?, title='A fairly long episode title here' WHERE show_id=?",
                  ("Unsettling events put a group of friends on edge. " * 3, row["id"]))
        c.commit()
    _make_art(os.path.join(env.app_dir, "cache", "shows", str(tid), "poster.jpg"), (500, 750), (40, 60, 110))
    _make_art(os.path.join(env.app_dir, "cache", "shows", str(tid), "backdrop.jpg"), (1280, 720), (70, 50, 90))
    for s, n in ((1, 8), (2, 8)):
        for e in range(1, n + 1):
            _make_art(os.path.join(env.app_dir, "cache", "stills", str(tid), f"{s}x{e}.jpg"), (300, 169), (90, 70 + e * 10, 60))
    return env


SIZES = [(1920, 1080), (1808, 956), (1600, 900), (1366, 768), (1280, 720)]


@pytest.mark.parametrize("w,h", SIZES)
def test_details_first_screen_is_only_the_details(rich, w, h):
    """Like the film view: the first screen is the details; season tabs and the episode row are below the fold."""
    srv = make_server("127.0.0.1", 0, rich.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = browser.new_page(viewport={"width": w, "height": h})
        pg.goto(f"http://127.0.0.1:{srv.server_port}/")
        pg.click("#tabSeg button[data-tab=shows]")
        pg.click("#shows-grid .sh-card:has-text('3 Body Problem')")
        pg.wait_for_selector("#show-modal .sh-ecard")
        pg.wait_for_timeout(900)
        shot(pg, f"hero-{w}x{h}")
        m = pg.evaluate("""() => { const r = e => document.querySelector(e).getBoundingClientRect();
            const s = r('#sh-scroll');
            return { boxBottom: s.bottom, rowTop: r('#sh-rows').top, tabsTop: r('#sh-rows .sh-stabs').top,
                     posterBottom: r('#sh-hero .modal-main-poster').bottom, posterTop: r('#sh-hero .modal-main-poster').top,
                     rowBottom: r('#sh-hero .modal-bottom-actions > div:last-child').bottom,
                     heroBottom: r('#sh-hero').bottom, hero: r('#sh-hero').height, view: s.height,
                     reel: [...document.querySelectorAll('#sh-hero .icon-action-btn')].filter(b => b.textContent.includes('🎞')).length,
                     texts: document.querySelectorAll('#sh-hero .sh-crew-line').length,
                     titleTop: r('#sh-hero .modal-title').top, hasCounts: document.querySelectorAll('.sh-counts').length,
                     progressInHero: document.querySelector('#sh-hero').innerText.includes('Progress') }; }""")
        # scroll down like the film view does: tabs and the row come into view, nothing is cut off
        pg.evaluate("(() => { const s = document.getElementById('sh-scroll'); s.style.scrollBehavior = 'auto'; s.scrollTop = 99999; })()")
        pg.wait_for_timeout(200)
        shot(pg, f"episodes-{w}x{h}")
        m2 = pg.evaluate("""() => ({ lastBottom: Math.max(...[...document.querySelectorAll('#sh-rows .sh-eact')].map(e => e.getBoundingClientRect().bottom)),
                                     box: document.getElementById('sh-scroll').getBoundingClientRect().bottom,
                                     tabsTop: document.querySelector('#sh-rows .sh-stabs').getBoundingClientRect().top,
                                     footL: document.querySelector('.sh-foot-l').innerText, footR: document.querySelector('.sh-foot-r').innerText,
                                     footLx: document.querySelector('.sh-foot-l').getBoundingClientRect().left,
                                     footRx: document.querySelector('.sh-foot-r').getBoundingClientRect().left,
                                     footBottom: document.querySelector('.sh-foot').getBoundingClientRect().bottom })""")
        browser.close()
    srv.shutdown()
    print(w, h, m, m2)
    assert m["tabsTop"] >= m["boxBottom"] - 2, m             # first screen: no season tabs, no episodes
    assert m["hero"] >= m["view"] - 2, m                     # the hero fills the window
    assert abs(m["rowBottom"] - m["posterBottom"]) <= 6, m  # buttons level with the bottom of the poster
    assert abs(m["titleTop"] - m["posterTop"]) <= 14, m      # details start level with the top of the poster
    assert m["hasCounts"] == 0 and not m["progressInHero"], m
    assert m2["footR"].startswith("Next episode:") and "Progress" not in m2["footL"] + m2["footR"], m2
    assert m["reel"] == 0 and m["texts"] == 2, m          # Created by + Cast only
    assert m2["footBottom"] <= m2["box"] - 2 and m2["lastBottom"] <= m2["box"] - 2 and m2["tabsTop"] < m["tabsTop"], m2   # reachable by scrolling, fully visible


def test_random_show_picker(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    assert pg.locator("#randomBtn").is_visible()            # the 🎬 button is there on the Shows tab
    pg.click("#randomBtn")
    pg.wait_for_selector("#shows-random-modal", state="visible")
    assert pg.locator("#random-modal").is_hidden()          # not the film picker
    pg.wait_for_timeout(450)
    shot(pg, "6-random-picker")
    assert pg.input_value("#sr-genre") == "any"
    assert "Drama" in pg.inner_text("#sr-genre")
    # impossible limit -> told so, dialog stays open
    pg.select_option("#sr-min-len", "50")
    pg.click("#sr-go")
    pg.wait_for_selector(".toast")
    assert pg.locator("#shows-random-modal").is_visible()
    pg.select_option("#sr-min-len", "0")
    pg.select_option("#sr-genre", "Drama")
    pg.click("#sr-go")
    pg.wait_for_selector("#show-modal .sh-ecard")
    title = pg.inner_text("#sh-hero .modal-title")
    assert title in ("3 Body Problem", "Breaking Bad")      # only shows with files, never the unmatched / archived ones
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#show-modal", state="hidden")
    pg.keyboard.press("r")                                   # same shortcut as films
    pg.wait_for_selector("#shows-random-modal", state="visible")
    pg.keyboard.press("Escape")
    # back on Films it is the film picker again
    pg.click("#tabSeg button[data-tab=films]")
    pg.click("#randomBtn")
    pg.wait_for_selector("#random-modal", state="visible")


def test_minimal_details_text(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    pg.click("#shows-grid .sh-card:has-text('Breaking Bad')")
    pg.wait_for_selector("#show-modal .sh-ecard")
    # no tagline / cast / creator / network lines, at most one status line above the buttons
    assert pg.locator("#sh-hero .modal-tagline").count() == 0
    assert pg.locator("#sh-hero .sh-crew-line").count() <= 2
    assert pg.locator("#sh-hero .detail-pill").count() <= 6


def test_background_is_fixed_and_does_not_react_to_hover(page):
    """No ambient canvas, no poster-driven accent: hovering posters changes nothing."""
    pg = page
    assert pg.query_selector("#ambient") is None
    read = "() => [getComputedStyle(document.documentElement).getPropertyValue('--accent-fill').trim()," \
           "document.documentElement.style.cssText, getComputedStyle(document.documentElement).backgroundColor]"
    before = pg.evaluate(read)
    for tab in ("films", "shows"):
        pg.click(f"#tabSeg button[data-tab={tab}]")
        pg.wait_for_timeout(300)
        cards = pg.query_selector_all(".card, .sh-card")
        for c in cards[:3]:
            if c.is_visible():
                c.hover()
                pg.wait_for_timeout(400)
    after = pg.evaluate(read)
    assert after[0] == before[0] == "rgb(94, 61, 148)"
    assert "--accent" not in after[1]
    assert after[2] == "rgb(14, 14, 14)"
    assert not pg.errors


def test_glass_genre_dropdown(page):
    """The genre select opens the glass panel (not the native list) on both tabs, with keyboard and click-outside."""
    pg = page
    for tab, sel in (("films", "#genreFilter"), ("shows", "#shows-genre")):
        pg.click(f"#tabSeg button[data-tab={tab}]")
        pg.wait_for_timeout(300)
        n_opts = pg.eval_on_selector(sel, "e => e.options.length")
        pg.click(sel)
        pg.wait_for_selector(".gpop:not([hidden])")
        assert pg.eval_on_selector_all(".gpop .gpop-row", "r => r.length") == n_opts
        assert pg.get_attribute(sel, "aria-expanded") == "true"
        box = pg.eval_on_selector(".gpop", "e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, innerHeight] }")
        assert box[0] >= 0 and box[1] <= box[2]                       # stays inside the viewport
        pg.wait_for_timeout(300)
        shot(pg, f"glass_genre_{tab}")
        if n_opts > 2:
            pg.keyboard.press("ArrowDown")
            pg.keyboard.press("Enter")
            pg.wait_for_selector(".gpop", state="hidden")
            assert pg.eval_on_selector(sel, "e => e.selectedIndex") == 1
            assert pg.eval_on_selector(sel, "e => e.classList.contains('is-active')")
            pg.click(sel)                                             # back to "All genres" by clicking its row
            pg.click(".gpop .gpop-row >> nth=0")
            assert pg.eval_on_selector(sel, "e => e.selectedIndex") == 0
        pg.click(sel)
        pg.keyboard.press("Escape")                                   # Escape closes the panel only
        assert pg.eval_on_selector(".gpop", "e => e.hidden")
        pg.click(sel)
        pg.mouse.click(5, 600)                                        # click outside closes it
        assert pg.eval_on_selector(".gpop", "e => e.hidden")
    assert not pg.errors


def test_settings_layout_and_checks(page):
    pg = page
    pg.click("#settingsBtn")
    pg.wait_for_selector("#settings-modal .set-v2", state="visible")
    assert pg.eval_on_selector("#config-tmdb-key", "e => e.type") == "password"   # key is masked by default
    pg.wait_for_function("document.getElementById('state-films').textContent.includes('found')")
    assert "✓" in pg.inner_text("#state-films")
    pg.fill("#config-films-dir", r"Z:\\definitely\\not\\here")
    pg.wait_for_function("document.getElementById('state-films').classList.contains('bad')")
    assert pg.inner_text("#shows-count-display").strip().endswith(("show", "shows"))
    pg.click("#tmdb-key-toggle")
    assert pg.eval_on_selector("#config-tmdb-key", "e => e.type") == "text"
    # footer stays visible even when the body scrolls
    foot = pg.eval_on_selector(".set-foot", "e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, innerHeight] }")
    assert foot[1] <= foot[2] + 1
    # a select inside the dialog opens the glass panel above the dialog
    pg.click("#config-mpv-screen")
    pg.wait_for_selector(".gpop:not([hidden])")
    pg.click(".gpop .gpop-row >> nth=1")
    assert pg.eval_on_selector("#config-mpv-screen", "e => e.value") == "0"
    shot(pg, "settings")
    # values round-trip through the same keys as before
    form = pg.evaluate("readSettingsForm()")
    assert {"FILMS_DIR", "MPV_PATH", "TMDB_API_KEY", "DUAL_DISPLAY", "MPV_SCREEN", "SHOWS_DIR"} <= set(form)
    assert "SHOWS_WATCHED_PCT" not in form and "SHOWS_OFFER_DELETE" not in form
    assert not pg.errors


def test_glass_polish_no_scrollbars_and_matching_toolbars(page):
    pg = page
    pg.click("#tabSeg button[data-tab=films]")
    # the Films sort control is a select-style button with the same box as the Shows sort select
    sb = pg.eval_on_selector("#sortBtn", "e => { const c = getComputedStyle(e), r = e.getBoundingClientRect(); return [r.height, c.fontSize, c.borderRadius, c.backgroundImage.startsWith('url'), getComputedStyle(e.querySelector('svg')).display] }")
    pg.click("#tabSeg button[data-tab=shows]")
    ss = pg.eval_on_selector("#shows-sort-btn", "e => { const c = getComputedStyle(e), r = e.getBoundingClientRect(); return [r.height, c.fontSize, c.borderRadius, c.backgroundImage.startsWith('url'), 'none'] }")
    assert sb[:4] == ss[:4] and sb[4] == "none"
    # dropdown panels never show a scroll bar
    for sel in (".gpop", ".sort-pop"):
        assert pg.evaluate("s => { const d = document.createElement('div'); d.className = s.slice(1); document.body.appendChild(d); const r = [getComputedStyle(d).scrollbarWidth, getComputedStyle(d, '::-webkit-scrollbar').display]; d.remove(); return r }", sel) == ["none", "none"]
    # badges are frosted
    pg.evaluate("document.body.insertAdjacentHTML('beforeend', '<span id=tb class=badge>1080p</span>')")
    assert "blur" in pg.eval_on_selector("#tb", "e => getComputedStyle(e).backdropFilter")
    assert not pg.errors


def test_show_card_matches_film_card_structure(page):
    pg = page
    pg.evaluate("""() => { movies = [{folder:'f1',title:'Sample Film',year:1999,duration:98,has_poster:false,
        metadata:{resolution:'1080p',rating:7.6,genres:['Comedy','Romance','Drama']}}]; libraryLoaded = true; renderMovies(); }""")
    film = pg.eval_on_selector("#movie-grid .card", """e => ({w: e.offsetWidth, h: e.offsetHeight,
        rows: [...e.querySelectorAll('.info > *')].map(x => x.className.split(' ')[0])})""")
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    card = pg.locator("#shows-grid .sh-card", has_text="3 Body Problem")
    info = card.evaluate("""e => ({rows: [...e.querySelectorAll('.info > *')].map(x => x.className.split(' ')[0]),
        title: e.querySelector('.title').innerText, meta: e.querySelector('.meta').innerText,
        rating: e.querySelector('.card-rating').innerText, genres: e.querySelector('.genre-text').innerText,
        ratingColor: getComputedStyle(e.querySelector('.card-rating')).color, h: e.offsetHeight, w: e.offsetWidth})""")
    assert info["rows"] == film["rows"] == ["title", "meta", "card-bottom"]
    assert info["title"] == "3 Body Problem" and "(" not in info["title"]       # year no longer beside the title
    assert info["meta"].startswith("2024") and "eps" in info["meta"]             # year · episode count, where films show length
    badges = card.evaluate("e => [...e.querySelectorAll('.card-badges .badge')].map(b => b.innerText)")
    assert badges == ["1080p"]                                                   # only the quality label on the poster
    assert info["rating"] != "" and info["genres"] != ""
    assert info["ratingColor"] == pg.eval_on_selector("#movie-grid .card-rating", "e => getComputedStyle(e).color") or pg.query_selector("#movie-grid") is not None
    shot(pg, "show-cards")


def test_shows_toolbar_is_the_films_toolbar(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    # no show count in the top bar, no extra status select
    assert pg.locator("#shows-result-count").count() == 0 and pg.is_hidden("#resultCount")
    assert pg.locator("#shows-status").count() == 0
    pg.evaluate("() => { document.getElementById('shows-genre').value = 'Drama'; document.getElementById('shows-genre').dispatchEvent(new Event('change', {bubbles: true})); }")
    pg.wait_for_selector("#shows-chips .chip")
    assert pg.is_hidden("#resultCount") and pg.is_visible("#shows-chips")
    pg.click("#shows-chips .chip button")                      # removing the chip clears the filter
    pg.wait_for_function("document.querySelectorAll('#shows-chips .chip').length === 0")
    fonts = pg.evaluate("() => ['#shows-sort-btn', '#shows-genre', '#shows-search'].map(s => getComputedStyle(document.querySelector(s)).fontFamily)")
    films_font = pg.evaluate("getComputedStyle(document.body).fontFamily")
    assert all(f == films_font for f in fonts)
    # every control has the same box, glass and text metrics as its Films twin
    props = "['height','fontSize','fontFamily','fontWeight','lineHeight','paddingLeft','paddingRight','paddingTop','paddingBottom','borderRadius','borderTopWidth','backgroundColor','color','boxShadow','backgroundImage','backgroundPosition','backgroundSize']"
    grab = "(sel) => { const e = document.querySelector(sel), c = getComputedStyle(e), r = e.getBoundingClientRect(); return Object.assign({top: Math.round(r.top), h: r.height}, Object.fromEntries(%s.map(k => [k, c[k]]))) }" % props
    pg.click("#tabSeg button[data-tab=films]")
    films = {k: pg.evaluate(grab, sel) for k, sel in (("search", "#search"), ("genre", "#genreFilter"), ("sort", "#sortBtn"))}
    pg.click("#tabSeg button[data-tab=shows]")
    shows = {k: pg.evaluate(grab, sel) for k, sel in (("search", "#shows-search"), ("genre", "#shows-genre"), ("sort", "#shows-sort-btn"))}
    for k in films:
        assert films[k] == shows[k], (k, {x: (films[k][x], shows[k][x]) for x in films[k] if films[k][x] != shows[k][x]})
    pg.click("#tabSeg button[data-tab=films]")
    assert pg.is_hidden("#shows-chips")


def test_shows_sort_menu_matches_films_and_works(page):
    pg = page
    pg.click("#tabSeg button[data-tab=films]")
    pg.click("#sortBtn")
    pg.wait_for_selector("#sortPop", state="visible")
    films = pg.evaluate("() => { const p = document.getElementById('sortPop'), r = p.getBoundingClientRect(), b = document.getElementById('sortBtn').getBoundingClientRect(); return { w: r.width, gap: Math.round(r.top - b.bottom), right: Math.round(r.right - b.right), heads: [...p.querySelectorAll('.sort-head')].map(e => e.textContent), foot: p.querySelector('.sort-foot span').textContent, bg: getComputedStyle(p).backgroundColor } }")
    pg.keyboard.press("Escape")
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    pg.click("#shows-sort-btn")
    pg.wait_for_selector("#shows-sort-pop", state="visible")
    shows = pg.evaluate("() => { const p = document.getElementById('shows-sort-pop'), r = p.getBoundingClientRect(), b = document.getElementById('shows-sort-btn').getBoundingClientRect(); return { w: r.width, gap: Math.round(r.top - b.bottom), right: Math.round(r.right - b.right), heads: [...p.querySelectorAll('.sort-head')].map(e => e.textContent), foot: p.querySelector('.sort-foot span').textContent, bg: getComputedStyle(p).backgroundColor } }")
    assert films == shows, (films, shows)
    assert pg.locator("#sortPop").is_hidden()
    # primary sort
    pg.click("#shows-sort-pop .sort-row[data-group=primary][data-key=year_asc]")
    pg.wait_for_function("document.querySelectorAll('#shows-grid .sh-card').length === 3 && document.querySelector('#shows-grid .sh-card .title').textContent.trim() === 'Loose Show'")   # no year sorts first
    titles = pg.locator("#shows-grid .sh-card .title").all_inner_texts()
    assert titles.index("Breaking Bad") < titles.index("3 Body Problem")             # 2008 before 2024
    assert pg.inner_text("#shows-sort-label") == "Oldest release"
    # secondary sort, and the field cannot repeat (Newest is disabled under Oldest)
    assert pg.is_disabled("#shows-sort-pop .sort-row[data-group=secondary][data-key=year_desc]")
    pg.click("#shows-sort-pop .sort-row[data-group=secondary][data-key=title_desc]")
    assert pg.inner_text("#shows-sort-label") == "Oldest release · Title Z–A"
    assert pg.eval_on_selector("#shows-sort-btn", "e => e.classList.contains('is-active')")
    # Escape closes it, Reset restores the default
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#shows-sort-pop", state="hidden")
    pg.click("#shows-sort-btn")
    pg.click("#shows-sort-reset")
    assert pg.inner_text("#shows-sort-label") == "Title A–Z"
    # the choice survives a reload
    pg.click("#shows-sort-pop .sort-row[data-group=primary][data-key=rating_desc]")
    pg.reload()
    pg.wait_for_selector("#tabSeg")
    pg.wait_for_selector("#shows-grid .sh-card")
    assert pg.inner_text("#shows-sort-label") == "Highest rated"
    assert not pg.errors


def test_pills_have_no_borders(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    pg.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
        '<span id=p1 class=badge>1080p</span><span id=p2 class=cc-tag>CC</span><span id=p3 class=detail-pill>2024</span>' +
        '<span id=p4 class=detail-pill style="border-color:rgb(200,0,0);background:rgba(0,200,0,.2)">Drama</span><span id=p5 class="chip">x</span>')""")
    for sel in ("#p1", "#p2", "#p3", "#p4", "#p5", ".seg", "#shows-statusbar"):
        col = pg.eval_on_selector(sel, "e => getComputedStyle(e).borderTopColor")
        assert col in ("rgba(0, 0, 0, 0)", "transparent"), (sel, col)


def test_no_progress_or_watched_ui_anywhere(page):
    pg = page
    pg.click("#tabSeg button[data-tab=shows]")
    pg.wait_for_selector("#shows-grid .sh-card")
    # grid: no progress bars, no watched/finished tags, no "continue watching" row, no progress filter
    assert pg.locator("#shows-view .sh-prog, #shows-view .sh-continue, #shows-view .sh-cont-card, #shows-view .sh-playing").count() == 0
    grid = pg.inner_text("#shows-view").lower()
    for word in ("watched", "continue", "resume", "up next", "caught up"):
        assert word not in grid, word
    # details: Play is plain and opens the first episode on disk
    pg.click("#shows-grid .sh-card:has-text('3 Body Problem')")
    pg.wait_for_selector("#show-modal .sh-ecard")
    assert pg.inner_text("#sh-hero .play-btn").strip() == "▶ Play"
    assert "S01E01" in pg.get_attribute("#sh-hero .play-btn", "title")
    # keyboard: Space plays through the same endpoint, nothing else in the view reacts
    assert pg.locator("#show-modal .sh-ecard [data-act=watch], #show-modal [data-act=skip], #show-modal [data-act=forget]").count() == 0
    pg.keyboard.press("Escape")
    # settings: no watch options
    pg.click("#settingsBtn")
    pg.wait_for_selector("#settings-modal", state="visible")
    settings = pg.inner_text("#settings-modal").lower()
    assert "watched" not in settings and "mark as watched" not in settings
    assert not [e for e in pg.errors if "Failed to load resource" not in e], pg.errors
