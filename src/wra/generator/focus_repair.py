import logging
import re
import time
from pathlib import Path

from wra.browser.craft_measure import CRAFT_VIEWPORT, focus_invisible_elements
from wra.browser.guard import launch_guarded

from .contrast_repair import _annotate, _offsets, _put_blocks, _take_blocks, _unchanged
from .page_render import new_guarded_page, page_loader

logger = logging.getLogger(__name__)

_LOAD_TIMEOUT_MS = 10000
_REPAIR_LIMIT = 100
_REPAIR_SECONDS = 60
_MARKER = "data-wra-focus"
_STALE_MARKER_RE = re.compile(rf'\s{_MARKER}="\d+"')
_STALE_BLOCK_RE = re.compile(r'<style data-wra-repair="focus">\n.*?\n</style>', re.DOTALL)
_RING = "outline:2px auto Highlight"
_BASE_CSS = f':where(a,button,input,select,textarea,[tabindex]:not([tabindex="-1"])):where(:focus-visible){{{_RING};outline-offset:2px}}'
_SCOPED_CSS = f"[{_MARKER}]:focus-visible{{{_RING} !important;outline-offset:2px !important}}"
_DESCRIBE_SCRIPT = "(el) => [el.getAttribute('data-wra-i'), el.outerHTML.slice(0, el.outerHTML.indexOf('>') + 1).replace(/ data-wra-i=\"\\d+\"/, '')]"


def _find_invisible(page, html: str, load, deadline: float) -> list[tuple[int | None, str]]:
    left = (deadline - time.monotonic()) * 1000
    if left <= 0:
        return []
    load(page, html, wait_until="load", timeout=min(_LOAD_TIMEOUT_MS, left))
    found = []
    for element, selector in focus_invisible_elements(page, _REPAIR_LIMIT, deadline):
        index, _ = element.evaluate(_DESCRIBE_SCRIPT)
        found.append((None if index is None else int(index), selector))
    return found


def repair_invisible_focus(html: str, asset_root: str | Path | None = None) -> tuple[str, list[str]]:
    """Give keyboard focus a visible outline where the browser shows none.

    Controls are reached with Tab; only when one looks the same focused and at
    rest does the page get a zero-specificity `:focus-visible` outline, which
    every authored focus style still beats. Controls that stay invisible,
    because an authored rule removes the outline, are marked individually.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is unavailable, skipping focus repair")
        return html, []

    source = _STALE_MARKER_RE.sub("", _take_blocks(html, _STALE_BLOCK_RE))
    deadline = time.monotonic() + _REPAIR_SECONDS
    try:
        with sync_playwright() as playwright, page_loader(asset_root) as load:
            browser = launch_guarded(playwright)
            try:
                page = new_guarded_page(browser, asset_root)
                page.set_viewport_size(CRAFT_VIEWPORT)
                before = _find_invisible(page, _annotate(source, _offsets(source), {}, True), load, deadline)
                blocks = [_BASE_CSS] if before else []
                repaired = _put_blocks(source, blocks, "focus")
                offsets = _offsets(repaired)
                remaining = _find_invisible(page, _annotate(repaired, offsets, {}, True), load, deadline) if before else []
                marked = {index: 1 for index, _ in remaining if index is not None}
                if marked:
                    offsets = _offsets(source)
                    repaired = _put_blocks(_annotate(source, offsets, marked, False, _MARKER), [*blocks, _SCOPED_CSS], "focus")
                    remaining = _find_invisible(page, _annotate(repaired, _offsets(repaired), {}, True), load, deadline)
            finally:
                browser.close()
    except Exception:
        logger.warning("Playwright launch failed, skipping focus repair", exc_info=True)
        return html, []

    if remaining:
        logger.warning("Focus repair left invisible focus: %s", [selector for _, selector in remaining])
    if _unchanged(html, repaired, _MARKER, _STALE_BLOCK_RE):
        return html, []
    return repaired, sorted({selector for _, selector in before}) or ["removed stale focus markers"]
