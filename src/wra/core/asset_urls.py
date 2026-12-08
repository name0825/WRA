import re
from collections.abc import Callable


URLRewrite = Callable[[str], str | None]
_ATTRIBUTE_RE = re.compile(r"""(?<![\w:-])((srcset|src|(?:xlink:)?href|poster|data-src)\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.I)
_CSS_URL_RE = re.compile(r"""(url\(\s*)(["']?)([^"')]+)\2(\s*\))""", re.I)
_CANDIDATE_START = re.compile(r"[^,\t\n\f\r ]")
_URL_TOKEN = re.compile(r"[^\t\n\f\r ]+")
_DESCRIPTOR_END = re.compile(r"\([^)]*\)|,")


def _rewrite_srcset(value: str, rewrite_url: URLRewrite) -> str:
    parts: list[str] = []
    cursor = 0
    index = 0
    while start := _CANDIDATE_START.search(value, index):
        token = _URL_TOKEN.match(value, start.start())
        url = token.group().rstrip(",")
        end = start.start() + len(url)
        replacement = rewrite_url(url)
        if replacement is not None:
            parts.extend((value[cursor:start.start()], replacement))
            cursor = end
        index = token.end()
        if end == index:
            for delimiter in _DESCRIPTOR_END.finditer(value, index):
                if delimiter.group() == ",":
                    index = delimiter.end()
                    break
            else:
                break
    parts.append(value[cursor:])
    return "".join(parts)


def rewrite_asset_urls(html: str, rewrite_url: URLRewrite, *, rewrite_css: URLRewrite | None = None) -> str:
    def replace_attribute(match: re.Match[str]) -> str:
        quote, value = next((quote, match[group]) for quote, group in (('"', 3), ("'", 4), ("", 5)) if match[group] is not None)
        target = _rewrite_srcset(value, rewrite_url) if match[2].lower() == "srcset" else rewrite_url(value)
        return match[0] if target is None else f"{match[1]}{quote}{target}{quote}"

    rewritten = _ATTRIBUTE_RE.sub(replace_attribute, html)
    if rewrite_css is None:
        return rewritten

    def replace_css(match: re.Match[str]) -> str:
        value = match[3].rstrip()
        target = rewrite_css(value)
        return match[0] if target is None else f"{match[1]}{match[2]}{target}{match[3][len(value):]}{match[2]}{match[4]}"

    return _CSS_URL_RE.sub(replace_css, rewritten)
