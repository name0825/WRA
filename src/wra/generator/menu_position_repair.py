import logging
import re
from pathlib import Path

from wra.browser.guard import launch_guarded
from wra.browser.menu_probe import ANIMATION_CAP_MS, CLICK_TIMEOUT_MS, DETECT_SCRIPT, RETARGET_SCRIPT, SNAPSHOT_SCRIPT, SETTLE_MS, STATE_SCRIPT, _VISIBILITY_HELPERS, _settle
from .fixed_trap_repair import _inject_style
from .page_render import new_guarded_page, page_loader

logger = logging.getLogger(__name__)

_VIEWPORT = {"width": 390, "height": 844}
_GUARD_WIDTHS = (390, 700, 820, 1280)
_QUIET_MS = 150
_OWN_STYLE_RE = re.compile(r'<style data-wra-repair="menu-position">.*?</style>\n?', re.DOTALL)

# Finds the absolutely positioned menu that resolved against the initial
# containing block and opened below the screen, and names the element that
# should contain it: the nearest header, else the nearest wrapper holding the
# toggle too.
_FIND_TARGET_SCRIPT = """() => {
  const root = document.documentElement;
  const contains = (s) => s.position !== 'static' || s.transform !== 'none' || s.translate !== 'none' || s.scale !== 'none' || s.rotate !== 'none'
    || s.perspective !== 'none' || s.filter !== 'none' || (s.backdropFilter && s.backdropFilter !== 'none')
    || /paint|layout|strict|content/.test(s.contain) || /transform|perspective|filter/.test(s.willChange) || s.containerType !== 'normal';
  const selectorFor = (el, stop = root) => {
    const path = [];
    for (let e = el; e && e !== stop; e = e.parentElement) {
      if (stop === root && e.id && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) { path.unshift('#' + CSS.escape(e.id)); break; }
      let n = 1;
      for (let p = e.previousElementSibling; p; p = p.previousElementSibling) if (p.tagName === e.tagName) n++;
      path.unshift(`${e.tagName.toLowerCase()}:nth-of-type(${n})`);
    }
    return path.join(' > ');
  };
  const toggle = document.querySelector('[data-wra-toggle]');
  for (const link of document.querySelectorAll('[data-wra-link]')) {
    let menu = null;
    for (let e = link; e && e !== document.body; e = e.parentElement) if (getComputedStyle(e).position === 'absolute') menu = e;
    if (!menu || !menu.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    if (menu.getBoundingClientRect().top + scrollY < innerHeight - 1) continue;
    let contained = false;
    for (let e = menu.parentElement; e; e = e.parentElement) if (contains(getComputedStyle(e))) { contained = true; break; }
    if (contained) continue;
    let target = menu.parentElement.closest('header');
    for (let e = menu.parentElement; !target && e && e !== document.body; e = e.parentElement) if (e.contains(toggle)) target = e;
    if (!target) continue;
    const outer = selectorFor(target), within = selectorFor(menu, target);
    return {target: outer, within, menu: `${outer} > ${within}`};
  }
  return null;
}"""

# What the closed page shows: menu links on screen, whether the toggle is
# there, and the boxes of the other absolutely positioned elements inside the
# target, which would move if the new containing block changed where they
# resolve.
_CLOSED_STATE_SCRIPT = (
    "([target, menu]) => {"
    + _VISIBILITY_HELPERS
    + r"""
  const toggle = document.querySelector('[data-wra-toggle]');
  const skip = document.querySelector(menu);
  return {
    links: [...document.querySelectorAll('[data-wra-link]')].filter(inView).length,
    toggle: !!toggle && inView(toggle),
    boxes: [...document.querySelector(target).querySelectorAll('*')].filter(e => !(skip && skip.contains(e)) && getComputedStyle(e).position === 'absolute' && e.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}))
      .map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); }),
  };
}"""
)

_TOGGLE_SHOWN_SCRIPT = "() => { const t = document.querySelector('[data-wra-toggle]'); return !!t && t.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) && t.getBoundingClientRect().width > 0; }"


# Waits until the fonts, the finite animations and the header/menu boxes hold
# still for a quiet spell, instead of sleeping for a fixed time.
_STILL_SCRIPT = """async ([quiet, cap]) => {
  const boxes = () => [...document.querySelectorAll('header, header *, nav, nav *, [data-wra-link], [data-wra-toggle]')].map(e => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return [r.x, r.y, r.width, r.height, s.display, s.visibility, s.opacity].join();
  }).join(';') + document.documentElement.scrollHeight;
  const busy = () => document.fonts.status === 'loading' || document.getAnimations().some(a => a.playState === 'running' && a.effect && a.effect.getComputedTiming().endTime !== Infinity);
  const end = performance.now() + cap;
  let last = boxes(), since = performance.now();
  while (performance.now() < end) {
    await new Promise(r => requestAnimationFrame(r));
    const now = boxes();
    if (now !== last || busy()) { last = now; since = performance.now(); }
    else if (performance.now() - since >= quiet) return;
  }
}"""


def _wait_still(page) -> None:
    page.evaluate(_STILL_SCRIPT, [_QUIET_MS, SETTLE_MS + ANIMATION_CAP_MS])


def _load_closed(page, html: str, load) -> dict:
    page.set_viewport_size(_VIEWPORT)
    load(page, html)
    _wait_still(page)
    return page.evaluate(DETECT_SCRIPT)


def _tap(page) -> None:
    page.evaluate(SNAPSHOT_SCRIPT)
    page.locator("[data-wra-toggle]").first.click()
    _wait_still(page)


def _links_shown(page, links: int) -> bool:
    """Whether the tapped menu is on screen, giving a late opening the probe's full settle before saying no."""
    if page.evaluate(STATE_SCRIPT)["visible"] * 2 >= links:
        return True
    _settle(page)
    return page.evaluate(STATE_SCRIPT)["visible"] * 2 >= links


def _open_menu(page, html: str, load) -> bool:
    """Tap the menu toggle as the menu probe does; True when a closed menu stays off screen."""
    found = _load_closed(page, html, load)
    links = found["links"]
    if not links or not found["toggle"] or found["visible"] * 2 >= links:
        return False
    start_url = page.url.split("#")[0]
    _tap(page)
    if page.url.split("#")[0] != start_url or _links_shown(page, links):
        return False
    moved = page.evaluate(RETARGET_SCRIPT)
    return not moved or page.evaluate(STATE_SCRIPT)["visible"] * 2 < moved


def _menu_opens(page, html: str, load) -> bool:
    found = _load_closed(page, html, load)
    links = found["links"]
    if not links or not found["toggle"] or found["visible"] * 2 >= links:
        return False
    _tap(page)
    if _links_shown(page, links):
        return True
    moved = page.evaluate(RETARGET_SCRIPT)
    return bool(moved) and page.evaluate(STATE_SCRIPT)["visible"] * 2 >= moved


def _toggle_breakpoint(page, html: str, load) -> int | None:
    """The widest viewport still showing the toggle; None when the widest one does too."""
    _load_closed(page, html, load)
    low, high = _VIEWPORT["width"], _GUARD_WIDTHS[-1]
    page.set_viewport_size({"width": high, "height": _VIEWPORT["height"]})
    if page.evaluate(_TOGGLE_SHOWN_SCRIPT):
        return None
    while high - low > 1:
        middle = (low + high) // 2
        page.set_viewport_size({"width": middle, "height": _VIEWPORT["height"]})
        if page.evaluate(_TOGGLE_SHOWN_SCRIPT):
            low = middle
        else:
            high = middle
    return low


def _closed_states(page, found: dict, widths: list[int], expected: list[dict] | None = None) -> list[dict] | None:
    """The loaded page's closed state at each width; None at the first one that breaks from ``expected``."""
    states = []
    for index, width in enumerate(widths):
        page.set_viewport_size({"width": width, "height": _VIEWPORT["height"]})
        _wait_still(page)
        states.append(page.evaluate(_CLOSED_STATE_SCRIPT, [found["target"], found["menu"]]))
        if expected is not None and not _keeps_closed_page(expected[index], states[-1]):
            return None
    return states


def _keeps_closed_page(old: dict, new: dict) -> bool:
    """No menu link newly on screen while closed, none gone where no toggle can bring it back, nothing else moved."""
    return new["boxes"] == old["boxes"] and new["links"] <= old["links"] and (new["toggle"] or new["links"] == old["links"])


def _candidates(found: dict, breakpoint_width: int | None):
    target = found["target"]
    positioned = f"@layer base {{ :where({target}) {{ position: relative; }} }}"
    yield positioned
    # A menu whose only closed state was being off screen needs one once it is positioned.
    hidden = f'{target}:has([aria-expanded="false"]) > {found["within"]} {{ display: none; }}'
    if breakpoint_width is not None:
        hidden = f"@media (max-width: {breakpoint_width}.98px) {{ {hidden} }}"
    yield f"{positioned}\n{hidden}"


def repair_menu_position(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Position the header of a mobile menu that opens below the screen.

    An opened `position: absolute; top: 100%` menu with no positioned ancestor
    resolves 100% against the viewport and lands under it. The header gets
    `position: relative` at zero specificity in the base layer, so any position
    the page sets itself still wins. The change is kept only if the links are
    then off screen before the tap, on screen after it, and the closed page is
    otherwise the same at each checked width;
    otherwise the input is returned unchanged, as it is when Playwright is
    unavailable or fails to launch.
    """
    return _repair(html, asset_root) or (html, [])


def _repair(html: str, asset_root: str | Path | None) -> tuple[str, list[str]] | None:
    """``repair_menu_position``, with None when it could not run at all."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is unavailable, skipping menu position repair")
        return None

    try:
        with sync_playwright() as playwright, page_loader(asset_root) as load:
            browser = launch_guarded(playwright)
            try:
                page = new_guarded_page(browser, asset_root)
                page.set_default_timeout(CLICK_TIMEOUT_MS)
                if not _open_menu(page, html, load):
                    return html, []
                found = page.evaluate(_FIND_TARGET_SCRIPT)
                if not found:
                    return html, []
                breakpoint_width = _toggle_breakpoint(page, html, load)
                widths = sorted({*_GUARD_WIDTHS, *((breakpoint_width, breakpoint_width + 1) if breakpoint_width else ())})
                before = _closed_states(page, found, widths)
                for style in _candidates(found, breakpoint_width):
                    repaired = _inject_style(html, style, repair="menu-position")
                    if _menu_opens(page, repaired, load):
                        _load_closed(page, repaired, load)
                        if _closed_states(page, found, widths, before) is not None:
                            break
                else:
                    logger.warning("Menu position repair did not bring the menu on screen cleanly, leaving HTML as-is")
                    return html, []
            finally:
                browser.close()
    except Exception:
        logger.warning("Playwright launch failed, skipping menu position repair", exc_info=True)
        return None

    return repaired, [f"positioned {found['target']} so its mobile menu opens under it instead of below the screen"]


def reapply_menu_position(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Redo the repair after the header was replaced: the old rule names the old markup.

    A repair that could not run keeps the HTML, old rule included.
    """
    return _repair(_OWN_STYLE_RE.sub("", html), asset_root) or (html, [])
