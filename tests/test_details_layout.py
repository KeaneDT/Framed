"""Film and show details: title cap-height level with the top of the poster, button row level with its bottom,
long text cut off with an ellipsis instead of pushing the layout. Worst-case data, several window sizes."""
import io
import json
import threading
from contextlib import closing

import pytest

pw = pytest.importorskip("playwright.sync_api")
from PIL import Image  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
from test_shows_integration import env  # noqa: E402,F401
from test_shows_ui import CHROME, SHOTS, rich  # noqa: E402,F401
import os  # noqa: E402

LONG = "Across continents and decades, five brilliant friends make earth-shattering discoveries as the laws of science unravel. " * 12
WORST = """() => {
  const mk = (i, t, tag, ov, cast) => ({ folder: 'f' + i, title: t, year: 2000 + i, duration: 5400, size: 4e9, added_at: i, has_poster: true, has_backdrop: false,
     metadata: { rating: 7.5, genres: ['Drama', 'Animation', 'Family', 'Science Fiction', 'Documentary'], resolution: '1080p', hdr: true, has_subtitles: true,
       certification: 'PG-13', audio: 'AAC 5.1', director: 'Henry Selick, Someone Else', cast, tagline: tag, overview: ov }});
  const names = Array.from({length: 40}, (_, i) => 'Actor Number' + i).join(', ');
  movies = [mk(1, 'The Nightmare Before Christmas', 'A holiday film for the whole family... except yours.', %s, 'Danny Elfman, Chris Sarandon'),
            mk(2, 'An Extremely Long Film Title That Keeps Going And Going And Going Until It Has To Wrap Onto Several Lines Of The Hero Area', 'A tagline that is also much too long for one line and keeps going and going and going and going until it wraps twice or more, honestly', %s, names),
            mk(3, 'Jaws', '', '', '')];
  libraryLoaded = true; renderMovies();
}""" % (json.dumps(LONG), json.dumps(LONG))

MEASURE = """(root) => { const r = s => { const e = document.querySelector(root + ' ' + s); return e ? e.getBoundingClientRect() : null; };
  const poster = r('.modal-main-poster'), wrap = r('.modal-info-wrapper'), row = document.querySelector(root + ' .modal-bottom-actions > div:last-child').getBoundingClientRect();
  const t = r('.modal-title'), ov = document.querySelector(root + ' .modal-overview'), top = document.querySelector(root + ' .info-top, ' + root + ' .sh-info-top').getBoundingClientRect();
  const crew = [...document.querySelectorAll(root + ' .modal-crew > div')].map(e => e.getBoundingClientRect().height);
  return { posterTop: poster.top, posterBottom: poster.bottom, posterH: poster.height, wrapTop: wrap.top, wrapBottom: wrap.bottom, rowBottom: row.bottom,
           ovShown: ov && getComputedStyle(ov).display !== 'none', ovBottom: ov && ov.getBoundingClientRect().bottom, topBottom: top.bottom, titleH: t.height,
           ovOverflow: ov ? ov.scrollHeight > ov.clientHeight + 1 : false, crew,
           pageOverflow: document.querySelector(root + ' .modal-top-section').scrollHeight - document.querySelector(root + ' .modal-top-section').clientHeight }; }"""


def glyph_top(pg, root):
    """First row of text pixels of the title, found in a screenshot of the title area on a flat dark background."""
    handle = pg.add_style_tag(content=f"{root} .modal-banner-container{{display:none!important}} {root} .modal-hero,{root} .modal-content{{background:#000!important}} "
                             f"{root} .modal-title{{color:#fff!important;text-shadow:none!important}} {root} .modal-main-poster{{visibility:hidden}}")
    x = pg.evaluate(f"document.querySelector('{root} .modal-info-wrapper').getBoundingClientRect().left")
    top = pg.evaluate(f"document.querySelector('{root} .modal-main-poster').getBoundingClientRect().top")
    png = pg.screenshot(clip={"x": x, "y": max(0, top - 40), "width": 220, "height": 120})
    pg.evaluate("el => el.remove()", handle)
    im = Image.open(io.BytesIO(png)).convert("L")
    w, h = im.size
    for y in range(h):
        if max(im.getpixel((xx, y)) for xx in range(w)) > 150:
            return max(0, top - 40) + y
    return None


SIZES = [(1920, 1080), (1600, 900), (1366, 768), (1280, 720)]


@pytest.mark.parametrize("w,h", SIZES)
def test_film_details_alignment_worst_case(rich, w, h):
    if not CHROME:
        pytest.skip("no Chrome")
    srv = make_server("127.0.0.1", 0, rich.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = browser.new_page(viewport={"width": w, "height": h})
        buf = io.BytesIO(); Image.new("RGB", (500, 750), (40, 60, 110)).save(buf, "JPEG")
        pg.route("**/api/poster*", lambda route: route.fulfill(status=200, content_type="image/jpeg", body=buf.getvalue()))
        pg.goto(f"http://127.0.0.1:{srv.server_port}/")
        pg.wait_for_selector("#tabSeg")
        pg.evaluate(WORST)
        pg.evaluate("document.getElementById('movie-grid').querySelectorAll('.card')")
        for idx in range(3):
            pg.click(f"#movie-grid .card[data-folder=f{idx + 1}]")
            pg.wait_for_selector("#modal", state="visible")
            pg.wait_for_timeout(500)
            m = pg.evaluate(MEASURE, "#modal")
            assert abs(m["wrapTop"] - m["posterTop"]) <= 1 and abs(m["wrapBottom"] - m["posterBottom"]) <= 1, m     # column == poster height
            assert abs(m["rowBottom"] - m["posterBottom"]) <= 2, m                                                    # buttons on the poster's bottom edge
            assert m["topBottom"] <= m["wrapBottom"] + 1 and m["pageOverflow"] <= 1, m                                 # nothing pushed past the poster
            assert all(c <= 40 for c in m["crew"]), m                                                                  # crew lines stay on one line
            assert m["titleH"] < m["posterH"] * 0.5, m
            if idx == 0:
                gt = glyph_top(pg, "#modal")
                tol = max(2.5, 0.055 * pg.evaluate("parseFloat(getComputedStyle(document.querySelector('%s .modal-title')).fontSize)" % '#modal'))      # ascenders overshoot capitals a little
                assert gt is not None and abs(gt - m["posterTop"]) <= tol, (gt, m["posterTop"], tol)
            if SHOTS and w == 1600:
                os.makedirs(SHOTS, exist_ok=True)
                pg.screenshot(path=os.path.join(SHOTS, f"film-details-{idx + 1}.png"))
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(300)
        browser.close()
    srv.shutdown()


@pytest.mark.parametrize("w,h", SIZES)
def test_show_details_alignment(rich, w, h):
    if not CHROME:
        pytest.skip("no Chrome")
    from contextlib import closing
    with closing(rich.shows.lib()) as c:
        row = c.execute("SELECT * FROM shows WHERE title LIKE '3 Body%'").fetchone()
        meta = json.loads(row["metadata"])
        meta.update(tagline="x", overview=LONG, cast=["Actor Number%d" % i for i in range(30)])
        c.execute("UPDATE shows SET metadata=?, title=? WHERE id=?", (json.dumps(meta),
                  "An Extremely Long Show Title That Keeps Going And Going Until It Must Wrap Onto Several Lines Of The Hero Area", row["id"]))
        c.commit()
    srv = make_server("127.0.0.1", 0, rich.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = browser.new_page(viewport={"width": w, "height": h})
        pg.goto(f"http://127.0.0.1:{srv.server_port}/")
        pg.click("#tabSeg button[data-tab=shows]")
        pg.click("#shows-grid .sh-card:has-text('An Extremely')")
        pg.wait_for_selector("#show-modal .sh-ecard")
        pg.wait_for_timeout(900)
        m = pg.evaluate(MEASURE, "#show-modal")
        assert abs(m["wrapTop"] - m["posterTop"]) <= 1 and abs(m["wrapBottom"] - m["posterBottom"]) <= 1, m
        assert abs(m["rowBottom"] - m["posterBottom"]) <= 2, m
        assert m["topBottom"] <= m["wrapBottom"] + 1 and m["pageOverflow"] <= 1, m
        gt = glyph_top(pg, "#show-modal")
        tol = max(2.5, 0.055 * pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#show-modal .modal-title')).fontSize)"))
        assert gt is not None and abs(gt - m["posterTop"]) <= tol, (gt, m["posterTop"], tol)
        if SHOTS and w == 1600:
            pg.screenshot(path=os.path.join(SHOTS, "show-details-worst.png"))
        browser.close()
    srv.shutdown()


def test_toolbar_icon_buttons_are_identical(rich):
    if not CHROME:
        pytest.skip("no Chrome")
    srv = make_server("127.0.0.1", 0, rich.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = browser.new_page(viewport={"width": 1500, "height": 900}, device_scale_factor=2)
        pg.goto(f"http://127.0.0.1:{srv.server_port}/")
        pg.wait_for_selector("#tabSeg")
        for tab in ("films", "shows"):
            pg.click(f"#tabSeg button[data-tab={tab}]")
            pg.wait_for_timeout(300)
            info = pg.evaluate("""() => [...document.querySelectorAll('.nav-right > .control-group:last-child .icon-btn')].filter(b => b.getBoundingClientRect().width).map(b => {
                const r = b.getBoundingClientRect(), s = b.querySelector('svg:not([style*="none"])'), sr = s.getBoundingClientRect(), cs = getComputedStyle(s);
                return { id: b.id, w: r.width, h: r.height, top: r.top, sw: sr.width, sh: sr.height, stroke: cs.strokeWidth, dx: (sr.left + sr.width / 2) - (r.left + r.width / 2),
                         dy: (sr.top + sr.height / 2) - (r.top + r.height / 2), glyph: b.textContent.trim() }; })""")
            assert len(info) >= 3, info
            for b in info:
                assert (b["w"], b["h"]) == (36, 36) and (b["sw"], b["sh"]) == (20, 20) and b["stroke"] == info[0]["stroke"], b
                assert abs(b["dx"]) < 0.6 and abs(b["dy"]) < 0.6 and b["glyph"] == "", b       # svg only, centred
                assert b["top"] == info[0]["top"], b
            if SHOTS:
                os.makedirs(SHOTS, exist_ok=True)
                box = pg.evaluate("(() => { const r = document.querySelector('.nav-right').getBoundingClientRect(); return {x: r.left - 420, y: 0, width: r.width + 440, height: r.bottom + 6}; })()")
                pg.screenshot(path=os.path.join(SHOTS, f"toolbar-{tab}.png"), clip={"x": max(0, box["x"]), "y": 0, "width": min(1500, box["width"]), "height": box["height"]})
        browser.close()
    srv.shutdown()


def test_segmented_controls_are_equal_and_centred(rich):
    if not CHROME:
        pytest.skip("no Chrome")
    srv = make_server("127.0.0.1", 0, rich.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = browser.new_page(viewport={"width": 1400, "height": 900})
        pg.goto(f"http://127.0.0.1:{srv.server_port}/")
        pg.wait_for_selector("#tabSeg")
        pg.click("#settingsBtn")
        pg.wait_for_selector("#settingsDensity", state="visible")
        pg.wait_for_timeout(500)
        res = pg.evaluate("""() => [...document.querySelectorAll('.seg')].filter(e => e.getBoundingClientRect().width).map(seg => {
            const sr = seg.getBoundingClientRect(), bs = [...seg.querySelectorAll('button')].map(b => b.getBoundingClientRect());
            const pad = 3 + 1;                         // padding + border
            return { id: seg.id, widths: bs.map(b => Math.round(b.width * 10) / 10), left: bs[0].left - sr.left, right: sr.right - bs[bs.length - 1].right,
                     texts: [...seg.querySelectorAll('button')].map(b => { const r = document.createRange(); r.selectNodeContents(b); const t = r.getBoundingClientRect(), br = b.getBoundingClientRect();
                         return Math.abs((t.left + t.width / 2) - (br.left + br.width / 2)); }) }; })""")
        assert res
        for seg in res:
            assert max(seg["widths"]) - min(seg["widths"]) <= 0.6, seg
            assert abs(seg["left"] - seg["right"]) <= 1, seg
            assert max(seg["texts"]) <= 0.6, seg
        if SHOTS:
            pg.locator("#settingsDensity").screenshot(path=os.path.join(SHOTS, "seg-density.png"))
        browser.close()
    srv.shutdown()
