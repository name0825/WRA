import logging
import re
import time
from html.parser import HTMLParser
from pathlib import Path

from wra.browser.craft_measure import CRAFT_VIEWPORT
from wra.browser.guard import launch_guarded

from .contrast_repair import _annotate, _offsets, _put_blocks, _take_blocks, _unchanged
from .fixed_trap_repair import _inject_style
from .page_render import new_guarded_page, page_loader

logger = logging.getLogger(__name__)

_LOAD_TIMEOUT_MS = 10000
_TRACKING = "data-wra-tracking"
_TRACKING_ATTR_RE = re.compile(rf'\s{_TRACKING}="\d+"')
_TRACKING_BLOCK = r'<style data-wra-repair="hangul-tracking">\n.*?\n</style>'
_TRACKING_BLOCK_RE = re.compile(_TRACKING_BLOCK, re.DOTALL)
TRACKING_VIEWPORTS = (CRAFT_VIEWPORT, {"width": 390, "height": 844})
_TRACKING_MEDIA = ("min-width:768px", "max-width:767px")
_DEADLINE_SECONDS = 60.0
_NEGATIVE_TRACKING_RE = re.compile(r"letter-spacing\s*:\s*(?:-|var\(|calc\()|letterSpacing|tracking-(?:tight|\[-)|(?<![\w-])-tracking-")
_SMALL_PX = 24
_TEXT_SCRIPT = """() => Array.from(document.querySelectorAll('body, body *'), el => {
  const text = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.data).join('').trim();
  if (!text || el.matches('script, style, noscript, template')) return null;
  const style = getComputedStyle(el);
  return {idx: el.getAttribute('data-wra-i'), tag: el.tagName.toLowerCase(), text,
          size: parseFloat(style.fontSize), spacing: parseFloat(style.letterSpacing) || 0};
}).filter(Boolean)"""

_MARKER ='data-wra-repair="hangul-wrap"'
_HANGUL = re.compile("[가-힣]")
_TARGETS = frozenset("h1 h2 h3 h4 h5 h6 p li dd".split())
_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_CLOSES_P = frozenset("address article aside blockquote dd details div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main menu nav ol p pre section table ul".split())
_CSS = ":where(html){overflow-wrap:break-word}:where(h1,h2,h3,h4,h5,h6){word-break:keep-all}@media (min-width:360px){:where(p,li,dd){word-break:keep-all}}"


class _HangulTextFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.found = False

    def _close_implied(self, names: tuple[str, ...], boundaries: tuple[str, ...]) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index] in boundaries:
                return
            if self.stack[index] in names:
                del self.stack[index:]
                return

    def handle_starttag(self, tag, attrs):
        if tag in _CLOSES_P:
            self._close_implied(("p",), ("button", "table", "td", "th"))
        if tag == "li":
            self._close_implied(("li",), ("ul", "ol", "menu"))
        elif tag in ("dd", "dt"):
            self._close_implied(("dd", "dt"), ("dl",))
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        self._close_implied((tag,), ())

    def handle_data(self, data):
        if not self.found and _HANGUL.search(data) and self.stack and self.stack[-1] not in ("script", "style"):
            self.found = not _TARGETS.isdisjoint(self.stack)


def _has_hangul_text(html: str) -> bool:
    finder = _HangulTextFinder()
    finder.feed(html)
    finder.close()
    return finder.found


def repair_hangul_wrap(html: str) -> tuple[str, list[str]]:
    """Keep Hangul words intact when headings and body text wrap.

    Browsers default to `word-break: normal`, which may break between any two
    Hangul syllables. A zero-specificity `keep-all` rule breaks at spaces only:
    on headings at every width, on paragraphs and list text from 360px up,
    because on narrower screens it can push a page wider than the viewport.
    `overflow-wrap: break-word` still splits a single word that is wider than
    its container; it is set on the root and inherited, so it does not override
    an `overflow-wrap: anywhere` inherited from an ancestor. Author rules that
    set `word-break` explicitly keep winning because `:where()` adds no
    specificity.
    """
    if _MARKER in html or not _has_hangul_text(html):
        return html, []
    return _inject_style(html, _CSS, "hangul-wrap"), ["added word-break: keep-all to Hangul text"]


def _is_small_tracked(row: dict) -> bool:
    return row["size"] < _SMALL_PX and row["spacing"] < 0 and _HANGUL.search(row["text"]) is not None


def _describe(row: dict) -> str:
    return f"<{row['tag']}> '{row['text'][:30]}' {row['size']:g}px {row['spacing']:g}px"


def measure_small_hangul_tracking(page) -> list[str]:
    """Measure the current viewport only; to cover both layouts, set each of `TRACKING_VIEWPORTS`, load the page and call once per width."""
    return [_describe(row) for row in page.evaluate(_TEXT_SCRIPT) if _is_small_tracked(row)]


def _with_tracking(html: str, offsets: list[int], values: list[dict[int, float]], tag_all: bool) -> str:
    pairs = {index: tuple(width.get(index) for width in values) for index in sorted(set().union(*values))}
    numbers = {pair: number for number, pair in enumerate(dict.fromkeys(pairs.values()), 1)}
    markers = {index: numbers[pair] for index, pair in pairs.items()}
    css = []
    for position, media in enumerate(_TRACKING_MEDIA):
        rules = "".join(
            f'[{_TRACKING}="{number}"]{{letter-spacing:{f"{pair[position]:g}px" if pair[position] else 0} !important}}'
            for pair, number in numbers.items() if pair[position] is not None
        )
        if rules:
            css.append(f"@media ({media}){{{rules}}}")
    return _put_blocks(_annotate(html, offsets, markers, tag_all, _TRACKING), ["\n".join(css)] if css else [], "hangul-tracking")


def repair_small_hangul_tracking(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Remove negative letter-spacing from Hangul text smaller than 24px.

    Markers and rules of an earlier repair are dropped and rebuilt from the
    current design. Desktop and mobile widths are measured separately and each
    gets its own media query. Descendants that would inherit the zero, such as
    Latin-only or large text, are pinned back to the spacing they had.
    """
    clean = _TRACKING_ATTR_RE.sub("", _take_blocks(html, _TRACKING_BLOCK_RE))
    bare = _put_blocks(clean, [], "hangul-tracking")
    stale = [] if bare == html else ["removed stale Hangul tracking rules"]
    if not _HANGUL.search(clean) or not _NEGATIVE_TRACKING_RE.search(clean):
        return bare, stale
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is unavailable, skipping Hangul tracking repair")
        return html, []

    deadline = time.monotonic() + _DEADLINE_SECONDS

    def left_ms() -> float:
        left = (deadline - time.monotonic()) * 1000
        if left <= 0:
            raise TimeoutError("Hangul tracking repair ran out of time")
        return left

    try:
        offsets = _offsets(clean)
        with sync_playwright() as playwright, page_loader(asset_root) as load:
            browser = launch_guarded(playwright)
            try:
                page = new_guarded_page(browser, asset_root)

                def read(source: str) -> list[dict[int, dict]]:
                    widths = []
                    for viewport in TRACKING_VIEWPORTS:
                        page.set_viewport_size(viewport)
                        load(page, source, wait_until="load", timeout=min(_LOAD_TIMEOUT_MS, left_ms()))
                        rows = page.wait_for_function(_TEXT_SCRIPT, timeout=left_ms()).json_value()
                        widths.append({int(row["idx"]): row for row in rows if row["idx"] is not None})
                    return widths

                before = read(_annotate(clean, offsets, {}, True))
                targets = [{index: row for index, row in rows.items() if _is_small_tracked(row)} for rows in before]
                if not any(targets):
                    return bare, stale
                values = [dict.fromkeys(found, 0.0) for found in targets]
                after = read(_with_tracking(clean, offsets, values, True))
                for pins, found, old, new in zip(values, targets, before, after):
                    pins.update({index: row["spacing"] for index, row in old.items() if index not in found and index in new and new[index]["spacing"] != row["spacing"]})
                final = read(_with_tracking(clean, offsets, values, True))
            finally:
                browser.close()
    except Exception:
        logger.warning("Playwright launch failed, skipping Hangul tracking repair", exc_info=True)
        return html, []

    remaining = [_describe(row) for rows, found in zip(final, targets) for index, row in rows.items() if index in found and _is_small_tracked(row)]
    if remaining:
        logger.warning("Hangul tracking repair left negative tracking: %s", remaining)
    repaired = _with_tracking(clean, offsets, values, False)
    if _unchanged(html, repaired, _TRACKING, _TRACKING_BLOCK_RE):
        return html, []
    return repaired, [f"{_describe(row)} at {viewport['width']}px" for viewport, found in zip(TRACKING_VIEWPORTS, targets) for row in found.values()]
