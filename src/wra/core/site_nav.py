import re
from html import escape, unescape
from typing import Sequence
from urllib.parse import unquote

from wra.generator.logo_insert import _mask

_HREF_RE = re.compile(r"""<a\b[^>]*?\shref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE | re.DOTALL)
_NAV_RE = re.compile(r"<nav(?=[\s>/])[^>]*>(.*?)</nav\s*>", re.IGNORECASE | re.DOTALL)
_ANCHOR_RE = re.compile(r"<a\b([^>]*)>(?:(?!<a\b|</a\s*>).)*</a\s*>", re.IGNORECASE | re.DOTALL)
_ITEM_RE = re.compile(r"<(/?)li(?=[\s>/])([^>]*)>", re.IGNORECASE)
_ITEM_BREAK_RE = re.compile(r"<li(?=[\s>/])|</(?:ul|ol)\s*>", re.IGNORECASE)
_CLASS_RE = re.compile(r"""\sclass\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+)""", re.IGNORECASE)
_CURRENT_RE = re.compile(r"""aria-current\s*=\s*["']?page\b(?!-)""", re.IGNORECASE)
_LIST_START_RE = re.compile(r"<(?:ul|ol)(?=[\s>/])[^>]*>", re.IGNORECASE)
_SECONDARY_RE = re.compile(r"breadcrumb|pagination|pager", re.IGNORECASE)
_LABEL = "사이트 페이지"
_LIST_STYLE = "display:flex;flex-wrap:wrap;gap:8px 16px;margin:0;padding:0;list-style:none"


def _linked_files(masked: str) -> set[str]:
    files = set()
    for double, single, bare in _HREF_RE.findall(masked):
        value = unquote(unescape(double or single or bare)).strip().split("#")[0].split("?")[0]
        files.add(value.removeprefix("./").lstrip("/").lower())
    return files


def _enclosing_item(inner: str, start: int) -> tuple[re.Match, int | None] | None:
    depth = 0
    outer = None
    for tag in _ITEM_RE.finditer(inner):
        if not tag.group(1):
            if depth == 0:
                outer = tag
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                if outer.start() < start < tag.start():
                    return outer, tag.end()
                outer = None
    if outer is None or outer.start() > start:
        return None
    following = _ITEM_BREAK_RE.search(inner, start)
    return outer, following.start() if following else None


def _nav_edit(nav: re.Match, site_pages: Sequence, slug: str) -> tuple[int, str, list[str]] | None:
    inner = nav.group(1)
    first_list = _LIST_START_RE.search(inner)
    if _SECONDARY_RE.search(nav.group(0)[:nav.start(1) - nav.start()] + (first_list.group(0) if first_list else "")):
        return None
    linked = _linked_files(inner)
    siblings = [page for page in site_pages if page.slug != slug]
    names = {page.file.lower() for page in siblings}
    pages = [page for page in siblings if page.file.lower() not in linked]
    anchors = [anchor for anchor in _ANCHOR_RE.finditer(inner) if _linked_files(anchor.group(0)) & names]
    current = {page.file.lower() for page in site_pages if page.slug == slug} if any(_CURRENT_RE.search(anchor.group(1)) for anchor in _ANCHOR_RE.finditer(inner)) else set()
    if len((linked | current) & {page.file.lower() for page in site_pages}) < 2 or not pages or not anchors:
        return None
    last = anchors[-1]
    anchor_class = (_CLASS_RE.search(last.group(1)) or [""])[0]
    item = _enclosing_item(inner, last.start())
    links = [f'<a href="{escape(page.file, quote=True)}"{anchor_class}>{escape(page.title)}</a>' for page in pages]
    if item is None:
        return nav.start(1) + last.end(), "".join(links), [page.file for page in pages]
    opening, end = item
    if end is None:
        return None
    item_class = (_CLASS_RE.search(opening.group(2)) or [""])[0]
    return nav.start(1) + end, "".join(f"<li{item_class}>{link}</li>" for link in links), [page.file for page in pages]


def _insertion_point(masked: str) -> int | None:
    header = re.search(r"<header(?=[\s>/])[^>]*>", masked, re.IGNORECASE)
    if header:
        closing = re.search(r"</header\s*>", masked[header.end():], re.IGNORECASE)
        return header.end() + closing.start() if closing else header.end()
    nav = re.search(r"<nav(?=[\s>/])[^>]*>.*?</nav\s*>", masked, re.IGNORECASE | re.DOTALL)
    if nav:
        return nav.end()
    body = re.search(r"<body\b[^>]*>", masked, re.IGNORECASE)
    if body is None:
        return None
    skip_link = re.match(r"\s*<a\b[^>]*>.*?</a\s*>", masked[body.end():], re.IGNORECASE | re.DOTALL)
    return body.end() + (skip_link.end() if skip_link else 0)


def ensure_site_navigation(html: str, site_pages: Sequence, slug: str) -> tuple[str, list[str]]:
    """Add a plain list of links to every page of the site when the page does not already link to all its siblings."""
    if len(site_pages) < 2:
        return html, []
    masked = _mask(html)
    linked = _linked_files(masked)
    siblings = [page for page in site_pages if page.slug != slug]
    missing = [page.file for page in siblings if page.file.lower() not in linked]
    if not missing:
        return html, []
    edits = [edit for edit in (_nav_edit(nav, site_pages, slug) for nav in _NAV_RE.finditer(masked)) if edit]
    if edits:
        for point, added, _ in sorted(edits, reverse=True):
            html = f"{html[:point]}{added}{html[point:]}"
        files = dict.fromkeys(file for _, _, names in edits for file in names)
        return html, [f"added the missing sibling page link(s) {', '.join(files)} to the existing navigation"]
    point = _insertion_point(masked)
    if point is None:
        return html, []
    marked = _CURRENT_RE.search(masked) is not None
    items = "".join(
        f'<li><a href="{escape(page.file, quote=True)}"{" aria-current=\"page\"" if page.slug == slug and not marked else ""}>{escape(page.title)}</a></li>'
        for page in site_pages
    )
    nav = f'<nav aria-label="{_LABEL}"><ul style="{_LIST_STYLE}">{items}</ul></nav>'
    return f"{html[:point]}{nav}{html[point:]}", [f"linked the sibling page(s) {', '.join(missing)} from a new site navigation"]
