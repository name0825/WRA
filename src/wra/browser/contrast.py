"""WCAG text-contrast measurement for rendered pages.

The browser script collects text elements whose background is a plain colour
stack. Anything the ancestor walk cannot see through (background images,
gradients, filters, blend modes, clipping, translucent ancestors, painted pseudo-elements,
or any other painted element overlapping the text) makes the background unknown
and the element is skipped: a missed failure is preferred to a false one. An
overlapping element is ignored only when CSS paint order proves it paints below
the box supplying the opaque background layer (earlier sibling branch, lower
z-index or stacking layer); anything not provable stays unknown.
"""

import re
import time
from typing import NamedTuple

from wra.browser.models import ContrastFailure

NORMAL_TEXT_MIN_RATIO = 4.5
LARGE_TEXT_MIN_RATIO = 3.0
MAX_CONTRAST_FAILURES = 20
_WHITE = (255.0, 255.0, 255.0)
_RGB = re.compile(r"^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)$")

RGB_HELPER_JS = """  const rgbCache = new Map();
  let probe = null;
  const rgb = (value) => {
    if (!value || value.startsWith('rgb')) return value;
    if (rgbCache.has(value)) return rgbCache.get(value);
    let result = value;
    try {
      if (CSS.supports('color', value)) {
        if (!probe) {
          const canvas = document.createElement('canvas');
          canvas.width = canvas.height = 1;
          probe = canvas.getContext('2d', {willReadFrequently: true});
        }
        let kept = 0;
        const over = (base) => {
          probe.fillStyle = base;
          probe.fillRect(0, 0, 1, 1);
          const before = probe.fillStyle;
          probe.fillStyle = value;
          if (probe.fillStyle === before) kept++;
          probe.fillRect(0, 0, 1, 1);
          return probe.getImageData(0, 0, 1, 1).data;
        };
        const white = over('#ffffff'), black = over('#000000');
        const alpha = 1 - (white[0] + white[1] + white[2] - black[0] - black[1] - black[2]) / 765;
        if (kept === 2) result = value;
        else if (alpha < 0.002) result = 'rgba(0, 0, 0, 0)';
        else if (alpha > 0.998) result = `rgb(${black[0]}, ${black[1]}, ${black[2]})`;
        else result = `rgba(${[0, 1, 2].map((i) => Math.min(255, Math.round(black[i] / alpha))).join(', ')}, ${alpha.toFixed(3)})`;
      }
    } catch (e) {}
    rgbCache.set(value, result);
    return result;
  };"""

CONTRAST_CANDIDATES_SCRIPT = """(root) => {
  const TRANSPARENT = /^rgba\\([^)]*,\\s*0\\)$/;
""" + RGB_HELPER_JS + """
  const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'OPTION', 'TITLE']);
  const mediaTags = new Set(['IMG', 'VIDEO', 'CANVAS', 'svg', 'PICTURE', 'IFRAME', 'OBJECT', 'EMBED']);
  const docWidth = Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0);
  const docHeight = Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const all = Array.from(document.querySelectorAll('body *'));
  const painted = [];
  for (const el of all) {
    const style = getComputedStyle(el);
    if (mediaTags.has(el.tagName) || style.backgroundImage !== 'none' || !TRANSPARENT.test(rgb(style.backgroundColor))) {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) painted.push([el, rect]);
    }
  }
  const pseudoCache = new Map();
  const pseudoPainted = (node) => {
    if (!pseudoCache.has(node)) {
      let found = false;
      for (const pseudo of ['::before', '::after']) {
        const s = getComputedStyle(node, pseudo);
        if (s.content !== 'none' && s.content !== 'normal' && (s.backgroundImage !== 'none' || !TRANSPARENT.test(rgb(s.backgroundColor)))) found = true;
      }
      pseudoCache.set(node, found);
    }
    return pseudoCache.get(node);
  };
  const stackCache = new Map();
  const isPositioned = (n) => getComputedStyle(n).position !== 'static';
  const stacks = (n) => {
    if (!stackCache.has(n)) {
      const s = getComputedStyle(n);
      const flexItem = n.parentElement && /flex|grid/.test(getComputedStyle(n.parentElement).display);
      stackCache.set(n, s.position === 'fixed' || s.position === 'sticky' || (s.zIndex !== 'auto' && (s.position !== 'static' || flexItem)) || parseFloat(s.opacity) < 1 ||
        ['transform', 'translate', 'rotate', 'scale', 'filter', 'backdropFilter', 'perspective', 'clipPath', 'maskImage'].some((k) => s[k] && s[k] !== 'none') ||
        s.mixBlendMode !== 'normal' || s.isolation === 'isolate' || /transform|opacity|filter|perspective/.test(s.willChange) || /layout|paint|strict|content/.test(s.contain));
    }
    return stackCache.get(n);
  };
  const paintSlot = (t, ctx) => {
    let sc = null, near = null;
    for (let n = t; n && n !== ctx; n = n.parentElement) {
      if (stacks(n)) sc = n;
      else if (!near && isPositioned(n)) near = n;
    }
    const x = sc || near;
    if (!x) return [null, 1, 0];
    const zIndex = getComputedStyle(x).zIndex;
    const z = zIndex === 'auto' ? 0 : parseInt(zIndex, 10) || 0;
    return [x, z < 0 ? 0 : z > 0 ? 3 : 2, z];
  };
  const paintsBelow = (other, base) => {
    let common = base.parentElement;
    while (common && !common.contains(other)) common = common.parentElement;
    while (common && common !== document.documentElement && !stacks(common)) common = common.parentElement;
    if (!common) return false;
    const [xo, groupO, zO] = paintSlot(other, common), [xb, groupB, zB] = paintSlot(base, common);
    if (xo && xo === xb) return false;
    if (groupO !== groupB) return groupO < groupB;
    if (groupO === 1) return false;
    if (zO !== zB) return zO < zB;
    return !!(xo.compareDocumentPosition(xb) & Node.DOCUMENT_POSITION_FOLLOWING);
  };
  const seen = new Set();
  const out = [];
  let unknownBackgrounds = 0;
  for (const el of root ? all.filter((e) => root.contains(e)) : all) {
    if (out.length >= 1000) break;
    if (skipTags.has(el.tagName) || el.closest('svg')) continue;
    let text = '';
    for (const node of el.childNodes) if (node.nodeType === Node.TEXT_NODE) text += node.textContent;
    text = text.replace(/\\s+/g, ' ').trim();
    if (!text) continue;
    const style = getComputedStyle(el);
    if (style.visibility !== 'visible' || parseFloat(style.opacity) === 0) continue;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) continue;
    const left = rect.left + scrollX, top = rect.top + scrollY;
    if (left + rect.width <= 0 || top + rect.height <= 0 || left >= docWidth || top >= docHeight) continue;
    if (style.textShadow !== 'none' || style.webkitBackgroundClip === 'text' || style.backgroundClip === 'text') continue;
    const layers = [];
    let unknown = false, base = null;
    for (let node = el; node; node = node.parentElement) {
      const s = node === el ? style : getComputedStyle(node);
      if (s.backgroundImage !== 'none' || s.filter !== 'none' || s.backdropFilter !== 'none' || s.mixBlendMode !== 'normal' || parseFloat(s.opacity) < 1 || s.clipPath !== 'none' || s.clip !== 'auto' || pseudoPainted(node)) { unknown = true; break; }
      const background = rgb(s.backgroundColor);
      if (!TRANSPARENT.test(background)) {
        layers.push(background);
        if (background.startsWith('rgb(')) { base = node; break; }
      }
    }
    if (unknown) { unknownBackgrounds++; continue; }
    let baseCovers = null;
    for (const [other, otherRect] of painted) {
      if (other === el || other.contains(el) || el.contains(other)) continue;
      if (otherRect.left < rect.right && otherRect.right > rect.left && otherRect.top < rect.bottom && otherRect.bottom > rect.top) {
        if (base && !base.contains(other)) {
          if (baseCovers === null) {
            const b = base.getBoundingClientRect();
            baseCovers = b.left <= rect.left + 1 && b.right >= rect.right - 1 && b.top <= rect.top + 1 && b.bottom >= rect.bottom - 1;
          }
          if (baseCovers && paintsBelow(other, base)) continue;
        }
        unknown = true;
        break;
      }
    }
    if (unknown) { unknownBackgrounds++; continue; }
    const color =rgb(style.webkitTextFillColor || style.color);
    const snippet = text.slice(0, 60);
    const idx = el.getAttribute('data-wra-i');
    const key = color + '|' + layers.join('|') + '|' + snippet + '|' + (idx || '');
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({text: snippet, color, layers, size: parseFloat(style.fontSize) || 0, weight: parseInt(style.fontWeight, 10) || 400, idx,
      ...(root ? {position: all.indexOf(el), owned: !TRANSPARENT.test(rgb(style.backgroundColor)), repairable: el.closest('a, button, [role="button"], [data-wra-contrast]') !== null} : {})});
  }
  return root ? {candidates: out, unknown: unknownBackgrounds} : out;
}"""

HOVER_TIMEOUT_MS = 500
HOVER_RETRY_TIMEOUT_MS = 200
HOVER_SETTLE_MS = 1000
HOVER_DEADLINE_SECONDS = 20.0

HOVER_CONTRAST_TARGETS_SCRIPT = """(limit) => {
  const interactive = 'a, button, [role="button"]';
  const targets = Array.from(document.querySelectorAll(limit === null ? interactive + ', [data-wra-contrast]' : interactive)).filter((el) => {
    const rect = el.getBoundingClientRect();
    if (!el.textContent.trim() || rect.width < 2 || rect.height < 2 || rect.right + scrollX <= 0 || rect.bottom + scrollY <= 0) return false;
    return el.checkVisibility({opacityProperty: true, visibilityProperty: true}) && getComputedStyle(el).pointerEvents !== 'none';
  });
  return limit === null ? targets : targets.slice(0, limit);
}"""

HOVER_SETTLED_SCRIPT = """(el, cap) => {
  const related = document.getAnimations().filter((animation) => {
    const target = animation.effect && animation.effect.target;
    return target && Number.isFinite(animation.effect.getComputedTiming().endTime) && (target.contains(el) || el.contains(target));
  });
  return Promise.race([Promise.allSettled(related.map((animation) => animation.finished)), new Promise((resolve) => setTimeout(resolve, cap))]).then(() => null);
}"""


HOVER_STATE_SCRIPT = """() => ({
  backgrounds: new Map(Array.from(document.querySelectorAll('body *'), (el) => [el, getComputedStyle(el).backgroundColor])),
  scopes: new Set(),
})"""

HOVER_SCOPES_SCRIPT = """(el, state) => {
  for (let node = el.parentElement; node; node = node.parentElement) {
    if (state.backgrounds.has(node) && !node.matches('a, button, [role="button"]') && getComputedStyle(node).backgroundColor !== state.backgrounds.get(node)) state.scopes.add(node);
  }
}"""

EXPOSED_POINT_SCRIPT = """(el) => {
  el.scrollIntoView({block: 'center', behavior: 'instant'});
  const rect = el.getBoundingClientRect();
  const steps = (size) => [3, size / 4, size / 2, size * 3 / 4, size - 3];
  for (const y of steps(rect.height)) for (const x of steps(rect.width)) {
    if (document.elementFromPoint(rect.left + x, rect.top + y) === el) return {x: x - el.clientLeft, y: y - el.clientTop};
  }
  return null;
}"""


class HoverContrastResult(NamedTuple):
    failures: list[ContrastFailure]
    skipped_unknown_bg: int
    unhoverable: int
    unchecked: int


def _hover_and_measure(page, target, position: dict | None = None) -> dict | None:
    try:
        try:
            target.hover(timeout=HOVER_TIMEOUT_MS, position=position)
        except Exception:
            page.mouse.move(-1, -1)
            target.hover(timeout=HOVER_RETRY_TIMEOUT_MS, position=position)
        target.evaluate(HOVER_SETTLED_SCRIPT, HOVER_SETTLE_MS)
        return target.evaluate(CONTRAST_CANDIDATES_SCRIPT)
    except Exception:
        return None


def hover_contrast_candidates(page, limit: int | None = None) -> tuple[list[dict], int, int, int]:
    """Hover each target for real and collect the text candidates inside it.

    Targets are all links and buttons plus every contrast-repaired element,
    then the ancestors whose background changed while one of them was hovered
    (their candidates carry a `scope`, the ancestor's `data-wra-i`); a `limit`
    measures only the first links and buttons. Also returns how many targets
    hold text over an unknown background, how many could not be hovered and
    how many were left unchecked at the deadline. The pointer and the scroll
    position are restored afterwards.
    """
    candidates: list[dict] = []
    skipped_unknown_bg = unhoverable = unchecked = 0
    deadline = time.monotonic() + HOVER_DEADLINE_SECONDS
    scroll = page.evaluate("() => [scrollX, scrollY]")
    state = page.evaluate_handle(HOVER_STATE_SCRIPT)
    listed = page.evaluate_handle(HOVER_CONTRAST_TARGETS_SCRIPT, limit)
    try:
        for target in [entry.as_element() for entry in listed.get_properties().values()]:
            if time.monotonic() > deadline:
                unchecked += 1
                continue
            measured = _hover_and_measure(page, target)
            if measured is None:
                unhoverable += 1
                continue
            candidates.extend(measured["candidates"])
            skipped_unknown_bg += measured["unknown"] > 0
            if limit is None:
                target.evaluate(HOVER_SCOPES_SCRIPT, state)
        for scope in [entry.as_element() for entry in state.evaluate_handle("(state) => Array.from(state.scopes)").get_properties().values()]:
            if time.monotonic() > deadline:
                unchecked += 1
                continue
            page.mouse.move(-1, -1)
            measured = _hover_and_measure(page, scope, scope.evaluate(EXPOSED_POINT_SCRIPT))
            if measured is None:
                unhoverable += 1
                continue
            index = scope.get_attribute("data-wra-i")
            candidates.extend({**candidate, "scope": index} for candidate in measured["candidates"] if candidate["repairable"])
    finally:
        page.mouse.move(-1, -1)
        page.evaluate("([left, top]) => window.scrollTo({left, top, behavior: 'instant'})", scroll)
    return candidates, skipped_unknown_bg, unhoverable, unchecked


def measure_hover_contrast(page, limit: int | None = None) -> HoverContrastResult:
    """Hover-state failures, worst first, one per text element (not truncated)."""
    candidates, skipped_unknown_bg, unhoverable, unchecked = hover_contrast_candidates(page, limit)
    worst: dict[int, ContrastFailure] = {}
    for candidate in candidates:
        for failure in contrast_failures([candidate]):
            position = candidate["position"]
            if position not in worst or failure.ratio < worst[position].ratio:
                worst[position] = failure
    return HoverContrastResult(sorted(worst.values(), key=lambda failure: failure.ratio), skipped_unknown_bg, unhoverable, unchecked)


def parse_css_color(value: str) -> tuple[float, float, float, float] | None:
    """Parse a computed `rgb()`/`rgba()` colour; any other syntax is unknown (None)."""
    match = _RGB.match(value.strip())
    if match is None:
        return None
    red, green, blue = (float(match.group(index)) for index in (1, 2, 3))
    alpha_text = match.group(4)
    if alpha_text is None:
        alpha = 1.0
    elif alpha_text.endswith("%"):
        alpha = float(alpha_text[:-1]) / 100
    else:
        alpha = float(alpha_text)
    return red, green, blue, min(max(alpha, 0.0), 1.0)


def _composite(color: tuple[float, float, float, float], base: tuple[float, float, float]) -> tuple[float, float, float]:
    alpha = color[3]
    return tuple(top * alpha + bottom * (1 - alpha) for top, bottom in zip(color[:3], base))


def effective_background(layers: list[str]) -> tuple[float, float, float] | None:
    """Composite background layers (innermost first) over the white canvas."""
    parsed = [parse_css_color(layer) for layer in layers]
    if any(color is None for color in parsed):
        return None
    base = _WHITE
    for color in reversed(parsed):
        base = _composite(color, base)
    return base


def _luminance(rgb: tuple[float, float, float]) -> float:
    def channel(value: float) -> float:
        value /= 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(value) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(foreground: tuple[float, float, float], background: tuple[float, float, float]) -> float:
    lighter, darker = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def is_large_text(font_size: float, font_weight: float) -> bool:
    return font_size >= 24 or (font_size >= 18.66 and font_weight >= 700)


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(value):02x}" for value in rgb)


def contrast_failures(candidates: list[dict]) -> list[ContrastFailure]:
    """Texts below the WCAG AA minimum (4.5:1, or 3:1 for large text), worst first."""
    failures: dict[tuple[str, str, str], ContrastFailure] = {}
    for candidate in candidates:
        try:
            text = str(candidate["text"])[:60]
            color = parse_css_color(str(candidate["color"]))
            background = effective_background([str(layer) for layer in candidate["layers"]])
            size = float(candidate.get("size") or 0)
            weight = float(candidate.get("weight") or 400)
        except (KeyError, TypeError, ValueError):
            continue
        if not any(char.isalnum() for char in text) or color is None or background is None:
            continue
        foreground = _composite(color, background)
        ratio = contrast_ratio(foreground, background)
        minimum = LARGE_TEXT_MIN_RATIO if is_large_text(size, weight) else NORMAL_TEXT_MIN_RATIO
        if ratio >= minimum:
            continue
        failure = ContrastFailure(text=text, ratio=round(ratio, 2), foreground=_hex(foreground), background=_hex(background))
        failures.setdefault((failure.foreground, failure.background, failure.text), failure)
    return sorted(failures.values(), key=lambda failure: failure.ratio)[:MAX_CONTRAST_FAILURES]
