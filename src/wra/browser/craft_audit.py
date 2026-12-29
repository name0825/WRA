from __future__ import annotations

import logging
import time
from pathlib import Path

from wra.browser.craft_measure import _CTA_HELPERS, _FINISH_SCRIPT, _FOCUS_LOOK_SCRIPT, _SELECTOR_HELPER, CRAFT_VIEWPORT, measure_reduced_motion_hidden
from wra.browser.guard import guard_context
from wra.browser.models import BrowserCraftAudit, DisclosureCheck
from wra.browser.reveal import reveal_animated_content, scroll_through

logger = logging.getLogger(__name__)

AUDIT_BUDGET_SECONDS = 25
MAX_DISCLOSURES = 3
MAX_FEEDBACK_CONTROLS = 3
SETTLE_MS = 500
FEEDBACK_SETTLE_MS = 100
RESPONSIVE_TIMEOUT_MS = 2000
LIST_CAP = 500

_BLOCK_SUBMIT_SCRIPT = """
const wraDialogMethod = (form, submitter) => ((submitter && submitter.getAttribute('formmethod')) || form.getAttribute('method') || '').toLowerCase() === 'dialog';
window.addEventListener('submit', e => { if (wraDialogMethod(e.target, e.submitter)) return; e.preventDefault(); e.stopImmediatePropagation(); }, true);
for (const name of ['submit', 'requestSubmit']) {
  const original = HTMLFormElement.prototype[name];
  HTMLFormElement.prototype[name] = function (...args) { if (wraDialogMethod(this, args[0])) return original.apply(this, args); };
}
if (window.navigation) navigation.addEventListener('navigate', e => { if (!e.destination.sameDocument && e.cancelable) e.preventDefault(); });
"""

_LAYOUT_SHIFT_SCRIPT = """
window.__wraLayoutShift = 0;
try {
  new PerformanceObserver(list => { for (const e of list.getEntries()) if (!e.hadRecentInput) window.__wraLayoutShift += e.value; }).observe({type: 'layout-shift', buffered: true});
} catch (e) {}
"""

_CONTROLS_SCRIPT = """() => Array.from(document.querySelectorAll('a[href], button')).filter(el => {
  const r = el.getBoundingClientRect();
  return r.width >= 4 && r.height >= 4 && r.right > 0 && r.left < window.innerWidth && r.bottom + scrollY > 0 && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
})"""

_FONT_SCRIPT = (
    "async () => {"
    + _SELECTOR_HELPER
    + r"""
  await Promise.race([document.fonts.ready, new Promise(resolve => setTimeout(resolve, 3000))]);
  const clean = name => name.trim().replace(/^["']|["']$/g, '').toLowerCase();
  const generic = new Set(['serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui', 'ui-sans-serif', 'ui-serif', 'ui-monospace', 'ui-rounded']);
  const capable = /gaegu|stylish|s-?core ?dream|cafe24|카페24|에스코어|east sea|dokdo|poor story|gamja|hi melody|kirang|yeon sung|gugi|single day|cute font|orbit|diphylleia|grandiflora|bagel fat|dongle|gasoek|kopub|코펍|godo|^bm ?(jua|dohyeon|hanna)|elice|maplestory|maru ?buri|마루 ?부리|line ?seed|samsung ?one|배달의|noto (sans|serif)( mono)? ?(kr|cjk|jp|sc|tc|hk)|sans kr|serif kr|gothic a1|pretendard|nanum|malgun|맑은 고딕|apple sd|applegothic|spoqa|gowun|wanted sans|^suit|dotum|돋움|gulim|굴림|batang|바탕|source han|yahei|simsun|simhei|meiryo|yu ?gothic|yu ?mincho|hiragino|pingfang|hahmlet|do hyeon|^jua|black han|song myung|sunflower|gmarket|d2coding/;
  const cjk = /[ᄀ-ᇿ぀-ヿ㄰-㆏㐀-鿿가-힯]/;
  const system = /^(-apple-system|blinkmacsystemfont|arial( black| narrow)?|helvetica( neue)?|times( new roman)?|georgia|verdana|tahoma|trebuchet ms|courier( new)?|segoe ui.*|roboto|sf ?(pro|mono).*|menlo|monaco|consolas|cambria|calibri|candara|impact|palatino( linotype)?|book antiqua|garamond|lucida.*|ubuntu|cantarell|oxygen|liberation.*|dejavu.*|apple sd gothic neo|apple color emoji|malgun gothic|맑은 고딕|hiragino.*|pingfang.*|microsoft.*|yu ?gothic.*|meiryo|gulim|굴림|dotum|돋움|batang|바탕|ms p?gothic)$/;
  const coversHangul = range => range.split(',').some(part => {
    const [low, high] = part.trim().slice(2).split('-');
    const start = parseInt(low.replace(/\?/g, '0'), 16);
    const end = parseInt(high || low.replace(/\?/g, 'F'), 16);
    return start <= 0xD7A3 && end >= 0xAC00 && !(start === 0 && end >= 0x10FFFF);
  });
  const faces = new Map();
  const hangul = new Set();
  for (const face of document.fonts) {
    const name = clean(face.family);
    faces.set(name, faces.get(name) || face.status === 'error');
    if (face.status === 'loaded' && coversHangul(face.unicodeRange)) hangul.add(name);
  }
  const undeclared = new Set();
  const used = new Map();
  const missing = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const text = node.textContent.trim();
    const parent = node.parentElement;
    if (!text || !parent || parent.closest('script, style, noscript, template') || !parent.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    const stack = getComputedStyle(parent).fontFamily.split(',').map(clean);
    if (stack[0] && !faces.has(stack[0]) && !generic.has(stack[0]) && !system.test(stack[0])) undeclared.add(stack[0]);
    stack.forEach((name, index) => {
      if (!faces.has(name) || (index > 0 && !faces.get(name))) return;
      if (!used.has(name)) used.set(name, '');
      if (used.get(name).length < 500) used.set(name, used.get(name) + text);
    });
    if (cjk.test(text) && !stack.some(name => generic.has(name) || capable.test(name) || hangul.has(name))) {
      const selector = selectorFor(parent);
      if (missing.length < 5 && !missing.includes(selector)) missing.push(selector);
    }
  }
  const failed = Array.from(used).filter(([name, text]) => !document.fonts.check(`16px "${name}"`, text) && (faces.get(name) || !Array.from(document.fonts).some(face => clean(face.family) === name && face.status === 'loaded'))).map(([name]) => name);
  return { status: document.fonts.status, failed, missing, undeclared: Array.from(undeclared).slice(0, 5) };
}"""
)

_ENLARGE_TEXT_SCRIPT = """() => {
  const elements = [document.documentElement, ...document.querySelectorAll('body, body *')].filter(el => el instanceof HTMLElement);
  const sizes = elements.map(el => { const s = getComputedStyle(el); return [parseFloat(s.fontSize), s.lineHeight]; });
  elements.forEach((el, i) => {
    const [size, lineHeight] = sizes[i];
    el.style.setProperty('transition', 'none', 'important');
    el.style.setProperty('font-size', `${size * 2}px`, 'important');
    if (lineHeight.endsWith('px')) el.style.setProperty('line-height', `${parseFloat(lineHeight) * 2}px`, 'important');
  });
}"""

_TARGET_SCRIPT = (
    "() => {"
    + _SELECTOR_HELPER
    + _CTA_HELPERS
    + r"""
  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1 && r.right > 0 && r.bottom + scrollY > 0 && el.checkVisibility({opacityProperty: true, visibilityProperty: true}); };
  const targets = Array.from(document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button]')).filter(visible);
  const boxes = targets.map(el => el.getBoundingClientRect());
  const small = boxes.map(r => r.width < 24 || r.height < 24);
  const inline = el => {
    if (getComputedStyle(el).display !== 'inline') return false;
    const blockOf = node => { let e = node.parentElement; while (e.parentElement && getComputedStyle(e).display === 'inline') e = e.parentElement; return e; };
    const block = blockOf(el);
    const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (node.textContent.trim().length > 1 && blockOf(node) === block && !targets.some(target => target.contains(node))) return true;
    }
    return false;
  };
  const smallTargets = [];
  targets.forEach((el, i) => {
    if (!small[i] || inline(el) || (el.matches('input[type=checkbox], input[type=radio]') && getComputedStyle(el).appearance === 'auto')) return;
    const x = boxes[i].left + boxes[i].width / 2;
    const y = boxes[i].top + boxes[i].height / 2;
    const crowded = targets.some((other, j) => {
      if (j === i || el.contains(other) || other.contains(el)) return false;
      const r = boxes[j];
      if (Math.hypot(Math.max(r.left - x, 0, x - r.right), Math.max(r.top - y, 0, y - r.bottom)) < 12) return true;
      return small[j] && Math.hypot(r.left + r.width / 2 - x, r.top + r.height / 2 - y) < 24;
    });
    if (crowded && smallTargets.length < 10) smallTargets.push(selectorFor(el));
  });
  const labels = new Map();
  const bare = text => text.toLowerCase().replace(/^(https?:\/\/|mailto:|tel:)/, '').replace(/^www\./, '').replace(/[\s\/-]+/g, '');
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href');
    const label = labelOf(a).toLowerCase();
    if (!label || /^(#|#top|#home|\/|\.\/|(\.\/)?index\.html)$/.test(href) || href.startsWith('javascript:') || !visible(a)) continue;
    if (/logo|brand/i.test(`${a.id} ${a.getAttribute('class') || ''}`)) continue;
    if (bare(label) === bare(href) || (bare(label).includes('.') && bare(href).startsWith(bare(label)))) continue;
    if (!labels.has(a.href)) labels.set(a.href, new Set());
    labels.get(a.href).add(label);
  }
  const distinct = set => Array.from(set).sort((a, b) => a.length - b.length).reduce((kept, label) => kept.some(short => label.includes(short)) ? kept : [...kept, label], []);
  const sameHref = Array.from(labels.values(), distinct).filter(kept => kept.length > 1).slice(0, 5).map(kept => kept.slice(0, 4).join(' | '));
  const ctas = candidates();
  let offset = 0;
  const parents = new Set(ctas.flatMap(el => { const out = []; for (let e = el.parentElement; e && e.parentElement && e !== document.body; e = e.parentElement) out.push(e.parentElement); return out; }));
  for (const parent of parents) {
    const rows = new Map();
    for (const card of parent.children) {
      const own = ctas.filter(el => card !== el && card.contains(el));
      if (!own.length || own.length > 2) continue;
      const r = card.getBoundingClientRect();
      if (r.width < 120) continue;
      const key = `${card.tagName}.${card.classList[0] || ''}`;
      if (!rows.has(key)) rows.set(key, []);
      rows.get(key).push([r.top, own[own.length - 1].getBoundingClientRect().bottom]);
    }
    for (const cards of rows.values()) {
      cards.sort((a, b) => a[0] - b[0]);
      for (let i = 0, j = 0; i < cards.length; i = j) {
        while (j < cards.length && Math.abs(cards[j][0] - cards[i][0]) <= 4) j++;
        const bottoms = cards.slice(i, j).map(card => card[1]);
        offset = Math.max(offset, Math.max(...bottoms) - Math.min(...bottoms));
      }
    }
  }
  const h1 = Array.from(document.querySelectorAll('h1')).find(visible);
  let lines = 0;
  if (h1) {
    const range = document.createRange();
    range.selectNodeContents(h1);
    const rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0).sort((a, b) => a.top - b.top);
    let bottom = -Infinity;
    for (const r of rects) {
      if (r.top + r.height / 2 > bottom) { lines++; bottom = r.bottom; }
    }
  }
  return { smallTargets, sameHref, offset: Math.round(offset), lines };
}"""
)

_SHOWN_HELPER = r"""
  const shown = el => {
    if (!el || !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
    let {left, top, right, bottom} = el.getBoundingClientRect();
    for (let child = el; child.parentElement && child.parentElement !== document.body; child = child.parentElement) {
      if (getComputedStyle(child).position === 'fixed' || child.matches(':modal')) break;
      const s = getComputedStyle(child.parentElement);
      const box = child.parentElement.getBoundingClientRect();
      if (s.overflowX === 'hidden' || s.overflowX === 'clip') { left = Math.max(left, box.left); right = Math.min(right, box.right); }
      if (s.overflowY === 'hidden' || s.overflowY === 'clip') { top = Math.max(top, box.top); bottom = Math.min(bottom, box.bottom); }
    }
    return right - left > 1 && bottom - top > 1;
  };
"""

_DISCLOSURE_HELPERS = (
    _SELECTOR_HELPER
    + _SHOWN_HELPER
    + r"""
  const menuish = /menu|burger|hamburger|nav|drawer|메뉴/i;
  const safe = el => !el.closest('a[href]') && ((!el.form && !el.closest('form') && !el.hasAttribute('form')) || (el.getAttribute('formmethod') || el.form?.getAttribute('method') || '').toLowerCase() === 'dialog');
"""
)

_FIND_DETAILS_SCRIPT = (
    "() => {"
    + _DISCLOSURE_HELPERS
    + """
  return Array.from(document.querySelectorAll('details > summary')).filter(s => shown(s) && !s.closest('form, nav') && !s.querySelector('a, button, input') && !menuish.test(`${s.parentElement.id} ${s.parentElement.getAttribute('class') || ''}`)).slice(0, 3);
}"""
)

_FIND_ACCORDION_SCRIPT = (
    "() => {"
    + _DISCLOSURE_HELPERS
    + """
  return Array.from(document.querySelectorAll('button[aria-expanded][aria-controls]')).filter(b => {
    const target = document.getElementById(b.getAttribute('aria-controls'));
    const hint = `${b.id} ${b.getAttribute('class') || ''} ${b.getAttribute('aria-controls')} ${b.getAttribute('aria-label') || ''}`;
    return shown(b) && safe(b) && b.getAttribute('aria-haspopup') !== 'dialog' && !b.closest('nav, form') && !menuish.test(hint) && !(target && (target.matches('nav, dialog, [role=dialog]') || target.querySelector('nav')));
  }).slice(0, 3);
}"""
)

_FIND_DIALOG_SCRIPT = (
    "() => {"
    + _DISCLOSURE_HELPERS
    + r"""
  const dialogs = Array.from(document.querySelectorAll('dialog, [role=dialog], [role=alertdialog]')).filter(d => !d.parentElement.closest('dialog, [role=dialog], [role=alertdialog]')).slice(0, 3);
  return dialogs.map(dialog => {
    let opener = null;
    if (dialog.id) {
      const id = CSS.escape(dialog.id);
      const query = [`[aria-controls="${id}"]`, `[data-target="#${id}"]`, `[data-bs-target="#${id}"]`, `[data-dialog="${id}"]`, `[data-modal="${id}"]`, `[data-modal-target="${id}"]`, `[popovertarget="${id}"]`, `button[onclick*="${id}"]`].join(',');
      opener = Array.from(document.querySelectorAll(query)).find(el => el.matches('button, [role=button]') && !dialog.contains(el) && shown(el) && safe(el)) || null;
    }
    if (!opener && dialogs.length === 1) opener = Array.from(document.querySelectorAll('button[aria-haspopup=dialog]')).find(el => shown(el) && safe(el)) || null;
    return { dialog, opener, selector: selectorFor(dialog) };
  });
}"""
)

_SHOWN_SCRIPT = "(el) => {" + _SHOWN_HELPER + "  return shown(el);\n}"

_DIALOG_SHOWN_SCRIPT = (
    "(el) => {"
    + _SHOWN_HELPER
    + """
  const r = el.getBoundingClientRect();
  return shown(el) && r.right > 0 && r.bottom > 0 && r.left < window.innerWidth && r.top < window.innerHeight;
}"""
)

_CLOSE_BUTTON_SCRIPT = """(dialog) => Array.from(dialog.querySelectorAll('button, [role=button]')).find(el => !el.closest('a[href]') && ((!el.form && !el.closest('form') && !el.hasAttribute('form')) || (el.getAttribute('formmethod') || el.form?.getAttribute('method') || '').toLowerCase() === 'dialog') && /close|닫기|×|✕/i.test(`${el.getAttribute('aria-label') || ''} ${el.getAttribute('class') || ''} ${el.textContent}`)) || null"""

_TAG_SCRIPT = "() => document.querySelectorAll('body *').forEach((el, i) => el.setAttribute('data-wra-audit', i))"

_VERTICAL_CLIP_SCRIPT = (
    "() => {"
    + _SELECTOR_HELPER
    + """
  return Array.from(document.querySelectorAll('body *')).filter(el => {
    const s = getComputedStyle(el);
    return (s.overflowY === 'hidden' || s.overflowY === 'clip') && el.clientHeight > 0 && el.scrollHeight - el.clientHeight > 4
      && (!s.webkitLineClamp || s.webkitLineClamp === 'none') && (el.innerText || '').trim() && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  }).map(el => ({ audit: el.dataset.wraAudit, label: `${selectorFor(el)}: ${el.innerText.trim().slice(0, 30)} (vertical)` }));
}"""
)


def _remaining_ms(timeout_ms: int, deadline: float) -> float:
    return max(1.0, min(timeout_ms, (deadline - time.monotonic()) * 1000))


def _open_page(browser, target: tuple, init_script: str | None = None, **context_options):
    page_url, allowed_root, timeout_ms, deadline = target
    context = browser.new_context(viewport=CRAFT_VIEWPORT, **context_options)
    try:
        guard_context(context, allowed_root)
        if init_script:
            context.add_init_script(init_script)
        page = context.new_page()
        page.set_default_timeout(timeout_ms)
        page.goto(page_url, wait_until="domcontentloaded", timeout=_remaining_ms(timeout_ms, deadline))
        try:
            page.wait_for_load_state("networkidle", timeout=_remaining_ms(timeout_ms, deadline))
        except Exception:
            logger.debug("Craft audit networkidle timeout")
    except Exception:
        context.close()
        raise
    return page


def _probe_page(browser, target: tuple, **context_options):
    page = _open_page(browser, target, init_script=_BLOCK_SUBMIT_SCRIPT, **context_options)
    try:
        page.route("**/*", lambda route: route.abort("aborted"))
        page.on("dialog", lambda dialog: dialog.dismiss())
        page.context.on("page", lambda popup: popup.close())
    except Exception:
        page.context.close()
        raise
    return page


def _responsive(page) -> None:
    page.wait_for_function("() => true", timeout=RESPONSIVE_TIMEOUT_MS)


def _settle(page, wait_ms: int = SETTLE_MS) -> None:
    page.wait_for_timeout(wait_ms)
    _responsive(page)
    page.evaluate(_FINISH_SCRIPT)


def _act(page, element, action: str, wait_ms: int = SETTLE_MS) -> None:
    element.evaluate(f"(el) => {{ setTimeout(() => {{ {action}; }}, 0); }}")
    _settle(page, wait_ms)


def _feedback(page, deadline: float) -> list[tuple[int, str, bool, bool] | None]:
    controls = list(page.evaluate_handle(_CONTROLS_SCRIPT).get_properties().values())[:MAX_FEEDBACK_CONTROLS]
    found: list[tuple[int, str, bool, bool] | None] = []
    for control in controls:
        if time.monotonic() > deadline:
            found.append(None)
            break
        element = control.as_element()
        look = lambda: (element.evaluate(_FOCUS_LOOK_SCRIPT), element.evaluate("(el) => getComputedStyle(el).color"))
        page.hover("html", position={"x": 1, "y": 1}, force=True)
        element.scroll_into_view_if_needed()
        _settle(page, FEEDBACK_SETTLE_MS)
        rest = look()
        _act(page, element, "el.focus({preventScroll: true, focusVisible: true})", FEEDBACK_SETTLE_MS)
        focused = look()
        _act(page, element, "el.blur()", FEEDBACK_SETTLE_MS)
        try:
            element.hover(force=True)
        except Exception as exc:
            logger.debug("Craft audit hover failed: error=%s", exc)
            found.append(None)
            continue
        _settle(page, FEEDBACK_SETTLE_MS)
        index = element.evaluate("(el) => Array.from(document.querySelectorAll('a[href], button')).indexOf(el)")
        found.append((index, element.evaluate("(el) => {" + _SELECTOR_HELPER + "return selectorFor(el); }"), look() != rest, focused != rest))
    return found


def _reduced_motion(browser, audit: BrowserCraftAudit, deadline: float, target: tuple) -> None:
    page = _probe_page(browser, target, reduced_motion="reduce")
    try:
        scroll_through(page, target[2], deadline)
        page.wait_for_timeout(1000)
        _responsive(page)
        audit.reduced_motion_hidden_chars, audit.reduced_motion_total_chars = measure_reduced_motion_hidden(page)
        reduced = _feedback(page, deadline)
    finally:
        page.context.close()
    if None in reduced:
        audit.incomplete.append("feedback")
    if all(item is None or (item[2] and item[3]) for item in reduced):
        return
    page = _probe_page(browser, target, reduced_motion="no-preference")
    try:
        scroll_through(page, target[2], deadline)
        page.wait_for_timeout(1000)
        _responsive(page)
        normal = _feedback(page, deadline)
    finally:
        page.context.close()
    if None in normal and "feedback" not in audit.incomplete:
        audit.incomplete.append("feedback")
    moving_by_index = {item[0]: item for item in normal if item is not None}
    for calm in reduced:
        moving = None if calm is None else moving_by_index.get(calm[0])
        if moving is None:
            continue
        if moving[2] and not calm[2]:
            audit.reduced_motion_lost_hover.append(calm[1])
        if moving[3] and not calm[3]:
            audit.reduced_motion_lost_focus.append(calm[1])


def _layout(browser, audit: BrowserCraftAudit, deadline: float, target: tuple, scripts: tuple[str, str], target_checks: bool) -> None:
    page = _open_page(browser, target, init_script=_LAYOUT_SHIFT_SCRIPT if target_checks else None)
    try:
        if target_checks:
            audit.layout_shift = round(page.evaluate("() => window.__wraLayoutShift || 0"), 3)
        reveal_animated_content(page, target[2], deadline)
        _responsive(page)
        page.evaluate(_FINISH_SCRIPT)
        fonts = page.evaluate(_FONT_SCRIPT)
        audit.fonts_status, audit.failed_font_families, audit.cjk_without_fallback = fonts["status"], fonts["failed"], fonts["missing"]
        audit.undeclared_font_families = fonts["undeclared"]
        if target_checks:
            found = page.evaluate(_TARGET_SCRIPT)
            audit.small_targets, audit.same_href_labels = found["smallTargets"], found["sameHref"]
            audit.card_cta_offset_px, audit.h1_line_count = found["offset"], found["lines"]
        if time.monotonic() > deadline:
            audit.incomplete.append("enlarged_text")
            return
        clipped_script, occlusion_script = scripts
        page.evaluate(_TAG_SCRIPT)

        def measure() -> tuple[list, list, list]:
            return page.evaluate(clipped_script, LIST_CAP), page.evaluate(_VERTICAL_CLIP_SCRIPT), page.evaluate(occlusion_script, LIST_CAP)

        before = [{item.get("audit") for item in items} for items in measure()]
        page.evaluate(_ENLARGE_TEXT_SCRIPT)
        _settle(page)
        clipped, vertical, occluded = [[item for item in items if item.get("audit") not in seen] for items, seen in zip(measure(), before)]
        audit.enlarged_clipped = ([f"{item['container']}: {item['text'][:30]}" for item in clipped] + [item["label"] for item in vertical])[:10]
        audit.enlarged_occluded = list(dict.fromkeys(f"{item['selector']}: {item['text']} (under {item['occluder']})" for item in occluded))[:10]
    finally:
        page.context.close()


def _toggle_details(page, summary) -> DisclosureCheck:
    details = summary.evaluate_handle("(el) => el.parentElement")
    check = DisclosureCheck(kind="details", selector=summary.evaluate("(el) => {" + _SELECTOR_HELPER + "return selectorFor(el.parentElement); }"))
    initial = details.evaluate("(el) => el.open")
    for expected in (not initial, initial):
        _act(page, summary, "el.click()")
        worked = details.evaluate("(el) => el.open") == expected
        setattr(check, "opened" if expected else "closed", worked)
    return check


def _toggle_accordion(page, button) -> DisclosureCheck:
    check = DisclosureCheck(kind="accordion", selector=button.evaluate("(el) => {" + _SELECTOR_HELPER + "return selectorFor(el); }"))
    controlled = button.evaluate_handle("(el) => document.getElementById(el.getAttribute('aria-controls'))")
    expanded = "(el) => el.getAttribute('aria-expanded') === 'true'"
    initial = button.evaluate(expanded)
    for expected in (not initial, initial):
        _act(page, button, "el.click()")
        if initial and not expected and button.evaluate(expanded) and controlled.evaluate(_SHOWN_SCRIPT):
            check.opened = True
            return check
        worked = button.evaluate(expanded) == expected and controlled.evaluate(_SHOWN_SCRIPT) == expected
        setattr(check, "opened" if expected else "closed", worked)
    return check


def _toggle_dialog(page, item) -> DisclosureCheck:
    dialog = item.get_property("dialog").as_element()
    opener = item.get_property("opener").as_element()
    check = DisclosureCheck(kind="dialog", selector=item.get_property("selector").json_value())
    if opener is None or dialog.evaluate(_DIALOG_SHOWN_SCRIPT):
        return check
    _act(page, opener, "el.focus(); el.click()")
    check.opened = dialog.evaluate(_DIALOG_SHOWN_SCRIPT)
    if not check.opened:
        return check
    page.evaluate_handle("() => document.activeElement || document.body").as_element().press("Escape", timeout=RESPONSIVE_TIMEOUT_MS)
    _settle(page)
    check.escape_closed = not dialog.evaluate(_DIALOG_SHOWN_SCRIPT)
    if not check.escape_closed:
        close = dialog.evaluate_handle(_CLOSE_BUTTON_SCRIPT).as_element()
        if close is None:
            return check
        _act(page, close, "el.click()")
    check.closed = not dialog.evaluate(_DIALOG_SHOWN_SCRIPT)
    if check.closed:
        check.focus_returned = opener.evaluate("(el) => document.activeElement === el")
    return check


def _disclosures(browser, audit: BrowserCraftAudit, deadline: float, target: tuple) -> None:
    page = None
    try:
        for find, probe in ((_FIND_DETAILS_SCRIPT, _toggle_details), (_FIND_ACCORDION_SCRIPT, _toggle_accordion), (_FIND_DIALOG_SCRIPT, _toggle_dialog)):
            for index in range(MAX_DISCLOSURES):
                if time.monotonic() > deadline:
                    logger.warning("Craft audit disclosure checks stopped at the time cap")
                    audit.incomplete.append("disclosures")
                    return
                page = page or _probe_page(browser, target)
                found = page.evaluate_handle(find).get_properties()
                if str(index) not in found:
                    break
                item = found[str(index)]
                try:
                    audit.disclosures.append(probe(page, item if probe is _toggle_dialog else item.as_element()))
                except Exception as exc:
                    audit.incomplete.append(probe.__name__.removeprefix("_toggle_"))
                    logger.warning("Craft audit disclosure check failed: error=%s", exc)
                page.context.close()
                page = None
    finally:
        if page is not None:
            page.context.close()


def audit_issues(audit: BrowserCraftAudit) -> list[str]:
    hits = {
        "reduced_motion_hidden": audit.reduced_motion_hidden_chars,
        "no_reduced_motion_feedback": audit.reduced_motion_lost_hover or audit.reduced_motion_lost_focus,
        "failed_fonts": audit.failed_font_families,
        "undeclared_fonts": audit.undeclared_font_families,
        "cjk_without_fallback": audit.cjk_without_fallback,
        "enlarged_clipped": audit.enlarged_clipped,
        "enlarged_occluded": audit.enlarged_occluded,
        "disclosure_failed": any(False in (check.opened, check.closed, check.escape_closed, check.focus_returned) for check in audit.disclosures),
        "small_targets": audit.small_targets,
        "same_href_labels": audit.same_href_labels,
        "card_cta_offset": (audit.card_cta_offset_px or 0) > 4,
        "layout_shift": (audit.layout_shift or 0) > 0.1,
    }
    return [name for name, hit in hits.items() if hit]


def measure_craft_audit(browser, page_url: str, allowed_root: Path, timeout_ms: int, clipped_script: str, occlusion_script: str, target_checks: bool = False) -> BrowserCraftAudit:
    audit = BrowserCraftAudit()
    deadline = time.monotonic() + AUDIT_BUDGET_SECONDS
    target = (page_url, allowed_root, min(timeout_ms, 5000), deadline)
    for name, probe in (
        ("reduced_motion", lambda: _reduced_motion(browser, audit, deadline, target)),
        ("layout", lambda: _layout(browser, audit, deadline, target, (clipped_script, occlusion_script), target_checks)),
        ("disclosures", lambda: _disclosures(browser, audit, deadline, target)),
    ):
        if time.monotonic() > deadline:
            logger.warning("Craft audit skipped at the time cap: name=%s", name)
            audit.incomplete.append(name)
            continue
        try:
            probe()
        except Exception as exc:
            audit.incomplete.append(name)
            logger.warning("Craft audit failed: name=%s error=%s", name, exc)
    issues = audit_issues(audit)
    logger.log(logging.WARNING if issues or audit.incomplete else logging.INFO, "Browser craft audit: issues=%s %s", ",".join(issues) or "none", audit.model_dump_json(exclude_defaults=True))
    return audit
