import logging
import re
from pathlib import Path

from wra.browser.guard import launch_guarded
from wra.browser.menu_probe import CLICK_TIMEOUT_MS, STATE_SCRIPT, _VISIBILITY_HELPERS
from .fixed_trap_repair import _inject_style, mask_raw_text
from .menu_position_repair import _FIND_TARGET_SCRIPT, _VIEWPORT, _links_shown, _load_closed, _tap, _toggle_breakpoint, _wait_still
from .page_render import new_guarded_page, page_loader

logger = logging.getLogger(__name__)

_WIDE_WIDTH = 1280
_OWN_STYLE_RE = re.compile(r'<style data-wra-repair="menu-toggle">.*?</style>\n?', re.DOTALL)

_SELECTOR_HELPER = r"""
  const selectorFor = (el) => {
    const path = [];
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      if (e.id && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) { path.unshift('#' + CSS.escape(e.id)); break; }
      let n = 1;
      for (let p = e.previousElementSibling; p; p = p.previousElementSibling) if (p.tagName === e.tagName) n++;
      path.unshift(`${e.tagName.toLowerCase()}:nth-of-type(${n})`);
    }
    return path.join(' > ');
  };
"""

# Remembers every element that could be the menu, a container of most nav links
# without the toggle in it, as it is before the tap.
_REMEMBER_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const toggle = document.querySelector('[data-wra-toggle]');
  const want = new Set([...document.querySelectorAll('[data-wra-link]')].map(a => a.getAttribute('href')).filter(h => !HOME.test(h)));
  window.__wraMenus = [...document.querySelectorAll('body *')].filter(e => {
    if (e.contains(toggle) || toggle.contains(e) || e.closest('footer')) return false;
    const got = new Set([...e.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).filter(h => want.has(h)));
    return got.size >= 2 && got.size * 2 >= want.size;
  }).map(el => ({
    el,
    attrs: Object.fromEntries([...el.attributes].map(a => [a.name, a.value])),
    visible: [...el.querySelectorAll('a[href]')].filter(inView).length,
    displayed: el.checkVisibility(),
    box: JSON.stringify(el.getBoundingClientRect()),
  }));
}"""
)

# Names the innermost of those elements whose class or attributes the tap
# changed, and the selector of its open state. Its links become the tracked ones.
_CHANGED_MENU_SCRIPT = (
    "() => {"
    + _SELECTOR_HELPER
    + r"""
  const tokens = (value) => (value || '').split(/\s+/).filter(Boolean);
  const changes = ({el, attrs}) => {
    const old = tokens(attrs.class), now = [...el.classList];
    const parts = [...now.filter(c => !old.includes(c)).map(c => '.' + CSS.escape(c)), ...old.filter(c => !now.includes(c)).map(c => `:not(.${CSS.escape(c)})`)];
    for (const name of new Set([...Object.keys(attrs), ...el.getAttributeNames()])) {
      if (name === 'class' || name === 'style' || name.startsWith('data-wra-') || attrs[name] === (el.getAttribute(name) ?? undefined)) continue;
      parts.push(el.hasAttribute(name) ? `[${CSS.escape(name)}="${CSS.escape(el.getAttribute(name))}"]` : `:not([${CSS.escape(name)}])`);
    }
    return parts.join('');
  };
  const changed = window.__wraMenus.filter(m => m.el.isConnected && (changes(m) || (m.attrs.style || '') !== (m.el.getAttribute('style') || '')));
  const menu = changed[changed.length - 1];
  if (!menu) return null;
  document.querySelectorAll('[data-wra-link]').forEach(a => a.removeAttribute('data-wra-link'));
  const links = [...menu.el.querySelectorAll('a[href]')];
  links.forEach((a, i) => a.setAttribute('data-wra-link', i));
  const r = menu.el.getBoundingClientRect();
  return {
    selector: selectorFor(menu.el), state: changes(menu), links: links.length,
    visibleBefore: menu.visible, displayedBefore: menu.displayed, unmoved: JSON.stringify(r) === menu.box,
    translatedAway: getComputedStyle(menu.el).translate !== 'none' && (r.left >= innerWidth - 1 || r.right <= 1 || r.top >= innerHeight - 1 || r.bottom <= 1),
  };
}"""
)

_TRACK_SCRIPT = """(selector) => {
  document.querySelectorAll('[data-wra-link]').forEach(a => a.removeAttribute('data-wra-link'));
  const menu = document.querySelector(selector);
  const links = menu ? [...menu.querySelectorAll('a[href]')] : [];
  links.forEach((a, i) => a.setAttribute('data-wra-link', i));
  return links.length;
}"""

# Finds the header or nav element that shows the menu's own links next to the
# toggle: in its header, or on its row when it has none, holding nothing but
# links the menu has too, each of them once.
_FIND_COPY_SCRIPT = (
    "(selector) => {"
    + _VISIBILITY_HELPERS
    + _SELECTOR_HELPER
    + r"""
  const toggle = document.querySelector('[data-wra-toggle]'), menu = document.querySelector(selector);
  if (!toggle || !menu || !inView(toggle)) return null;
  const hrefs = new Set([...menu.querySelectorAll('a[href]')].map(a => a.getAttribute('href')));
  const head = toggle.closest('header'), row = toggle.getBoundingClientRect();
  const beside = (el) => { if (head) return head.contains(el); const r = el.getBoundingClientRect(); return r.top < row.bottom && r.bottom > row.top; };
  let best = null, most = 1;
  for (const el of document.querySelectorAll('header *, nav, nav *')) {
    if (el.contains(toggle) || el.contains(menu) || menu.contains(el) || toggle.contains(el) || el.closest('footer,main,section,article') || !beside(el)) continue;
    const links = [...el.querySelectorAll('a[href]')], own = links.map(a => a.getAttribute('href'));
    if (links.length < most || links.length * 2 < hrefs.size || new Set(own).size !== own.length || !own.every(h => hrefs.has(h))) continue;
    if (links.some(a => /logo|brand/i.test(a.className + ' ' + a.id)) || links.filter(inView).length * 2 < links.length) continue;
    const loose = [...el.querySelectorAll('button,input,select,img,svg')].some(e => !e.closest('a'));
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let text = '';
    while (walker.nextNode()) if (!walker.currentNode.parentElement.closest('a')) text += walker.currentNode.data;
    if (loose || /[\p{L}\p{N}]/u.test(text)) continue;
    best = el; most = links.length;
  }
  return best && selectorFor(best);
}"""
)

_BOXES_SCRIPT = (
    "([selector, wide]) => {"
    + _VISIBILITY_HELPERS
    + r"""
  const skip = document.querySelector(selector);
  const boxes = [...document.querySelectorAll('body *')].filter(e => !(skip && skip.contains(e))).map(e => {
    const r = e.getBoundingClientRect();
    return [r.x, r.y, r.width, r.height].map(Math.round).join() + getComputedStyle(e).display;
  });
  if (wide && skip) boxes.push(`menu links shown: ${[...skip.querySelectorAll('a[href]')].filter(inView).length}`);
  return boxes;
}"""
)

_UNNAMED_TOGGLE_SCRIPT = """() => {
  const control = 'button,summary,a[href],[role=button]';
  const toggle = document.querySelector('[data-wra-toggle]')?.closest(control);
  if (!toggle) return null;
  const heard = (e) => !e.closest('[aria-hidden=true]') && e.checkVisibility({checkVisibilityCSS: true});
  const labelled = (toggle.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean).map(id => document.getElementById(id)).some(e => e && e.textContent.trim());
  const named = labelled || ['aria-label', 'title'].some(n => (toggle.getAttribute(n) || '').trim())
    || [...toggle.querySelectorAll('[alt],[aria-label],svg > title')].some(e => !e.closest('[aria-hidden=true]') && (e.getAttribute('alt') || e.getAttribute('aria-label') || (e.tagName === 'title' && e.textContent) || '').trim());
  if (named) return null;
  const walker = document.createTreeWalker(toggle, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) if (walker.currentNode.data.trim() && !walker.currentNode.parentElement.closest('svg') && heard(walker.currentNode.parentElement)) return null;
  const tag = toggle.tagName.toLowerCase();
  const want = new Set([...document.querySelectorAll('[data-wra-link]')].map(a => a.getAttribute('href')));
  const target = document.getElementById(toggle.getAttribute('aria-controls') || '');
  const controls = !!target && [...target.querySelectorAll('a[href]')].some(a => want.has(a.getAttribute('href')));
  return {tag, controls, index: [...document.querySelectorAll(tag)].indexOf(toggle), korean: /^ko\\b/i.test(document.documentElement.lang)};
}"""


def _inspect(page, html: str, load) -> dict | None:
    """Tap the toggle once and describe the menu it changes; None when the page has no menu toggle."""
    found = _load_closed(page, html, load)
    if not found["links"] or not found["toggle"]:
        return None
    unnamed = page.evaluate(_UNNAMED_TOGGLE_SCRIPT)
    start_url = page.url.split("#")[0]
    page.evaluate(_REMEMBER_SCRIPT)
    _tap(page)
    if page.url.split("#")[0] != start_url:
        return None
    menu = page.evaluate(_CHANGED_MENU_SCRIPT)
    if menu is None:
        opened = found["visible"] * 2 < found["links"] and _links_shown(page, found["links"])
        return {"unnamed": unnamed, "menu": None, "opened": opened}
    shown_before = menu["visibleBefore"] * 2 >= menu["links"]
    shown_after = _links_shown(page, menu["links"])
    menu["target"] = None if shown_after else page.evaluate(_FIND_TARGET_SCRIPT)
    menu["always_shown"] = shown_before and shown_after and menu["unmoved"]
    return {"unnamed": unnamed, "menu": menu, "opened": shown_after and not shown_before, "stuck": not shown_before and not shown_after}


def _menu_works(page, html: str, selector: str, load) -> bool:
    """Whether the menu's links are off screen, on screen after a tap, and off screen again after a second one."""
    if not _load_closed(page, html, load)["toggle"]:
        return False
    links = page.evaluate(_TRACK_SCRIPT, selector)
    if not links or page.evaluate(STATE_SCRIPT)["visible"]:
        return False
    _tap(page)
    if not _links_shown(page, links):
        return False
    _tap(page)
    return page.evaluate(STATE_SCRIPT)["visible"] == 0


def _boxes(page, html: str, selector: str, widths: list[int], load) -> list[list[str]]:
    """The box of every element outside ``selector`` on the closed page at each width."""
    _load_closed(page, html, load)
    boxes = []
    for width in widths:
        page.set_viewport_size({"width": width, "height": _VIEWPORT["height"]})
        _wait_still(page)
        boxes.append(page.evaluate(_BOXES_SCRIPT, [selector, width > _VIEWPORT["width"]]))
    return boxes


def _up_to(breakpoint_width: int | None, rules: str) -> str:
    return rules if breakpoint_width is None else f"@media (max-width: {breakpoint_width}.98px) {{\n{rules}\n}}"


def _fix_opening(page, html: str, seen: dict, load) -> tuple[str, str] | None:
    menu = seen["menu"]
    if not menu or not menu["state"]:
        return None
    selector, target = menu["selector"], menu["target"]
    opened, closed = f"{selector}{menu['state']}", f"{selector}:not({menu['state']})"
    if menu["always_shown"]:
        rules = f"{closed} {{ display: none !important; }}"
    elif seen["stuck"] and target and menu["displayedBefore"]:
        rules = f"@layer base {{ :where({target['target']}) {{ position: relative; }} }}\n{closed} {{ display: none !important; }}"
    elif seen["stuck"] and menu["translatedAway"]:
        # Without the visibility rule the links of the closed menu would still take keyboard focus off screen.
        rules = f"{opened} {{ translate: none !important; }}\n{closed} {{ visibility: hidden !important; }}"
    else:
        return None

    breakpoint_width = _toggle_breakpoint(page, html, load)
    # Without a media query, hiding the closed menu would hide the desktop navigation too.
    if breakpoint_width is None and menu["always_shown"]:
        return None
    repaired = _inject_style(html, _up_to(breakpoint_width, rules), repair="menu-toggle")
    if not _menu_works(page, repaired, selector, load):
        return None
    widths = [_WIDE_WIDTH] if breakpoint_width is None else [breakpoint_width + 1, _WIDE_WIDTH]
    if not menu["always_shown"]:
        widths.insert(0, _VIEWPORT["width"])
    if _boxes(page, repaired, selector, widths, load) != _boxes(page, html, selector, widths, load):
        return None
    return repaired, f"made the menu toggle open and close {selector}"


def _fix_duplicate(page, html: str, seen: dict, load) -> tuple[str, str] | None:
    if not seen["menu"] or not seen["opened"]:
        return None
    selector = seen["menu"]["selector"]
    _load_closed(page, html, load)
    copy = page.evaluate(_FIND_COPY_SCRIPT, selector)
    if not copy:
        return None
    breakpoint_width = _toggle_breakpoint(page, html, load)
    if breakpoint_width is None:
        return None
    repaired = _inject_style(html, _up_to(breakpoint_width, f"{copy} {{ display: none !important; }}"), repair="menu-toggle")
    if not _menu_works(page, repaired, selector, load):
        return None
    widths = [breakpoint_width + 1, _WIDE_WIDTH]
    if _boxes(page, repaired, selector, widths, load) != _boxes(page, html, selector, widths, load):
        return None
    return repaired, f"hid the links of {copy} that repeat the mobile menu next to its toggle"


def _fix_name(page, html: str, seen: dict, load) -> tuple[str, str] | None:
    unnamed = seen["unnamed"]
    if not unnamed or not (seen["opened"] or unnamed["controls"]):
        return None
    starts = [match.end() for match in re.finditer(rf"<{unnamed['tag']}(?=[\s/>])", mask_raw_text(html), flags=re.IGNORECASE)]
    if unnamed["index"] >= len(starts):
        return None
    label, at = "메뉴" if unnamed["korean"] else "Menu", starts[unnamed["index"]]
    repaired = f'{html[:at]} aria-label="{label}"{html[at:]}'
    _load_closed(page, repaired, load)
    if page.evaluate("() => document.querySelector('[data-wra-toggle]')?.closest('button,summary,a[href],[role=button]')?.getAttribute('aria-label')") != label:
        return None
    return repaired, f'named the menu toggle "{label}"'


def repair_menu_toggle(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Repair a mobile menu whose toggle does not work, repeats visible links or has no name.

    A tap that changes the menu's class or attributes without bringing it on
    screen, or without ever hiding it, gets rules for that state. Links shown
    next to the toggle that the menu repeats are hidden while the toggle is
    shown, and a toggle without an accessible name gets a label. Each repair is
    kept only if it holds in the browser. The input is returned unchanged when
    none does and when Playwright is unavailable or fails to launch.
    """
    return _repair(html, asset_root) or (html, [])


def reapply_menu_toggle(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Redo the repair after the header was replaced: the old rules name the old markup.

    A repair that could not run keeps the HTML, old rules included, and so does
    one that arrives at the same rules.
    """
    stripped = _OWN_STYLE_RE.sub("", html)
    result = _repair(stripped, asset_root)
    if result is None or (_OWN_STYLE_RE.findall(result[0]) == _OWN_STYLE_RE.findall(html) and _OWN_STYLE_RE.sub("", result[0]) == stripped):
        return html, []
    return result


def _repair(html: str, asset_root: str | Path | None) -> tuple[str, list[str]] | None:
    """``repair_menu_toggle``, with None when it could not run at all."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is unavailable, skipping menu toggle repair")
        return None

    repaired, repairs, failed = html, [], False
    try:
        with sync_playwright() as playwright, page_loader(asset_root) as load:
            browser = launch_guarded(playwright)
            try:
                page = new_guarded_page(browser, asset_root)
                page.set_default_timeout(CLICK_TIMEOUT_MS)
                seen = _inspect(page, html, load)
                for fix in (_fix_opening, _fix_duplicate, _fix_name):
                    if seen is None:
                        break
                    try:
                        result = fix(page, repaired, seen, load)
                    except Exception:
                        logger.warning("Menu toggle repair step failed: %s", fix.__name__, exc_info=True)
                        failed = True
                        continue
                    if result:
                        repaired, message = result
                        repairs.append(message)
                        if fix is not _fix_name:
                            seen = _inspect(page, repaired, load)
            finally:
                browser.close()
    except Exception:
        logger.warning("Menu toggle repair stopped early", exc_info=True)
        failed = True
    if failed and not repairs:
        return None
    return repaired, repairs
