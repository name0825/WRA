import logging
import math
import re
from pathlib import Path

from wra.browser.guard import launch_guarded
from wra.browser.menu_probe import CLICK_TIMEOUT_MS
from .fixed_trap_repair import _inject_style
from .menu_position_repair import _wait_still
from .page_render import new_guarded_page, page_loader

logger = logging.getLogger(__name__)

_VIEWPORTS = ((390, 844), (768, 1024), (1280, 900))
_OWN_STYLE_RE = re.compile(r'<style data-wra-repair="anchor-offset">.*?</style>\n?', re.DOTALL)

_TARGETS_SCRIPT = """() => {
  const ids = new Set();
  for (const link of document.querySelectorAll('header a[href^="#"], nav a[href^="#"]')) {
    let id = link.getAttribute('href').slice(1);
    try { id = decodeURIComponent(id); } catch (e) {}
    if (id && (document.getElementById(id) || document.getElementsByName(id)[0])) ids.add(id);
  }
  return [...ids];
}"""

_SCROLL_SCRIPT = """(id) => (document.getElementById(id) || document.getElementsByName(id)[0]).scrollIntoView({block: 'start', behavior: 'instant'})"""

# How much of the target's first heading text lies under a header pinned to the
# top. A target that needed no scrolling is skipped: no scroll offset moves it.
_MEASURE_SCRIPT = """(id) => {
  const target = document.getElementById(id) || document.getElementsByName(id)[0];
  const heading = target.matches('h1,h2,h3,h4,h5,h6') ? target : target.querySelector('h1,h2,h3,h4,h5,h6');
  if (!heading || scrollY < 1 || !heading.checkVisibility({checkVisibilityCSS: true})) return null;
  const range = document.createRange();
  range.selectNodeContents(heading);
  const text = range.getBoundingClientRect();
  if (text.width <= 1 || text.height <= 1) return null;
  let covered = 0, bottom = 0;
  for (const el of document.querySelectorAll('header, nav, [role="banner"]')) {
    let bar = el;
    while (bar && !['fixed', 'sticky'].includes(getComputedStyle(bar).position)) bar = bar.parentElement;
    if (!bar || bar.contains(target) || target.contains(bar) || !bar.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    const box = bar.getBoundingClientRect();
    if (box.top > 1 || box.bottom <= 0 || box.width < innerWidth / 2 || box.height > innerHeight / 2) continue;
    bottom = Math.max(bottom, box.bottom);
    if (box.left < text.right && box.right > text.left) covered = Math.max(covered, Math.min(text.bottom, box.bottom) - text.top);
  }
  return {covered, bottom, margin: parseFloat(getComputedStyle(target).scrollMarginTop) || 0};
}"""


def _measure(page, html: str, load) -> list[dict]:
    """Where each in-page header link lands, at each checked width with the menu closed."""
    found = []
    for width, height in _VIEWPORTS:
        page.set_viewport_size({"width": width, "height": height})
        load(page, html)
        _wait_still(page)
        for target in page.evaluate(_TARGETS_SCRIPT):
            page.evaluate(_SCROLL_SCRIPT, target)
            _wait_still(page)
            landing = page.evaluate(_MEASURE_SCRIPT, target)
            if landing:
                found.append(landing)
    return found


def _covered(landings: list[dict]) -> list[dict]:
    return [landing for landing in landings if landing["covered"] > 1]


def repair_anchor_offset(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Keep in-page link targets from landing under a pinned header.

    Where a header link leaves part of its target's heading under a `fixed` or
    `sticky` header, `scroll-padding-top` is set to the tallest such header,
    less the target's own `scroll-margin-top`. The change is kept only if no
    heading is then covered at any checked width; otherwise the input is
    returned unchanged, as it is when Playwright is unavailable or fails to
    launch.
    """
    return _repair(html, asset_root) or (html, [])


def _repair(html: str, asset_root: str | Path | None) -> tuple[str, list[str]] | None:
    """``repair_anchor_offset``, with None when it could not run at all."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is unavailable, skipping anchor offset repair")
        return None

    try:
        with sync_playwright() as playwright, page_loader(asset_root) as load:
            browser = launch_guarded(playwright)
            try:
                page = new_guarded_page(browser, asset_root)
                page.set_default_timeout(CLICK_TIMEOUT_MS)
                landings = _measure(page, html, load)
                covered = _covered(landings)
                if not covered:
                    return html, []
                offset = math.ceil(max(landing["bottom"] for landing in landings) - min(landing["margin"] for landing in covered))
                # !important: a `:root` or utility-class offset of the page's own outranks a plain `html` rule.
                repaired = _inject_style(html, f"html {{ scroll-padding-top: {offset}px !important; }}", repair="anchor-offset")
                if _covered(_measure(page, repaired, load)):
                    logger.warning("Anchor offset repair did not uncover every target, leaving HTML as-is")
                    return html, []
            finally:
                browser.close()
    except Exception:
        logger.warning("Playwright launch failed, skipping anchor offset repair", exc_info=True)
        return None

    return repaired, [f"set scroll-padding-top to {offset}px so in-page links do not land under the pinned header"]


def reapply_anchor_offset(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Redo the repair after the header was replaced: the old offset fits the old header.

    A repair that could not run keeps the HTML, old rule included, and so does
    one that arrives at the same rule.
    """
    stripped = _OWN_STYLE_RE.sub("", html)
    result = _repair(stripped, asset_root)
    if result is None or (_OWN_STYLE_RE.findall(result[0]) == _OWN_STYLE_RE.findall(html) and _OWN_STYLE_RE.sub("", result[0]) == stripped):
        return html, []
    return result
