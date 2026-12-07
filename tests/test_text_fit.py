"""Sweep for small visual bugs: text clipped by a fixed height / overflow, descenders cut off, tight controls.

Runs in headless Chrome over Films, Shows, details, settings and the dialogs at several window sizes. The checks are
deliberately stricter than the fonts in the test container (Windows' Segoe UI has taller line boxes than most fonts),
so a control that is only just tall enough here is reported."""
import threading

import pytest

pw = pytest.importorskip("playwright.sync_api")
from werkzeug.serving import make_server  # noqa: E402
from test_shows_integration import env  # noqa: E402,F401
from test_shows_ui import CHROME, SHOTS, rich  # noqa: E402,F401
import os  # noqa: E402

SWEEP_JS = r"""
() => {
  const out = [];
  const vis = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && +cs.opacity > 0; };
  const path = el => { const p = []; for (let e = el; e && e.nodeType === 1 && p.length < 4; e = e.parentElement)
    p.push(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '')); return p.join(' < '); };
  const clips = el => { const cs = getComputedStyle(el); return ['hidden', 'clip', 'auto', 'scroll'].includes(cs.overflowY); };
  // 1. text that sticks out of the box that clips it, or out of its own fixed-height box
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode());) {
    if (!n.nodeValue.trim()) continue;
    const el = n.parentElement; if (!el || ['SCRIPT', 'STYLE', 'OPTION', 'TEXTAREA'].includes(el.tagName) || !vis(el)) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    const rects = [...range.getClientRects()]; if (!rects.length) continue;
    const top = Math.min(...rects.map(r => r.top)), bottom = Math.max(...rects.map(r => r.bottom));
    // text inside something that scrolls may be outside the window right now: that is not clipping
    let scrolled = false;
    for (let a = el; a && a !== document.documentElement; a = a.parentElement) {
      const cs = getComputedStyle(a);
      if (['auto', 'scroll'].includes(cs.overflowY) && a.scrollHeight > a.clientHeight + 1) { scrolled = true; break; }
    }
    if (scrolled) continue;
    for (let a = el; a && a !== document.documentElement; a = a.parentElement) {
      if (!clips(a) || a === document.body) continue;
      const cs = getComputedStyle(a);
      if (cs.webkitLineClamp !== 'none' || cs.textOverflow === 'ellipsis') break;   // clamped on purpose
      const r = a.getBoundingClientRect();
      const bt = r.top + parseFloat(cs.borderTopWidth), bb = r.bottom - parseFloat(cs.borderBottomWidth);
      if (top < bt - 0.75 || bottom > bb + 0.75) out.push({ kind: 'text-clipped', el: path(el), by: path(a), text: n.nodeValue.trim().slice(0, 30), over: Math.round(Math.max(bt - top, bottom - bb) * 10) / 10 });
      break;
    }
  }
  // 2. form controls and buttons: is the content box tall enough for a line of text with descenders?
  for (const el of document.querySelectorAll('select, input[type=text], input[type=password], button, .sort-btn, .chip, .badge, .cc-tag, .detail-pill, .score-bubble, .preset-btn, .seg button')) {
    if (!vis(el)) continue;
    const cs = getComputedStyle(el); const fs = parseFloat(cs.fontSize);
    const need = fs * 1.3;                              // a line with ascenders and descenders in a tall font such as Segoe UI
    const lh = cs.lineHeight === 'normal' ? need : Math.max(parseFloat(cs.lineHeight), fs * 1.15);
    const inner = el.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
    const isField = el.tagName === 'SELECT' || el.tagName === 'INPUT';
    if (isField && inner < need - 0.5) out.push({ kind: 'control-too-tight', el: path(el), inner: Math.round(inner * 10) / 10, need: Math.round(need * 10) / 10 });
    else if (!isField && el.textContent.trim() && el.clientHeight < need + 2 - 0.5 && cs.display !== 'inline' && (parseFloat(cs.borderTopWidth) > 0 || +(cs.backgroundColor.match(/[\d.]+/g) || [0, 0, 0, 0])[3] > 0.02 || cs.backgroundColor.startsWith('rgb('))) out.push({ kind: 'pill-too-tight', el: path(el), h: el.clientHeight, need: Math.round(need) });
  }
  return out;
}
"""


def sweep(pg, label, results):
    for hit in pg.evaluate(SWEEP_JS):
        hit["where"] = label
        results.append(hit)


def fmt(results):
    seen, lines = set(), []
    for h in results:
        key = (h["kind"], h["el"], h.get("by"))
        if key in seen:
            continue
        seen.add(key)
        lines.append(str(h))
    return "\n".join(lines)


FAKE_FILMS = """() => {
  const mk = (i, t, g, res) => ({ folder: 'f' + i, title: t, year: 1990 + i, duration: 5400 + i * 600, size: 4e9, added_at: i, has_poster: false,
     metadata: { rating: 6.5 + i / 10, genres: g, resolution: res, hdr: i % 2 === 0, has_subtitles: i % 2 === 1, director: 'D', cast: 'C' } });
  movies = [mk(1, 'Gypsy Queen: A Very Long Title That Needs To Wrap Or Clip Nicely', ['Drama', 'Biography', 'History'], '1080p'),
            mk(2, 'Jaws', ['Thriller'], '2160p'), mk(3, 'Quirky Jumpy Fly', ['Comedy', 'Family'], '720p')];
  libraryLoaded = true; renderMovies();
}"""

SIZES = [(1920, 1080), (1366, 768), (1100, 800)]


def test_no_clipped_text_anywhere(rich):
    if not CHROME:
        pytest.skip("no Chrome")
    srv = make_server("127.0.0.1", 0, rich.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    results = []
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        for w, h in SIZES:
            pg = browser.new_page(viewport={"width": w, "height": h})
            pg.goto(f"http://127.0.0.1:{srv.server_port}/")
            pg.wait_for_selector("#tabSeg")
            pg.evaluate(FAKE_FILMS)
            pg.wait_for_timeout(300)
            sweep(pg, f"films {w}x{h}", results)
            # film details
            pg.click("#movie-grid .card >> nth=0")
            pg.wait_for_timeout(600)
            sweep(pg, f"film details {w}x{h}", results)
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(300)
            # sort menu + genre menu open
            pg.click("#sortBtn")
            pg.wait_for_timeout(200)
            sweep(pg, f"films sort menu {w}x{h}", results)
            if SHOTS and w == 1920:
                pg.screenshot(path=os.path.join(SHOTS, "fit-films-sort.png"))
            pg.keyboard.press("Escape")
            pg.click("#genreFilter")
            pg.wait_for_timeout(200)
            sweep(pg, f"films genre menu {w}x{h}", results)
            pg.keyboard.press("Escape")
            # shows
            pg.click("#tabSeg button[data-tab=shows]")
            pg.wait_for_selector("#shows-grid .sh-card")
            pg.wait_for_timeout(300)
            sweep(pg, f"shows {w}x{h}", results)
            pg.click("#shows-sort-btn")
            pg.wait_for_timeout(200)
            sweep(pg, f"shows sort menu {w}x{h}", results)
            pg.keyboard.press("Escape")
            pg.click("#shows-genre")
            pg.wait_for_timeout(200)
            sweep(pg, f"shows genre menu {w}x{h}", results)
            pg.keyboard.press("Escape")
            pg.click("#shows-grid .sh-card:has-text('3 Body Problem')")
            pg.wait_for_selector("#show-modal .sh-ecard")
            pg.wait_for_timeout(900)
            sweep(pg, f"show details {w}x{h}", results)
            pg.evaluate("(() => { const s = document.getElementById('sh-scroll'); s.style.scrollBehavior = 'auto'; s.scrollTop = 99999; })()")
            pg.wait_for_timeout(200)
            sweep(pg, f"show episodes {w}x{h}", results)
            pg.click("[data-act=s-del]")
            pg.wait_for_selector("#show-delete-modal", state="visible")
            pg.wait_for_timeout(450)
            sweep(pg, f"delete dialog {w}x{h}", results)
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(300)
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(300)
            pg.click("#settingsBtn")
            pg.wait_for_selector("#settings-modal", state="visible")
            pg.wait_for_timeout(600)
            sweep(pg, f"settings {w}x{h}", results)
            pg.close()
        browser.close()
    srv.shutdown()
    assert not results, "\n" + fmt(results)
