from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from wra.browser.guard import guard_context
from wra.browser.models import BrowserCraftMeasurements, WrappedTextElement

logger = logging.getLogger(__name__)

CRAFT_VIEWPORT = {"width": 1280, "height": 800}
MAX_SELECTORS = 5
MAX_WRAPPED_LABELS = 8

_SELECTOR_HELPER = r"""
  function selectorFor(el) {
    const tag = el.tagName.toLowerCase();
    if (el.id) return `${tag}#${CSS.escape(el.id)}`;
    if (el.classList.length) return `${tag}.${Array.from(el.classList).slice(0, 2).map(c => CSS.escape(c)).join('.')}`;
    return tag;
  }
"""

_FINISH_ANIMATIONS = "document.getAnimations().forEach(a => { try { a.finish(); } catch (e) {} });"

JS_OFF_SCRIPT = (
    "() => {"
    + _SELECTOR_HELPER
    + "\n  "
    + _FINISH_ANIMATIONS
    + r"""
  const root = document.querySelector('main, [role=main]') || document.body;
  const styles = new Map();
  function styleOf(el) {
    let s = styles.get(el);
    if (!s) { s = getComputedStyle(el); styles.set(el, s); }
    return s;
  }
  function culprit(el) {
    let found = null;
    let fixed = false;
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const s = styleOf(e);
      if (s.display === 'none') return { none: true };
      if (s.position === 'fixed' || (s.pointerEvents === 'none' && s.position === 'absolute')) fixed = true;
      if (!found && (parseFloat(s.opacity) < 0.05 || (e === el && s.visibility === 'hidden'))) found = e;
    }
    return { none: false, found, fixed };
  }
  let total = 0;
  let hidden = 0;
  const selectors = [];
  const culprits = new Set();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const text = node.textContent.replace(/\s+/g, ' ').trim();
    if (!text) continue;
    const parent = node.parentElement;
    if (!parent || parent.closest('script, style, template')) continue;
    const verdict = culprit(parent);
    if (verdict.none) continue;
    total += text.length;
    if (!verdict.found || verdict.fixed) continue;
    const box = verdict.found.getBoundingClientRect();
    if (box.width < 4 || box.height < 4) continue;
    hidden += text.length;
    for (let e = verdict.found; e && e !== document.documentElement; e = e.parentElement) {
      if (e === verdict.found || parseFloat(styleOf(e).opacity) < 0.05 || styleOf(e).visibility === 'hidden') culprits.add(e);
    }
    const selector = selectorFor(verdict.found);
    if (selectors.length < 5 && !selectors.includes(selector)) selectors.push(selector);
  }
  const counts = {};
  const described = Array.from(culprits).map(el => {
    const classes = Array.from(el.classList).map(c => CSS.escape(c));
    for (const c of classes) {
      if (c in counts) continue;
      counts[c] = Array.from(document.querySelectorAll('.' + c)).filter(other => {
        if (culprits.has(other)) return true;
        const verdict = culprit(other);
        if (verdict.none) return false;
        return !(verdict.found && !verdict.fixed && root.contains(other) && styleOf(other).position !== 'absolute');
      }).length;
    }
    return { id: el.id ? CSS.escape(el.id) : '', classes };
  });
  return { total, hidden, selectors, culprits: described, counts };
}"""
)

_CTA_HELPERS = r"""
  function shown(el) {
    const visibility = getComputedStyle(el).visibility;
    if (visibility === 'hidden' || visibility === 'collapse') return false;
    for (let e = el; e; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none' || parseFloat(s.opacity) < 0.05) return false;
    }
    return true;
  }
  function labelOf(el) {
    const raw = el.tagName === 'INPUT' ? (el.value || '') : (el.textContent || '');
    return raw.replace(/\s+/g, ' ').trim();
  }
  function buttonish(el) {
    const tag = el.tagName.toLowerCase();
    if (tag === 'button' || tag === 'input' || el.getAttribute('role') === 'button') return true;
    const s = getComputedStyle(el);
    if (s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent') return true;
    if (s.backgroundImage !== 'none') return true;
    if (parseFloat(s.borderTopWidth) > 0 && s.borderTopStyle !== 'none' && parseFloat(s.borderLeftWidth) > 0 && s.borderLeftStyle !== 'none') return true;
    return /btn|button|cta/i.test(el.getAttribute('class') || '');
  }
  function heroHeading(h1) {
    return !!h1 && h1.getBoundingClientRect().top >= 120;
  }
  function candidates() {
    const out = [];
    for (const el of document.querySelectorAll('a, button, [role=button], input[type=submit]')) {
      if (el.closest('nav, [role=navigation]')) continue;
      const header = el.closest('header');
      if (header && !heroHeading(header.querySelector('h1'))) continue;
      if (labelOf(el).length < 2) continue;
      if (!buttonish(el) || !shown(el)) continue;
      out.push(el);
    }
    return out;
  }
"""

FIRST_SCREEN_HERO_SCRIPT = (
    "() => {"
    + _CTA_HELPERS
    + r"""
  function inFirstScreen(el) {
    const r = el.getBoundingClientRect();
    return r.width >= 4 && r.height >= 4 && r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth;
  }
  const heading = Array.from(document.querySelectorAll('h1')).find(el => shown(el) && inFirstScreen(el));
  let cta = candidates().some(inFirstScreen);
  const zone = heroHeading(heading) ? heading.closest('section, header') : null;
  if (!cta && zone) {
    cta = Array.from(document.querySelectorAll('a[href]')).some(el => !el.closest('nav, [role=navigation], p, li') && el.closest('section, header') === zone && labelOf(el).length >= 2 && shown(el) && inFirstScreen(el));
  }
  return { h1: !!heading, cta };
}"""
)

BUTTON_WRAP_SCRIPT = (
    "() => {"
    + _SELECTOR_HELPER
    + _CTA_HELPERS
    + r"""
  const out = [];
  for (const el of candidates()) {
    if (out.length >= 8) break;
    const label = labelOf(el);
    if (label.length > 40) continue;
    const tops = [];
    const heights = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (!node.textContent.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const rect of range.getClientRects()) {
        if (rect.width > 0 && rect.height > 0) { tops.push(rect.top); heights.push(rect.height); }
      }
    }
    if (!tops.length) continue;
    const lineHeight = Math.min(...heights);
    const sorted = tops.slice().sort((a, b) => a - b);
    let lines = 1;
    let lineTop = sorted[0];
    for (const top of sorted) {
      if (top > lineTop + lineHeight * 0.5) { lines++; lineTop = top; }
    }
    if (lines < 2) continue;
    out.push({ selector: selectorFor(el), text: label, line_count: lines, char_count: label.replace(/\s+/g, '').length });
  }
  return out;
}"""
)


_FINISH_SCRIPT = "() => { " + _FINISH_ANIMATIONS + " }"

_SELECTOR_OF_SCRIPT = "(el) => {" + _SELECTOR_HELPER + "  return selectorFor(el);\n}"

_NEXT_FOCUSED_SCRIPT = """(seen) => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement || seen.has(el)) return null;
  seen.add(el);
  return el;
}"""

_FOCUS_LOOK_SCRIPT = r"""(el) => {
  const clear = color => color === 'transparent' || /^rgba\(.*, 0\)$/.test(color);
  function look(node, pseudo) {
    if (!node) return null;
    const s = getComputedStyle(node, pseudo);
    const outline = s.outlineStyle !== 'none' && (s.outlineStyle === 'auto' || parseFloat(s.outlineWidth) > 0) && !clear(s.outlineColor);
    const borders = ['Top', 'Right', 'Bottom', 'Left'].map(side => {
      const width = parseFloat(s[`border${side}Width`]);
      const style = s[`border${side}Style`];
      return width > 0 && style !== 'none' ? `${width} ${style} ${s[`border${side}Color`]}` : '';
    });
    return [outline ? `${s.outlineWidth} ${s.outlineStyle} ${s.outlineColor} ${s.outlineOffset}` : '', s.boxShadow, borders,
      s.backgroundColor, s.backgroundImage, s.textDecorationLine, s.transform, s.opacity, pseudo ? [s.content, s.width] : null];
  }
  const rect = el.getBoundingClientRect();
  return JSON.stringify([[rect.x, rect.y, rect.width, rect.height].map(Math.round), look(el), look(el, '::before'),
    look(el, '::after'), look(el.parentElement), look(el.nextElementSibling)]);
}"""


def focus_invisible_elements(page, limit: int = 20, deadline: float | None = None) -> list[tuple[Any, str]]:
    """Tab through the page and return the controls that look the same focused as at rest.

    A text colour change alone does not count; a background, underline, size or
    position change does. Focus is dropped and the scroll position restored.
    """
    invisible: list[tuple[Any, str]] = []
    scroll = page.evaluate("() => [scrollX, scrollY]")
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    seen = page.evaluate_handle("() => new WeakSet()")
    instant_scroll = page.add_style_tag(content="*{scroll-behavior:auto!important}")
    try:
        for _ in range(limit):
            if deadline is not None and time.monotonic() > deadline:
                logger.warning("Focus measurement stopped at its deadline")
                break
            page.keyboard.press("Tab")
            element = page.evaluate_handle(_NEXT_FOCUSED_SCRIPT, seen).as_element()
            if element is None:
                break
            page.wait_for_timeout(100)
            looks = []
            for action in ("(el) => el.blur()", "(el) => el.focus({preventScroll: true})"):
                element.evaluate(action)
                page.evaluate(_FINISH_SCRIPT)
                looks.append(element.evaluate(_FOCUS_LOOK_SCRIPT))
            element.evaluate("(el) => el.blur()")
            if looks[0] == looks[1] and element.evaluate("(el) => el.tagName !== 'IFRAME'"):
                invisible.append((element, element.evaluate(_SELECTOR_OF_SCRIPT)))
    finally:
        page.evaluate("([left, top]) => window.scrollTo({left, top, behavior: 'instant'})", scroll)
        instant_scroll.evaluate("(el) => el.remove()")
    return invisible


def measure_focus_invisible(page, limit: int = 20) -> list[str]:
    return list(dict.fromkeys(selector for _, selector in focus_invisible_elements(page, limit)))


def measure_reduced_motion_hidden(page) -> tuple[int, int]:
    """Return (hidden, total) body text characters while reduced motion is emulated."""
    reduced = page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    page.emulate_media(reduced_motion="reduce")
    try:
        page.wait_for_timeout(300)
        text = page.evaluate(JS_OFF_SCRIPT.replace(_FINISH_ANIMATIONS, ""))
    finally:
        page.emulate_media(reduced_motion="reduce" if reduced else "no-preference")
    return text["hidden"], text["total"]


def _run_scripts(browser, page_url: str, allowed_root: Path, timeout_ms: int, java_script_enabled: bool, scripts: dict[str, str], wait_idle: bool) -> dict[str, Any]:
    results: dict[str, Any] = {}
    context = None
    try:
        context = browser.new_context(viewport=CRAFT_VIEWPORT, java_script_enabled=java_script_enabled)
        guard_context(context, allowed_root)
        page = context.new_page()
        page.goto(page_url, wait_until="domcontentloaded" if java_script_enabled else "load", timeout=timeout_ms)
        if wait_idle:
            try:
                page.wait_for_load_state("networkidle", timeout=timeout_ms)
            except Exception:
                logger.debug("Craft measurement networkidle timeout")
        for name, script in scripts.items():
            try:
                results[name] = script(page) if callable(script) else page.evaluate(script)
            except Exception as exc:
                logger.warning("Craft measurement failed: name=%s error=%s", name, exc)
    except Exception as exc:
        logger.warning("Craft measurement context failed: js=%s error=%s", java_script_enabled, exc)
    finally:
        if context is not None:
            context.close()
    return results


TOKEN_ADHERENCE_SCRIPT = (
    "() => {\n  "
    + _FINISH_ANIMATIONS
    + r"""
  const clear = c => !c || c === 'transparent' || /^rgba\(.*,\s*0\)$/.test(c);
  const shown = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden'; };
  const status = el => el.closest('[class*=success], [class*=warning], [class*=error], [class*=danger], [class*=alert], [class*=info], [role=alert], [role=status]');
  const onPage = el => {
    for (let e = el.parentElement; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (!clear(s.backgroundColor) || s.backgroundImage !== 'none') return false;
    }
    return true;
  };
  const body = getComputedStyle(document.body);
  const html = getComputedStyle(document.documentElement);
  const plainPage = body.backgroundImage === 'none' && html.backgroundImage === 'none';
  const links = Array.from(document.querySelectorAll('a[href]')).filter(a =>
    shown(a) && a.textContent.trim() && !a.closest('nav, header, footer') && !status(a) && onPage(a)
    && clear(getComputedStyle(a).backgroundColor) && getComputedStyle(a).backgroundImage === 'none'
    && parseFloat(getComputedStyle(a).borderTopWidth) === 0);
  const buttons = Array.from(document.querySelectorAll('[class*=primary], [class*=cta]')).filter(b =>
    b.matches('a, button, input, [role=button]') && shown(b) && !status(b) && getComputedStyle(b).backgroundImage === 'none' && !clear(getComputedStyle(b).backgroundColor));
  return {
    bodyBackground: plainPage ? (clear(body.backgroundColor) ? html.backgroundColor : body.backgroundColor) : null,
    bodyColor: body.color,
    bodyFont: body.fontFamily,
    headingFonts: Array.from(document.querySelectorAll('h1, h2, h3')).filter(shown).slice(0, 12).map(h => getComputedStyle(h).fontFamily),
    linkColors: links.slice(0, 12).map(a => getComputedStyle(a).color),
    buttonColors: buttons.slice(0, 6).map(b => getComputedStyle(b).backgroundColor),
  };
}"""
)


def measure_craft(browser, page_url: str, allowed_root: Path, timeout_ms: int) -> BrowserCraftMeasurements | None:
    js_off = _run_scripts(browser, page_url, allowed_root, timeout_ms, False, {"text": JS_OFF_SCRIPT}, False).get("text")
    live = _run_scripts(browser, page_url, allowed_root, timeout_ms, True, {"hero": FIRST_SCREEN_HERO_SCRIPT, "wrap": BUTTON_WRAP_SCRIPT, "roles": TOKEN_ADHERENCE_SCRIPT, "focus": measure_focus_invisible}, True)
    hero = live.get("hero")
    if js_off is None and hero is None:
        return None
    return BrowserCraftMeasurements(
        js_off_text_chars=js_off["total"] if js_off else 0,
        js_off_hidden_chars=js_off["hidden"] if js_off else 0,
        js_off_hidden_selectors=js_off["selectors"][:MAX_SELECTORS] if js_off else [],
        first_screen_h1=bool(hero and hero["h1"]),
        first_screen_cta=bool(hero and hero["cta"]),
        wrapped_button_labels=[WrappedTextElement(**item) for item in (live.get("wrap") or [])[:MAX_WRAPPED_LABELS]],
        focus_invisible_selectors=(live.get("focus") or [])[:MAX_SELECTORS],
        token_roles=live.get("roles") or {},
    )
