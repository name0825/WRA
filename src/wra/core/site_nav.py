import re
from html import escape, unescape
from typing import Sequence
from urllib.parse import unquote

from wra.generator.logo_insert import _mask

_HREF_RE = re.compile(r"""<a\b[^>]*?\shref\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE | re.DOTALL)
_LABEL = "사이트 페이지"
_LIST_STYLE = "display:flex;flex-wrap:wrap;gap:8px 16px;margin:0;padding:0;list-style:none"


def _linked_files(masked: str) -> set[str]:
    files = set()
    for double, single in _HREF_RE.findall(masked):
        value = unquote(unescape(double or single)).strip().split("#")[0].split("?")[0]
        files.add(value.removeprefix("./").lstrip("/").lower())
    return files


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
    missing = [page.file for page in site_pages if page.slug != slug and page.file.lower() not in linked]
    if not missing:
        return html, []
    point = _insertion_point(masked)
    if point is None:
        return html, []
    items = "".join(
        f'<li><a href="{escape(page.file, quote=True)}"{" aria-current=\"page\"" if page.slug == slug else ""}>{escape(page.title)}</a></li>'
        for page in site_pages
    )
    nav = f'<nav aria-label="{_LABEL}"><ul style="{_LIST_STYLE}">{items}</ul></nav>'
    return f"{html[:point]}{nav}{html[point:]}", [f"linked the sibling page(s) {', '.join(missing)} from a new site navigation"]
