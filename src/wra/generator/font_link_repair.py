import re
from urllib.parse import unquote_plus

PRETENDARD_VARIABLE_URL = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css"
PRETENDARD_STATIC_URL = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/static/pretendard-dynamic-subset.css"

_GOOGLE_CSS_URL = re.compile(r"https?://fonts\.googleapis\.com/css2\?[^\"'\s<>)]*", re.IGNORECASE)
_INVALID_JSDELIVR_URL = re.compile(r"https?://cdn\.jsdelivr\.net/npm/@[^/@\"'\s<>)]+@[^/\"'\s<>)]*/[^\"'\s<>)]*", re.IGNORECASE)
_RAW_SCRIPT_OR_COMMENT =re.compile(r"<!--.*?-->|<script\b.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_IMPORT_PREFIX = re.compile(r"@import\s*(?:url\(\s*)?[\"']?\s*$", re.IGNORECASE)
_PARAM_SEPARATOR = re.compile(r"&(?:amp;)?")


def _mask(html: str) -> str:
    return _RAW_SCRIPT_OR_COMMENT.sub(lambda block: " " * len(block.group(0)), html)


def _family_name(param: str) -> str | None:
    if not param.lower().startswith("family="):
        return None
    return unquote_plus(param[len("family="):]).split(":", 1)[0].strip()


def _pretendard_url(name: str) -> str:
    return PRETENDARD_VARIABLE_URL if "variable" in name.lower() else PRETENDARD_STATIC_URL


def _split_url(url: str) -> tuple[list[str], list[str], str]:
    query = url.split("?", 1)[1]
    separator = "&amp;" if "&amp;" in query else "&"
    kept: list[str] = []
    moved: list[str] = []
    for param in _PARAM_SEPARATOR.split(query):
        name = _family_name(param)
        if name is not None and name.lower().startswith("pretendard"):
            moved.append(_pretendard_url(name))
        else:
            kept.append(param)
    return kept, list(dict.fromkeys(moved)), separator


def _link_end(masked: str, start: int, end: int) -> int | None:
    tag_start = masked.rfind("<", 0, start)
    if tag_start < 0 or masked[tag_start:tag_start + 5].lower() != "<link" or ">" in masked[tag_start:start]:
        return None
    close = masked.find(">", end)
    return close + 1 if close >= 0 else None


def _import_start(masked: str, start: int) -> int | None:
    statement = masked.rfind("@import", 0, start)
    if statement < 0 or not _IMPORT_PREFIX.search(masked[statement:start]):
        return None
    return statement


def repair_google_pretendard(html: str) -> tuple[str, list[str]]:
    """Point Pretendard at jsdelivr, since Google Fonts does not host it.

    A `fonts.googleapis.com/css2` URL that requests a Pretendard family
    returns 400, so the font never loads. When Pretendard is the only family
    the URL is swapped for the matching jsdelivr stylesheet; when it is
    mixed with other families, those stay on Google Fonts and Pretendard
    gets a sibling `<link>` (or `@import`) of its own.
    """
    masked = _mask(html)
    notes: list[str] = []
    for match in reversed(list(_GOOGLE_CSS_URL.finditer(masked))):
        start, end = match.span()
        kept, moved, separator = _split_url(match.group(0))
        if not moved:
            continue
        has_other_family = any(_family_name(param) is not None for param in kept)
        if has_other_family:
            replacement = match.group(0).split("?", 1)[0] + "?" + separator.join(kept)
            siblings = moved
        else:
            replacement = moved[0]
            siblings = moved[1:]
        link_end = _link_end(masked, start, end)
        import_start = None if link_end is not None else _import_start(masked, start)
        if link_end is None and import_start is None:
            if has_other_family or siblings:
                continue
        edited = html
        if siblings:
            if link_end is not None:
                tags = "".join(f'\n<link rel="stylesheet" href="{url}">' for url in siblings)
                edited = edited[:link_end] + tags + edited[link_end:]
            elif import_start is not None:
                imports = "".join(f'@import url("{url}");\n' for url in siblings)
                edited = edited[:import_start] + imports + edited[import_start:]
        offset = len(edited) - len(html) if import_start is not None and siblings else 0
        edited = edited[:start + offset] + replacement + edited[end + offset:]
        html = edited
        notes.append(f"Pretendard moved from Google Fonts to jsdelivr: {', '.join(moved)}")
    notes.reverse()
    for match in reversed(list(_INVALID_JSDELIVR_URL.finditer(_mask(html)))):
        if "pretendard" not in match.group(0).lower():
            continue
        replacement = _pretendard_url(match.group(0))
        html = html[:match.start()] + replacement + html[match.end():]
        notes.append(f"Pretendard jsdelivr package is not a real one: {match.group(0)} -> {replacement}")
    return html, notes
