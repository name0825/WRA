import colorsys
import logging
import re
import time
from html.parser import HTMLParser
from pathlib import Path

from wra.browser.contrast import (
    CONTRAST_CANDIDATES_SCRIPT,
    LARGE_TEXT_MIN_RATIO,
    NORMAL_TEXT_MIN_RATIO,
    RGB_HELPER_JS,
    contrast_failures,
    contrast_ratio,
    hover_contrast_candidates,
    is_large_text,
    parse_css_color,
)
from wra.browser.reveal import reveal_animated_content

from wra.browser.guard import launch_guarded
from .fixed_trap_repair import _inject_style
from .page_render import new_guarded_page, page_loader

logger = logging.getLogger(__name__)

_WIDTHS = (1280, 390)
_REVEAL_TIMEOUT_MS = 10000
_LOAD_TIMEOUT_MS = 10000
_MARGIN = 0.1
_STEP = 0.01
_SKIP_TAGS = {"html", "head", "meta", "link", "title", "style", "script", "base"}
_BLOCK_RE = re.compile(r'(<style data-wra-repair="contrast">\n)(.*?)(\n</style>)', re.DOTALL)
_EMPTY_BLOCK_RE = re.compile(r'<style data-wra-repair="contrast">\n\n</style>\n?')
_MARKER_RE = re.compile(r'data-wra-contrast="(\d+)"')
_REST = "data-wra-contrast"
_HOVER = "data-wra-contrast-hover"
_SCOPE = "data-wra-contrast-scope"
_HOVER_STAGE_SECONDS = 60.0
_RELEASE_STAGE_SECONDS = 60.0
_ATTRIBUTE_RE = re.compile(r"""\s*([^\s"'<>/=]+)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?""")
_HOVER_MARKER_RE = re.compile(rf'\s(?:{_HOVER}|{_SCOPE})="\d+"')
_HOVER_RULE_RE = re.compile(rf"[^{{}}]*\[{_HOVER}[^{{}}]*\{{[^{{}}]*\}}")
_INTERACTIVE = ':where(a,button,[role="button"])'
_OLD_RELEASE = f"[{_REST}]:not(:hover){{"
_RELEASE = f"[{_REST}]:not({_INTERACTIVE}:hover){{"

_CONTAINING_SCRIPT = """([newly, candidates]) => {
  const find = (i) => document.querySelector(`[data-wra-i="${i}"]`);
  const failing = newly.map(find).filter(Boolean);
  return candidates.filter(i => {
    const el = find(i);
    return el && failing.some(other => el.contains(other));
  });
}"""

_BLAME_SCRIPT = """([worse, released]) => {
  const find = (i) => document.querySelector(`[data-wra-i="${i}"]`);
  const freed = new Set(released);
  return worse.flatMap(i => {
    const target = find(i);
    if (!target) return [];
    for (let el = target; el; el = el.parentElement) {
      const index = Number(el.dataset.wraI);
      if (freed.has(index)) return [index];
    }
    const rects = [...target.getClientRects()];
    const overlaps = (node) => [...node.getClientRects()].some(a => rects.some(b => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom));
    return released.filter(index => {
      const el = find(index);
      return el && [el, ...el.querySelectorAll('*')].some(overlaps);
    });
  });
}"""

_OWN_STYLE_SCRIPT = """(indexes) => {
""" + RGB_HELPER_JS + """
  return indexes.map(i => {
    const el = document.querySelector(`[data-wra-i="${i}"]`);
    if (!el) return null;
    const inline = el.getAttribute('style') || '';
    return [rgb(getComputedStyle(el).backgroundColor), /(^|;)\\s*color\\s*:/i.test(inline), /(^|;)\\s*background(-color)?\\s*:/i.test(inline)];
  });
}"""


class _StartTagOffsets(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=False)
        self._line_starts = [0] + [match.end() for match in re.finditer("\n", html)]
        self.offsets: list[int] = []
        self.ends: list[int] = []

    def _record(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            return
        line, column = self.getpos()
        self.offsets.append(self._line_starts[line - 1] + column + 1 + len(tag))
        self.ends.append(self._line_starts[line - 1] + column + len(self.get_starttag_text()))

    def handle_starttag(self, tag, attrs):
        self._record(tag)

    def handle_startendtag(self, tag, attrs):
        self._record(tag)


def _start_tags(html: str) -> _StartTagOffsets:
    parser = _StartTagOffsets(html)
    parser.feed(html)
    parser.close()
    return parser


def _offsets(html: str) -> list[int]:
    return _start_tags(html).offsets


_SLOT = "<!--wra-slot-->"


class _MarkerValues(HTMLParser):
    def __init__(self, marker: str) -> None:
        super().__init__()
        self.marker, self.index, self.values = marker, 0, {}

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            return
        values = dict(attrs)
        if self.marker in values:
            self.values[self.index] = values[self.marker]
        self.index += 1


def _markers(html: str, marker: str) -> dict[int, str]:
    parser = _MarkerValues(marker)
    parser.feed(html)
    parser.close()
    return parser.values


def _take_blocks(html: str, block_re: re.Pattern) -> str:
    match = block_re.search(html)
    if match is None:
        return html
    rest = re.sub(rf"(?:{block_re.pattern})\n?", "", html[match.end():], flags=block_re.flags)
    return f"{html[:match.start()]}{_SLOT}{rest}"


def _put_blocks(html: str, contents: list[str], repair: str) -> str:
    if _SLOT not in html:
        for content in contents:
            html = _inject_style(html, content, repair)
        return html
    if not contents:
        return html.replace(f"{_SLOT}\n", "").replace(_SLOT, "")
    return html.replace(_SLOT, "\n".join(f'<style data-wra-repair="{repair}">\n{content}\n</style>' for content in contents))


def _unchanged(html: str, rebuilt: str, marker: str, block_re: re.Pattern) -> bool:
    return block_re.findall(html) == block_re.findall(rebuilt) and _markers(html, marker) == _markers(rebuilt, marker)


def _annotate(html: str, offsets: list[int], markers: dict[int, int], tag_all: bool, marker: str = _REST, scopes: set[int] = frozenset()) -> str:
    for index in range(len(offsets) - 1, -1, -1):
        attrs = f' data-wra-i="{index}"' if tag_all else ""
        if index in scopes:
            attrs += f' {_SCOPE}="1"'
        if index in markers:
            attrs += f' {marker}="{markers[index]}"'
        if attrs:
            html = html[: offsets[index]] + attrs + html[offsets[index]:]
    return html


def _refresh_rules(html: str) -> str:
    html = _HOVER_MARKER_RE.sub("", html)
    return _BLOCK_RE.sub(lambda match: match[1] + _HOVER_RULE_RE.sub("", match[2]).replace(_OLD_RELEASE, _RELEASE) + match[3], html)


def _release(html: str, indexes: set[int]) -> str:
    tags = _start_tags(html)
    for index in sorted(indexes, reverse=True):
        at, end = tags.offsets[index], tags.ends[index]
        attributes = _ATTRIBUTE_RE.sub(lambda match: "" if match[1].lower() == _REST else match[0], html[at:end])
        html = html[:at] + attributes + html[end:]
    return html


def _inject_rules(html: str, rules: list[str]) -> str:
    content = "\n".join(rules)
    match = _BLOCK_RE.search(html)
    if match:
        separator = "\n" if match[2] else ""
        return f"{html[:match.end(2)]}{separator}{content}{html[match.end(2):]}"
    block = f'<style data-wra-repair="contrast">\n{content}\n</style>'
    closing = list(re.finditer(r"</body>", html, flags=re.IGNORECASE))
    if closing:
        at = closing[-1].start()
        return f"{html[:at]}{block}\n{html[at:]}"
    return f"{html}\n{block}"


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(value):02x}" for value in rgb)


def _rgb(hex_color: str) -> tuple[float, float, float]:
    return tuple(float(int(hex_color[index:index + 2], 16)) for index in (1, 3, 5))


def _luminance(rgb: tuple[float, float, float]) -> float:
    return contrast_ratio(rgb, (0.0, 0.0, 0.0)) * 0.05 - 0.05


def _lighten_away(foreground: tuple[float, float, float], background: tuple[float, float, float]) -> bool:
    fg, bg = _luminance(foreground), _luminance(background)
    if abs(fg - bg) < 1e-6:
        return bg <= 0.179
    return fg > bg


def _move(color: tuple[float, float, float], other: tuple[float, float, float], lighten: bool, target: float):
    hue, light, saturation = colorsys.rgb_to_hls(*(value / 255 for value in color))
    step = _STEP if lighten else -_STEP
    while True:
        light = min(max(light + step, 0.0), 1.0)
        moved = tuple(round(value * 255) for value in colorsys.hls_to_rgb(hue, light, saturation))
        if contrast_ratio(moved, other) >= target:
            return moved
        if light in (0.0, 1.0):
            return None


def _failing(candidate: dict) -> dict | None:
    failures = contrast_failures([candidate])
    if not failures or candidate.get("idx") is None:
        return None
    failure = failures[0]
    large = is_large_text(float(candidate.get("size") or 0), float(candidate.get("weight") or 400))
    return {
        "text": failure.text,
        "ratio": failure.ratio,
        "fg": _rgb(failure.foreground),
        "bg": _rgb(failure.background),
        "minimum": LARGE_TEXT_MIN_RATIO if large else NORMAL_TEXT_MIN_RATIO,
        "top_layer": str(candidate["layers"][0]) if candidate["layers"] else None,
    }


def _find_failures(page, html: str, load) -> dict[int, dict]:
    found: dict[int, dict] = {}
    ratios: dict[int, dict[int, float]] = {}
    page.set_viewport_size({"width": _WIDTHS[0], "height": 800})
    load(page, html, wait_until="domcontentloaded", timeout=_LOAD_TIMEOUT_MS)
    reveal_animated_content(page, _REVEAL_TIMEOUT_MS)
    for width in _WIDTHS:
        page.set_viewport_size({"width": width, "height": 800})
        current = {}
        for candidate in page.evaluate(CONTRAST_CANDIDATES_SCRIPT):
            failure = _failing(candidate)
            if failure is not None:
                current.setdefault(int(candidate["idx"]), failure)
        if not current:
            continue
        indexes = list(current)
        for index, own in zip(indexes, page.evaluate(_OWN_STYLE_SCRIPT, indexes)):
            background, inline_color, inline_background = own or ("", False, False)
            parsed = parse_css_color(background) if background else None
            current[index]["owned"] = background == current[index]["top_layer"] and parsed is not None and parsed[3] == 1.0
            current[index]["inline_color"], current[index]["inline_background"] = inline_color, inline_background
        for index, failure in current.items():
            ratios.setdefault(index, {})[width] = failure["ratio"]
            if index not in found or failure["minimum"] > found[index]["minimum"]:
                found[index] = failure
    return {index: {**failure, "ratios": ratios[index]} for index, failure in found.items()}


def _worse(before: dict[int, dict], after: dict[int, dict]) -> dict[int, set[int]]:
    worse: dict[int, set[int]] = {}
    for index, failure in after.items():
        for width, ratio in failure["ratios"].items():
            if ratio < before.get(index, {}).get("ratios", {}).get(width, float("inf")):
                worse.setdefault(index, set()).add(width)
    return worse


def _blame(page, worse: dict[int, set[int]], released: set[int]) -> set[int]:
    blamed: set[int] = set()
    for width in _WIDTHS:
        indexes = sorted(index for index, widths in worse.items() if width in widths)
        if indexes:
            page.set_viewport_size({"width": width, "height": 800})
            blamed.update(page.evaluate(_BLAME_SCRIPT, [indexes, sorted(released)]))
    return blamed


def _rest_stage(page, html: str, rest: dict[int, dict], first_number: int, load) -> tuple[list[dict], dict[int, dict]]:
    offsets = _offsets(html)
    groups = _plan_groups(rest, first_number)
    trialled = bool(groups)
    while groups:
        after = _find_failures(page, _build(html, offsets, groups, True), load)
        dropped = _unverified(page, groups, set(after), set(_worse(rest, after)))
        if not dropped:
            return groups, after
        remaining = [{**group, "indexes": [index for index in group["indexes"] if index not in dropped]} for group in groups]
        groups = [{**group, "text": rest[group["indexes"][0]]["text"]} for group in remaining if group["indexes"]]
    return groups, _find_failures(page, _annotate(html, offsets, {}, True), load) if trialled else rest


def _find_hover_failures(page) -> tuple[dict[tuple[int, bool], dict], set[tuple[int, bool]]]:
    page.set_viewport_size({"width": _WIDTHS[0], "height": 800})
    candidates, skipped_unknown_bg, unhoverable, unchecked = hover_contrast_candidates(page)
    logger.info("Contrast repair hover check: skipped_unknown_bg=%d unhoverable=%d unchecked=%d", skipped_unknown_bg, unhoverable, unchecked)
    found: dict[tuple[int, bool], dict] = {}
    measured: set[tuple[int, bool]] = set()
    for candidate in candidates:
        scoped = "scope" in candidate
        if candidate.get("idx") is None or (scoped and candidate["scope"] is None):
            continue
        state = (int(candidate["idx"]), scoped)
        measured.add(state)
        failure = _failing(candidate)
        if failure is None:
            continue
        scopes = found[state]["scopes"] if state in found else set()
        if scoped:
            scopes.add(int(candidate["scope"]))
        if state not in found or failure["ratio"] < found[state]["ratio"]:
            parsed = parse_css_color(failure["top_layer"] or "")
            found[state] = {**failure, "owned": candidate["owned"] and parsed is not None and parsed[3] == 1.0, "inline_color": False, "inline_background": False, "scopes": scopes}
    return found, measured


def _unverified(page, groups: list[dict], failing: set[int], newly_failing: set[int]) -> set[int]:
    every_index = [index for group in groups for index in group["indexes"]]
    containing = set(page.evaluate(_CONTAINING_SCRIPT, [sorted(newly_failing), every_index])) if newly_failing else set()
    for group in groups:
        if failing.intersection(group["indexes"]):
            logger.warning("Contrast repair did not verify for '%s', dropping it", group["text"])
        elif containing.intersection(group["indexes"]):
            logger.warning("Contrast repair for '%s' broke other text, dropping it", group["text"])
    return (failing | containing).intersection(every_index)


def _plan_hover_groups(page, html: str, offsets: list[int], rest: dict[int, dict], load) -> list[dict]:
    deadline = time.monotonic() + _HOVER_STAGE_SECONDS
    before, _ = _find_hover_failures(page)
    chosen = {index: failure for (index, scoped), failure in before.items() if not scoped}
    for (index, scoped), failure in before.items():
        if scoped and (index not in chosen or chosen[index]["bg"] == failure["bg"]):
            chosen[index] = failure
    groups = _plan_groups(chosen, 1)
    while groups:
        if time.monotonic() > deadline:
            raise TimeoutError("hover contrast repair ran out of time before it was verified")
        for group in groups:
            group["scopes"] = set().union(*(chosen[index]["scopes"] for index in group["indexes"]))
        rest_after = _find_failures(page, _build(html, offsets, groups, True, _HOVER), load)
        after, measured = _find_hover_failures(page)
        failing = {
            index for group in groups for index in group["indexes"]
            for state in ([(index, False), (index, True)] if group["scopes"] else [(index, False)])
            if state in after or state not in measured
        }
        newly_failing = (set(rest_after) - set(rest)) | {index for index, _ in set(after) - set(before)}
        dropped = _unverified(page, groups, failing, newly_failing)
        if not dropped:
            break
        remaining = [{**group, "indexes": [index for index in group["indexes"] if index not in dropped]} for group in groups]
        groups = [{**group, "text": chosen[group["indexes"][0]]["text"]} for group in remaining if group["indexes"]]
    return groups


def _plan_groups(failures: dict[int, dict], first_number: int) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for index, failure in failures.items():
        key = (failure["fg"], failure["bg"], failure["minimum"], failure["owned"], failure["inline_color"], failure["inline_background"], bool(failure.get("scopes")))
        group = groups.setdefault(key, {**failure, "indexes": []})
        group["indexes"].append(index)
    planned = []
    for group in groups.values():
        fg, bg, target = group["fg"], group["bg"], group["minimum"] + _MARGIN
        lighten = _lighten_away(fg, bg)
        new_fg = _move(fg, bg, lighten, target)
        if new_fg is None and not lighten:
            new_fg = _move(fg, bg, True, target)
        new_bg = None if new_fg else (_move(bg, fg, not lighten, target) if group["owned"] else None)
        if new_fg is None and new_bg is None:
            logger.warning("Contrast repair skipped '%s' %s/%s %.2f: no verifiable colour change", group["text"], _hex(fg), _hex(bg), group["ratio"])
            continue
        group["new_fg"], group["new_bg"] = new_fg, new_bg
        group["number"] = first_number + len(planned)
        planned.append(group)
    return planned


def _rule(group: dict, marker: str) -> str:
    if group["new_fg"]:
        declaration = f"color:{_hex(group['new_fg'])} !important"
    else:
        declaration = f"background-color:{_hex(group['new_bg'])} !important"
    selector = f'[{marker}="{group["number"]}"]'
    if marker == _HOVER:
        selector += f"[{_HOVER}]"
        scope = f",[{_SCOPE}]:hover {selector}" if group["scopes"] else ""
        return f"{selector}:hover,{_INTERACTIVE}:hover {selector}{scope}{{{declaration}}}"
    return f"{selector}{_RELEASE}{declaration}}}"


def _entry(group: dict) -> str:
    fg, bg = group["fg"], group["bg"]
    if group["new_fg"]:
        after, change = contrast_ratio(group["new_fg"], bg), f"fg {_hex(group['new_fg'])}"
    else:
        after, change = contrast_ratio(fg, group["new_bg"]), f"bg {_hex(group['new_bg'])}"
    count = f" x{len(group['indexes'])}" if len(group["indexes"]) > 1 else ""
    return f"'{group['text']}' {_hex(fg)}/{_hex(bg)} {group['ratio']:.2f}->{after:.2f} ({change}){count}"


def _build(html: str, offsets: list[int], groups: list[dict], tag_all: bool, marker: str = _REST) -> str:
    markers = {index: group["number"] for group in groups for index in group["indexes"]}
    if marker == _REST:
        html = _release(html, set(markers))
        offsets = _offsets(html)
    scopes = set().union(*(group.get("scopes", ()) for group in groups))
    annotated = _annotate(html, offsets, markers, tag_all, marker, scopes)
    return _inject_rules(annotated, [_rule(group, marker) for group in groups]) if groups else annotated


def repair_low_contrast(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Recolour text that fails WCAG AA contrast, keeping the hue.

    Source start tags are tagged with a temporary index so the failing text
    elements found by the browser contrast detector (desktop and mobile
    widths) map back to exact source elements. Each distinct failing
    foreground/background pair gets one new colour: the foreground moves away
    from the background in small HSL-lightness steps until the required ratio
    plus a margin is met, or, when the foreground runs out of range, the
    element's own opaque background moves instead. Elements are marked in the
    original source and one `<style data-wra-repair="contrast">` block at the
    end of the body carries the rules (skipped on hovered links and buttons, so
    their hover styles still apply). Elements that fail although an earlier
    repair pinned their colour are released from that pin first. Re-renders
    verify the result until it is stable; elements that still fail lose their
    new rule, and so does any element that is, or contains, one that started
    failing or got worse (colour inherits into descendants). If an element ends
    up worse than in the input, the released element containing it, or else any
    released element overlapping it, keeps its earlier pin and the rest is
    planned again; if releasing runs out of time, every released element does.
    Then every
    link, button and repaired element is hovered at the desktop width, and text
    that fails in that state gets a separate `:hover` rule (also while an
    ancestor whose background changes is hovered), verified in both states;
    elements that fail or go unchecked lose the rule. Hover rules of an earlier
    repair are rebuilt from scratch. If the hover stage fails or runs out of
    time, only the rest repairs are applied. Elements that exist only after scripts run
    cannot be mapped and are left alone. Skips gracefully (returns the input
    unchanged) if Playwright is unavailable or fails to launch.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is unavailable, skipping contrast repair")
        return html, []

    try:
        refreshed = _refresh_rules(html)
        offsets = _offsets(refreshed)
        if not offsets:
            return html, []
        with sync_playwright() as playwright, page_loader(asset_root) as load:
            browser = launch_guarded(playwright)
            try:
                page = new_guarded_page(browser, asset_root)
                initial = _find_failures(page, _annotate(refreshed, offsets, {}, True), load)
                first_number = max((int(number) for number in _MARKER_RE.findall(html)), default=0) + 1
                keep: set[int] = set()
                deadline = time.monotonic() + _RELEASE_STAGE_SECONDS
                while True:
                    released, candidate, rest, freed = html, refreshed, initial, set()
                    while time.monotonic() <= deadline and (stale := set(rest) & set(_markers(candidate, _REST)) - keep):
                        released, candidate = _release(released, stale), _release(candidate, stale)
                        rest = _find_failures(page, _annotate(candidate, _offsets(candidate), {}, True), load)
                        freed |= stale
                    kept, rest = _rest_stage(page, candidate, rest, first_number, load)
                    if not freed:
                        break
                    blamed = freed if time.monotonic() > deadline else _blame(page, _worse(initial, rest), freed)
                    if not blamed:
                        break
                    keep |= blamed
                    _find_failures(page, _annotate(refreshed, offsets, {}, True), load)
                refreshed, offsets = candidate, _offsets(candidate)
                repaired = _build(refreshed, offsets, kept, False)
                offsets = _offsets(repaired)
                try:
                    hover_groups = _plan_hover_groups(page, repaired, offsets, rest, load)
                except Exception:
                    logger.warning("Contrast hover repair failed, keeping the rest repairs only", exc_info=True)
                    if not kept and released == html:
                        return html, []
                    return _build(released, _offsets(released), kept, False), [_entry(group) for group in kept]
            finally:
                browser.close()
    except Exception:
        logger.warning("Playwright launch failed, skipping contrast repair", exc_info=True)
        return html, []

    repaired = _EMPTY_BLOCK_RE.sub("", _build(repaired, offsets, hover_groups, False, _HOVER))
    if all(_unchanged(html, repaired, marker, _BLOCK_RE) for marker in (_REST, _HOVER, _SCOPE)):
        return html, []
    return repaired, [_entry(group) for group in kept] + [f"hover {_entry(group)}" for group in hover_groups] or ["refreshed earlier hover rules"]
