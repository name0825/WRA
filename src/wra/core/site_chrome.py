import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from html import unescape
from string import Template
from urllib.parse import parse_qs, unquote, urlsplit

from wra.core.site_nav import _ANCHOR_RE, _CURRENT_RE, _HREF_RE, _ITEM_RE, _NAV_RE, _linked_files
from wra.generator.logo_insert import _mask

logger = logging.getLogger(__name__)

MARK = "data-wra-chrome"
_PARTS = ("header", "footer")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_STYLE_RE = re.compile(r"<style(?P<attrs>[^>]*)>(?P<css>.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
_SCRIPT_RE = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
_CHROME_STYLE_RE = re.compile(r"""<style\b[^>]*\sdata-wra-repair\s*=\s*["']?chrome\b[^>]*>.*?</style\s*>""", re.IGNORECASE | re.DOTALL)
_CHROME_SCRIPT_RE = re.compile(rf"<script\b[^>]*\s{MARK}\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_CONTRAST_RE = re.compile(r"""\sdata-wra-(?:contrast(?:-hover|-scope)?|tracking|focus)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_CURRENT_ATTR_RE = re.compile(r"""\saria-current\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_CLASS_ATTR_RE = re.compile(r"""\sclass\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)
_ID_ATTR_RE = re.compile(r"""\sid\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)
_ANCHOR_TAG_RE = re.compile(r"<a\b[^>]*>", re.IGNORECASE)
_HASH_HREF_RE = re.compile(r"""(?P<head>\shref\s*=\s*)(?P<quote>["'])#(?P<target>[^"']*)(?P=quote)""", re.IGNORECASE)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_SELECTOR_TOKEN_RE = re.compile(r"([.#])(-?[_a-zA-Z][\w-]*)")
_LEFTMOST_RE = re.compile(r"^(\s*(?:(?:html\s+)?body\s*>\s*)?)(header|footer)(?![\w-])", re.IGNORECASE)
_VAR_USE_RE = re.compile(r"var\(\s*(--[\w-]+)")
_VAR_DEF_RE = re.compile(r"(?<![\w-])(--[\w-]+)\s*:\s*([^;{}]+)")
_SCOPE = f":is([{MARK}],[{MARK}] *)"
_SELECT_ONE_RE = re.compile(r"""querySelector\(\s*(['"`])(.*?)\1\s*[,)]""", re.DOTALL)
_SELECT_ALL_RE = re.compile(r"""(?:querySelectorAll|closest|matches)\(\s*(['"`])(.*?)\1\s*[,)]""", re.DOTALL)
_BY_ID_RE = re.compile(r"""getElementById\(\s*(['"`])(.*?)\1\s*[,)]""", re.DOTALL)
_BY_CLASS_RE = re.compile(r"""getElementsByClassName\(\s*(['"`])(.*?)\1\s*[,)]""", re.DOTALL)
_CALL_RE = re.compile(r"\b(?:getElementById|querySelectorAll|querySelector|getElementsByClassName|closest|matches)\s*\(")
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_TYPE_RE = re.compile(r"\*|[a-zA-Z][\w-]*")
_STUB = "data-wra-chrome-stub"
_STUB_RE = re.compile(rf"<span\b[^>]*\s{_STUB}\b[^>]*></span>", re.IGNORECASE)
_EXTERNAL_RE =re.compile(r"^(?:mailto:|tel:|https?://)", re.IGNORECASE)
_CLASS_TOGGLE_RE = re.compile(r"""classList\.(?:toggle|add|replace)\(\s*['"]([\w-]+)['"]""")
_TOGGLE_CLASS_RE = re.compile(r"(?:menu|nav)[-_]?(?:toggle|toggler|btn|button)|hamburger|burger", re.IGNORECASE)
_NAV_OPEN_RE = re.compile(r"<nav[\s/>]", re.IGNORECASE)
_SAFE_NAME_RE = re.compile(r"-?[_a-zA-Z][\w-]*")
_STATE_NAMES = ("open", "is-open", "opened", "is-opened", "active", "is-active", "show", "is-shown", "shown", "expanded", "is-expanded", "nav-open", "menu-open", "toggled")
_PLATFORM_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org", "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "medium.com", "velog.io", "tistory.com", "notion.so", "behance.net", "dribbble.com", "t.me", "discord.com", "blog.naver.com", "naver.com", "kakao.com"})
_RESERVED_HOSTS = frozenset({"example.com", "example.org", "example.net"})
_RESERVED_SUFFIXES = (".example.com", ".example.org", ".example.net", ".invalid", ".example")
_TOGGLE_JS = "(function(){if(window.__wraChromeToggle)return;window.__wraChromeToggle=1;var B=$B,M=$M,C=$C,T=$T;function menu(b){var h=b.closest('header')||document;var m=null;if(M){try{m=h.querySelector('#'+(window.CSS&&CSS.escape?CSS.escape(M):M));}catch(e){}m=m||document.getElementById(M);}return m||h.querySelector('nav');}document.addEventListener('click',function(e){var b=e.target&&e.target.closest?e.target.closest(B):null;if(!b)return;var m=menu(b);if(!m)return;e.preventDefault();e.stopImmediatePropagation();var open=b.getAttribute('aria-expanded')!=='true';b.setAttribute('aria-expanded',String(open));if(C){T.forEach(function(t){var el=t==='menu'?m:t==='button'?b:t==='header'?b.closest('header'):t==='body'?document.body:null;if(el)el.classList.toggle(C,open);});return;}if(open){if(m.hidden){m.hidden=false;m.setAttribute('data-wra-was-hidden','');}m.style.display='';if(getComputedStyle(m).display==='none')m.style.display='block';}else{m.style.display='';if(m.hasAttribute('data-wra-was-hidden'))m.hidden=true;}},true);})();"


@dataclass(frozen=True)
class SiteChrome:
    header: str | None
    footer: str | None
    header_css: tuple[str, ...]
    footer_css: tuple[str, ...]
    variables: tuple[tuple[str, str], ...]
    scripts: tuple[str, ...]
    tokens: frozenset[str]
    active_anchor_classes: frozenset[str]
    active_item_classes: frozenset[str]
    fixed_header: bool = False
    toggle: str | None = None
    toggle_tokens: frozenset[str] = frozenset()
    file: str | None = None


def _blank_comments(html: str) -> str:
    return _COMMENT_RE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), html)


def _close(masked: str, tag: str, opening: re.Match) -> int | None:
    depth = 0
    for match in re.finditer(rf"<(/?){tag}(?=[\s>/])[^>]*>", masked[opening.start():], re.IGNORECASE):
        if match.group(1):
            depth -= 1
            if depth == 0:
                return opening.start() + match.end()
        elif not match.group(0).endswith("/>"):
            depth += 1
    return None


def _spans(masked: str, tag: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    end = -1
    for opening in re.finditer(rf"<{tag}(?=[\s>/])[^>]*>", masked, re.IGNORECASE):
        if opening.start() < end:
            continue
        close = _close(masked, tag, opening)
        if close is not None:
            spans.append((opening.start(), close))
            end = close
    return spans


def _locate(html: str) -> dict[str, tuple[int, int] | None]:
    masked = _mask(html)
    main = re.search(r"<main(?=[\s>/])", masked, re.IGNORECASE)
    main_closes = list(re.finditer(r"</main\s*>", masked, re.IGNORECASE))
    after = main_closes[-1].end() if main_closes else 0
    header = next((span for span in _spans(masked, "header") if main is None or span[0] < main.start()), None)
    footer = next((span for span in reversed(_spans(masked, "footer")) if span[0] >= after), None)
    return {"header": header, "footer": footer}


def _remove(html: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        html = html[:start] + html[end:]
    return html


def _tokens(markup: str) -> set[str]:
    found = set()
    for double, single, bare in (match.groups() for match in _CLASS_ATTR_RE.finditer(markup)):
        found.update(f".{name}" for name in (double or single or bare).split())
    for double, single, bare in (match.groups() for match in _ID_ATTR_RE.finditer(markup)):
        found.add(f"#{double or single or bare}")
    return found


def _chrome_references(script: str) -> set[str]:
    values = [value for _, value in _SELECT_ONE_RE.findall(script) + _SELECT_ALL_RE.findall(script)]
    literals = values + [value for _, value in _BY_ID_RE.findall(script) + _BY_CLASS_RE.findall(script)]
    if not literals or len(_CALL_RE.findall(script)) != len(literals) or any("${" in value for value in literals):
        return set()
    if any(re.fullmatch(r"\s*[.#][\w-]+\s*", value) is None for value in values):
        return set()
    return _references(script)


def _references(script: str, single_only: bool = False) -> set[str]:
    found: set[str] = set()
    for _, value in _SELECT_ONE_RE.findall(script):
        found |= _selector_tokens(value)
    found.update(f"#{value.strip()}" for _, value in _BY_ID_RE.findall(script))
    if not single_only:
        for _, value in _SELECT_ALL_RE.findall(script):
            found |= _selector_tokens(value)
        for _, value in _BY_CLASS_RE.findall(script):
            found.update(f".{name}" for name in value.split())
    return found


def _inline_scripts(html: str) -> list[str]:
    scan = _blank_comments(html)
    return [html[match.start("body"):match.end("body")] for match in _SCRIPT_RE.finditer(scan) if "src" not in match.group("attrs").lower() and "json" not in match.group("attrs").lower()]


def _plain_styles(html: str) -> list[tuple[int, int]]:
    scan = _blank_comments(html)
    return [match.span("css") for match in _STYLE_RE.finditer(scan) if not match.group("attrs").strip()]


def _clean(fragment: str) -> str:
    fragment = _CONTRAST_RE.sub("", fragment)
    opening = re.match(r"<(header|footer)(?=[\s>/])[^>]*>", fragment, re.IGNORECASE)
    if opening and MARK not in opening.group(0):
        name_end = 1 + len(opening.group(1))
        fragment = f"{fragment[:name_end]} {MARK}{fragment[name_end:]}"
    return fragment


def _class_names(attrs: str) -> list[str]:
    found = _CLASS_ATTR_RE.search(attrs)
    return (found.group(1) or found.group(2) or found.group(3) or "").split() if found else []


def _retag(attrs: str, drop: frozenset[str], add: frozenset[str], current: bool) -> str:
    attrs = _CURRENT_ATTR_RE.sub("", attrs)
    existing = _class_names(attrs)
    names = [name for name in existing if name not in drop] + [name for name in sorted(add) if name not in existing]
    if names != existing:
        attrs = _CLASS_ATTR_RE.sub("", attrs, count=1)
        if names:
            attrs += f' class="{" ".join(names)}"'
    return attrs + (' aria-current="page"' if current else "")


def _anchors(fragment: str) -> list[tuple[re.Match, re.Match | None]]:
    navs = [match.span(1) for match in _NAV_RE.finditer(fragment)]
    events = sorted([(match, True) for match in _ITEM_RE.finditer(fragment)] + [(match, False) for match in _ANCHOR_RE.finditer(fragment)], key=lambda event: event[0].start())
    stack: list[re.Match] = []
    found = []
    for match, is_item in events:
        if is_item:
            if not match.group(1):
                stack.append(match)
            elif stack:
                stack.pop()
        elif not navs or any(low <= match.start() < high for low, high in navs):
            found.append((match, stack[-1] if stack else None))
    return found


def _active_classes(fragments: list[str]) -> tuple[frozenset[str], frozenset[str]]:
    current_anchor: set[str] = set()
    current_item: set[str] = set()
    other_anchor: set[str] = set()
    other_item: set[str] = set()
    for fragment in fragments:
        for anchor, item in _anchors(fragment):
            is_current = _CURRENT_RE.search(anchor.group(1)) is not None
            (current_anchor if is_current else other_anchor).update(_class_names(anchor.group(1)))
            if item is not None:
                (current_item if is_current else other_item).update(_class_names(item.group(2)))
    return frozenset(current_anchor - other_anchor), frozenset(current_item - other_item)


def _mark_page(fragment: str, chrome: SiteChrome, file: str) -> str:
    fragment = _ANCHOR_TAG_RE.sub(lambda match: _CURRENT_ATTR_RE.sub("", match.group(0)), fragment)
    target = file.lower()
    edits: list[tuple[int, int, str]] = []
    items: dict[int, tuple[re.Match, bool]] = {}
    for anchor, item in _anchors(fragment):
        is_target = target in _linked_files(anchor.group(0))
        edits.append((anchor.start(1), anchor.end(1), _retag(anchor.group(1), chrome.active_anchor_classes, chrome.active_anchor_classes if is_target else frozenset(), is_target)))
        if item is not None:
            items[item.start(2)] = (item, is_target or items.get(item.start(2), (item, False))[1])
    for item, is_target in items.values():
        edits.append((item.start(2), item.end(2), _retag(item.group(2), chrome.active_item_classes, chrome.active_item_classes if is_target else frozenset(), False)))
    for start, end, text in sorted(edits, reverse=True):
        fragment = fragment[:start] + text + fragment[end:]
    return fragment


def _retarget_anchors(fragment: str, lead_file: str, ids: set[str]) -> str:
    def retarget(match: re.Match) -> str:
        target = unquote(unescape(match.group("target")))
        if not target or target.lower() == "top" or target.startswith(("!", "/")) or f"#{target}" in ids:
            return match.group(0)
        return f"{match.group('head')}{match.group('quote')}{lead_file}#{match.group('target')}{match.group('quote')}"

    return _ANCHOR_TAG_RE.sub(lambda tag: _HASH_HREF_RE.sub(retarget, tag.group(0)), fragment)


def _split_top(text: str, separator: str = ",") -> list[str]:
    parts = []
    depth = 0
    quote = ""
    last = 0
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        elif char == separator and depth == 0:
            parts.append(text[last:index])
            last = index + 1
    parts.append(text[last:])
    return parts


@dataclass
class _Node:
    start: int
    end: int
    prelude: str
    prelude_end: int
    body: str
    children: list["_Node"] | None
    opaque: bool


def _skip_string(css: str, index: int, high: int) -> int:
    quote = css[index]
    index += 1
    while index < high and css[index] != quote:
        index += 2 if css[index] == "\\" else 1
    return index + 1


def _match_brace(css: str, opening: int, high: int) -> int | None:
    depth = 0
    index = opening
    while index < high:
        if css.startswith("/*", index):
            end = css.find("*/", index + 2)
            index = high if end < 0 else end + 2
            continue
        char = css[index]
        if char in "\"'":
            index = _skip_string(css, index, high)
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _scan(css: str, low: int, high: int) -> list[_Node]:
    nodes: list[_Node] = []
    index = low
    while index < high:
        if css[index].isspace():
            index += 1
            continue
        if css.startswith("/*", index):
            end = css.find("*/", index + 2)
            index = high if end < 0 else end + 2
            continue
        start = index
        while index < high:
            if css.startswith("/*", index):
                end = css.find("*/", index + 2)
                index = high if end < 0 else end + 2
                continue
            if css[index] in "\"'":
                index = _skip_string(css, index, high)
                continue
            if css[index] in "{;}":
                break
            index += 1
        if index >= high:
            break
        if css[index] == "}":
            index += 1
            continue
        prelude = _CSS_COMMENT_RE.sub("", css[start:index]).strip()
        if css[index] == ";":
            nodes.append(_Node(start, index + 1, prelude, index, "", None, True))
            index += 1
            continue
        close = _match_brace(css, index, high)
        if close is None:
            break
        lowered = prelude.lower()
        if lowered.startswith(("@media", "@supports")):
            nodes.append(_Node(start, close + 1, prelude, index, "", _scan(css, index + 1, close), False))
        else:
            nodes.append(_Node(start, close + 1, prelude, index, css[index + 1:close], None, lowered.startswith("@")))
        index = close + 1
    return nodes


def _selector_tokens(selector: str) -> set[str]:
    bare = re.sub(r"""\[[^\]]*\]|"[^"]*"|'[^']*'""", "", selector)
    return {f"{kind}{name}" for kind, name in _SELECTOR_TOKEN_RE.findall(bare)}


def _selector_tags(selector: str) -> set[str]:
    bare = re.sub(r"""\[[^\]]*\]|"[^"]*"|'[^']*'|\([^)]*\)|::?[\w-]+|[.#][\w-]+""", " ", selector)
    return {name.lower() for name in re.findall(r"[a-zA-Z][\w-]*", bare)}


def _kind(selector: str, tag: str, own: set[str], shared: set[str], bare_tag: bool = True, tags: set[str] | None = None) -> str | None:
    leftmost = _LEFTMOST_RE.match(selector)
    if bare_tag and leftmost and leftmost.group(2).lower() == tag:
        return "own"
    tokens = _selector_tokens(selector)
    if tokens & own:
        return "own"
    if tokens and tokens <= (own | shared):
        return "shared"
    if tags and not tokens:
        names = _selector_tags(selector)
        if names and names <= tags:
            return "tag"
    return None


def _split_subject(selector: str) -> tuple[str, str, bool]:
    cut = 0
    depth = 0
    sibling = False
    for index, char in enumerate(selector):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif depth == 0 and (char.isspace() or char in ">+~"):
            cut = index + 1
            sibling = sibling or char in "+~"
    return selector[:cut], selector[cut:], sibling


def _inside_chrome(selector: str, own: set[str], shared: set[str], tags: set[str], state: frozenset[str] = frozenset()) -> bool:
    head, compound, sibling = _split_subject(selector.strip())
    if sibling:
        def inside(part: str) -> bool:
            part_tokens = _selector_tokens(part)
            if part_tokens:
                return part_tokens <= (own | shared | state)
            part_tags = _selector_tags(part)
            return bool(part_tags) and part_tags <= tags

        return all(inside(part) for part in _parts(selector.strip())[::2])
    tokens = _selector_tokens(compound)
    if tokens:
        return tokens <= (own | shared | state)
    names = _selector_tags(compound)
    if names:
        return names <= tags
    return bool(head.strip())


def _parts(selector: str) -> list[str]:
    parts: list[str] = []
    current = ""
    separator = ""
    depth = 0
    for char in selector:
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        if depth == 0 and (char.isspace() or char in ">+~"):
            if current:
                parts.append(current)
                current = ""
            separator += char
        else:
            if separator:
                parts.append(separator)
                separator = ""
            current += char
    return parts + [current] if current else parts


def _scope_compound(compound: str) -> str:
    found = _TYPE_RE.match(compound)
    split = found.end() if found else 0
    return compound[:split] + _SCOPE + compound[split:]


def _scoped(selector: str) -> str:
    selector = selector.strip()
    head, compound, sibling = _split_subject(selector)
    if sibling:
        return "".join(_scope_compound(part) if index % 2 == 0 else part for index, part in enumerate(_parts(selector)))
    return head + _scope_compound(compound)


def _collect(css: str, nodes: list[_Node], tag: str, own: set[str], shared: set[str], tags: set[str], state: frozenset[str]) -> list[str]:
    rules = []
    for node in nodes:
        if node.opaque:
            continue
        if node.children is not None:
            inner = _collect(css, node.children, tag, own, shared, tags, state)
            if inner:
                rules.append(f"{node.prelude}{{{''.join(inner)}}}")
            continue
        kept = []
        for selector in _split_top(node.prelude):
            if _kind(selector, tag, own, shared, tags=tags) and _inside_chrome(selector, own, shared, tags, state):
                kept.append(_scoped(selector))
        if kept:
            rules.append(f"{','.join(kept)}{{{node.body}}}")
    return rules


def _prune(nodes: list[_Node], doomed: Callable[[str], bool]) -> tuple[list[tuple[int, int, str]], bool]:
    edits: list[tuple[int, int, str]] = []
    removed = 0
    for node in nodes:
        if node.opaque:
            continue
        if node.children is not None:
            inner, gone = _prune(node.children, doomed)
            if gone:
                edits.append((node.start, node.end, ""))
                removed += 1
            else:
                edits.extend(inner)
            continue
        selectors = _split_top(node.prelude)
        kept = [selector for selector in selectors if not doomed(selector)]
        if not kept:
            edits.append((node.start, node.end, ""))
            removed += 1
        elif len(kept) != len(selectors):
            edits.append((node.start, node.prelude_end, ",".join(kept)))
    return edits, bool(nodes) and removed == len(nodes)


def _header_roots(fragment: str) -> list[str]:
    roots: list[str] = []
    depth = 0
    for match in re.finditer(r"<(/?)([a-zA-Z][\w-]*)[^>]*>", _mask(fragment)):
        if match.group(1):
            depth -= 1
            continue
        if depth <= 1:
            roots.append(fragment[match.start():match.end()])
        if match.group(2).lower() not in _VOID and not match.group(0).endswith("/>"):
            depth += 1
    return roots


def _fixed_header(fragment: str, styles: list[str]) -> bool:
    roots = _header_roots(fragment)
    if any(any(name == "fixed" or name.endswith(":fixed") for name in _class_names(root)) or re.search(r"""\sstyle\s*=\s*["'][^"']*position\s*:\s*fixed""", root, re.IGNORECASE) for root in roots):
        return True
    root_tokens = set().union(set(), *(_tokens(root) for root in roots))

    def fixes(nodes: list[_Node]) -> bool:
        for node in nodes:
            if node.opaque:
                continue
            if node.children is not None:
                if fixes(node.children):
                    return True
                continue
            if not re.search(r"position\s*:\s*fixed", node.body, re.IGNORECASE):
                continue
            for selector in _split_top(node.prelude):
                compound = _split_subject(selector.strip())[1]
                if _selector_tokens(compound) & root_tokens or _selector_tags(compound) == {"header"}:
                    return True
        return False

    return any(fixes(_scan(text, 0, len(text))) for text in styles)


def _variables(styles: str, rules: list[str], defined: set[str]) -> list[tuple[str, str]]:
    definitions: dict[str, str] = {}
    for name, value in _VAR_DEF_RE.findall(styles):
        definitions.setdefault(name, value.strip())
    needed: list[str] = []
    queue = [name for rule in rules for name in _VAR_USE_RE.findall(rule)]
    while queue:
        name = queue.pop(0)
        if name in needed or name in defined or name not in definitions:
            continue
        needed.append(name)
        queue.extend(_VAR_USE_RE.findall(definitions[name]))
    return [(name, definitions[name]) for name in needed]


def _external(markup: str) -> set[str]:
    return {value.strip() for double, single, bare in _HREF_RE.findall(_mask(markup)) if _EXTERNAL_RE.match(value := (double or single or bare).strip())}


def _placeholder(href: str) -> bool:
    if "＠" in href:
        return True
    try:
        parts = urlsplit(href)
    except ValueError:
        return False
    scheme = parts.scheme.lower()
    if scheme in ("mailto", "tel"):
        target, _, query = href.split(":", 1)[1].partition("?")
        addresses = [unquote(part).strip() for part in target.split(",")] + [value.strip() for value in parse_qs(query).get("to", [])]
        addresses = [address for address in addresses if address]
        if not addresses:
            return True
        if scheme == "tel":
            return all(not any(char.isdigit() for char in address) for address in addresses)
        return all("@" not in address or _reserved(address.rsplit("@", 1)[1].lower()) for address in addresses)
    host = (parts.hostname or "").lower()
    if _reserved(host):
        return True
    return host.removeprefix("www.") in _PLATFORM_HOSTS and parts.path.strip("/") == "" and not parts.query and not parts.fragment


def _reserved(host: str) -> bool:
    return host in _RESERVED_HOSTS or host.endswith(_RESERVED_SUFFIXES)


def _selectors(nodes: list[_Node]) -> list[str]:
    found: list[str] = []
    for node in nodes:
        if node.opaque:
            continue
        found.extend(_selectors(node.children) if node.children is not None else _split_top(node.prelude))
    return found


def _compounds(selector: str) -> list[str]:
    return [part for part in _parts(selector) if not part[0].isspace() and part[0] not in ">+~"]


def _opening_tags(fragment: str) -> list[str]:
    return [fragment[match.start():match.end()] for match in re.finditer(r"<[a-zA-Z][^>]*>", _mask(fragment))]


def _control_id(tag: str) -> str:
    found = re.search(r"""\saria-controls\s*=\s*["']?([^"'\s>]*)""", tag, re.IGNORECASE)
    return found.group(1) if found and re.fullmatch(r"[\w-]+", found.group(1)) else ""


def _toggle(header: str, candidates: list[str], selectors: list[str]) -> tuple[str | None, frozenset[str]]:
    tags = _opening_tags(header)
    nav_ids = {token[1:] for tag in tags if _NAV_OPEN_RE.match(tag) for token in _tokens(tag) if token.startswith("#")}
    named = next(((tag, name) for tag in tags for name in _class_names(tag) if _TOGGLE_CLASS_RE.search(name) and _SAFE_NAME_RE.fullmatch(name)), None)
    if named is not None:
        control, name = named
        control_id = _control_id(control)
        button = f'[aria-controls="{control_id}"]' if control_id else f".{name}"
    else:
        control = next((tag for tag in tags if _control_id(tag) and _control_id(tag) in nav_ids), None)
        if control is None:
            return None, frozenset()
        control_id = _control_id(control)
        button = f'[aria-controls="{control_id}"]'
    menu = next((tag for tag in tags if control_id and f"#{control_id}" in _tokens(tag)), None) or next((tag for tag in tags if _NAV_OPEN_RE.match(tag)), None)
    menu_marks = set() if menu is None else _tokens(menu) | ({"nav"} if _NAV_OPEN_RE.match(menu) else set())
    header_marks = {"header"} | set().union(set(), *(_tokens(root) for root in _header_roots(header)))
    button_marks = _tokens(control)
    found: list[tuple[str, set[str]]] = []
    for candidate in candidates:
        found_targets: set[str] = set()
        for rule in selectors:
            for compound in _compounds(rule):
                tokens = _selector_tokens(compound)
                if f".{candidate}" not in tokens:
                    continue
                marks = (tokens - {f".{candidate}"}) | _selector_tags(compound)
                if marks & menu_marks:
                    found_targets.add("menu")
                elif marks & header_marks:
                    found_targets.add("header")
                elif marks & button_marks:
                    found_targets.add("button")
                elif marks & {"body", "html"}:
                    found_targets.add("body")
        found.append((candidate, found_targets))
    chosen, targets = next(((name, sorted(hit)) for name, hit in found if "menu" in hit), ("", []))
    if not chosen:
        chosen, targets = next(((name, sorted(hit)) for name, hit in found if hit - {"button"}), ("", []))
    script = Template(_TOGGLE_JS).substitute(B=json.dumps(f"header[{MARK}] {button}"), M=json.dumps(control_id), C=json.dumps(chosen), T=json.dumps(targets))
    return script, frozenset(_tokens(control))


def _extract(html: str) -> SiteChrome | None:
    located = _locate(html)
    fragments = {name: _clean(html[span[0]:span[1]]) for name, span in located.items() if span}
    if not fragments:
        return None
    outside = _tokens(_mask(_remove(html, [span for span in located.values() if span])))
    part_tokens = {name: _tokens(fragment) for name, fragment in fragments.items()}
    chrome_tokens = set().union(*part_tokens.values())
    exclusive = chrome_tokens - outside
    scripted = [name for script in _inline_scripts(html) for name in _CLASS_TOGGLE_RE.findall(script)]
    names = list(dict.fromkeys([name for name in scripted if name in _STATE_NAMES] + [name for name in scripted if name not in _STATE_NAMES] + list(_STATE_NAMES)))
    state = frozenset(f".{name}" for name in names) - outside
    candidates = [name for name in names if f".{name}" in state]
    texts = [html[low:high] for low, high in _plain_styles(html)]
    selectors = [selector for text in texts for selector in _selectors(_scan(text, 0, len(text)))]
    css = {name: [] for name in _PARTS}
    for text in texts:
        nodes = _scan(text, 0, len(text))
        for name in fragments:
            own = part_tokens[name] & exclusive
            tags = {tag.lower() for tag in re.findall(r"<([a-zA-Z][\w-]*)", fragments[name])}
            css[name].extend(_collect(text, nodes, name, own, part_tokens[name] - exclusive, tags, state))
    all_rules = [rule for rules in css.values() for rule in rules]
    styles = "\n".join(html[match.start("css"):match.end("css")] for match in _STYLE_RE.finditer(_blank_comments(html)))
    fixed = "header" in fragments and _fixed_header(fragments["header"], [html[match.start("css"):match.end("css")] for match in _STYLE_RE.finditer(_blank_comments(html)) if "chrome" not in match.group("attrs")])
    scripts = tuple(script for script in _inline_scripts(html) if (refs := _chrome_references(script)) and refs <= exclusive)
    anchor_classes, item_classes = _active_classes(list(fragments.values()))
    toggle, toggle_tokens = _toggle(fragments["header"], candidates, selectors) if "header" in fragments else (None, frozenset())
    return SiteChrome(
        header=fragments.get("header"),
        footer=fragments.get("footer"),
        header_css=tuple(dict.fromkeys(css["header"])),
        footer_css=tuple(dict.fromkeys(css["footer"])),
        variables=tuple(_variables(styles, all_rules, set())),
        scripts=scripts,
        tokens=frozenset(exclusive),
        active_anchor_classes=anchor_classes,
        active_item_classes=item_classes,
        fixed_header=fixed,
        toggle=toggle,
        toggle_tokens=toggle_tokens,
    )


def extract_site_chrome(html: str) -> SiteChrome | None:
    """The page's own header and footer with the CSS and scripts that drive them, or None when it has neither."""
    try:
        return _extract(html)
    except Exception:
        logger.warning("Could not extract the site chrome; the pages keep their own headers and footers", exc_info=True)
        return None


def _skip_reason(work: str, name: str, span: tuple[int, int], new: str, accepts: Callable[[str], bool]) -> str | None:
    old = work[span[0]:span[1]]
    candidate = work[:span[0]] + new + work[span[1]:]
    lost = {href for href in _external(old) - _external(candidate) if not _placeholder(href)}
    if lost:
        return f"the page's own <{name}> links {', '.join(sorted(lost))}"
    if not accepts(candidate):
        return "the swap would add a content finding"
    return None


def _stubs(candidate: str, old: str, known: set[str], referenced: set[str], emitted: set[str]) -> str:
    wanted = {token for token in (_tokens(old) | known) - _tokens(_mask(candidate)) if token in referenced and token[1:] not in emitted}
    emitted.update(token[1:] for token in wanted)
    return _stub_markup(wanted)


def _stub_markup(tokens: set[str]) -> str:
    names: dict[str, dict[str, str]] = {}
    for token in sorted(tokens):
        names.setdefault(token[1:], {})["id" if token[0] == "#" else "class"] = token[1:]
    return "".join(f'<span hidden aria-hidden="true" {_STUB} ' + " ".join(f'{attribute}="{value}"' for attribute, value in sorted(attributes.items())) + "></span>" for attributes in names.values())


def _apply(html: str, chrome: SiteChrome, file: str, accepts: Callable[[str], bool]) -> tuple[str, list[str]]:
    work = _CHROME_SCRIPT_RE.sub("", _CHROME_STYLE_RE.sub("", html))
    known = set().union(set(), *(_tokens(stub) for stub in _STUB_RE.findall(work)))
    work = _STUB_RE.sub("", work)
    scripts = _inline_scripts(work)
    referenced = set().union(set(), *(_references(script, True) for script in scripts))
    emitted: set[str] = set()
    notes: list[str] = []
    original = _locate(work)
    outside_masked = _mask(_remove(work, [span for span in original.values() if span]))
    outside_all = _tokens(outside_masked)
    old_tokens = {name: _tokens(work[span[0]:span[1]]) for name, span in original.items() if span}
    swapped: list[str] = []
    for name in _PARTS:
        fragment = getattr(chrome, name)
        if fragment is None:
            continue
        if name == "header" and chrome.fixed_header:
            notes.append(f"skipped the site header on {file}: the lead header is position:fixed")
            continue
        span = _locate(work)[name]
        if span is None:
            notes.append(f"skipped the site {name} on {file}: the page has no <{name}>")
            continue
        new = _mark_page(fragment, chrome, file)
        if chrome.file and chrome.file.lower() != file.lower():
            new = _retarget_anchors(new, chrome.file, _tokens(_mask(work[:span[0]] + new + work[span[1]:])) | {f"#{name}" for name in re.findall(r"""<a\b[^>]*\sname\s*=\s*["']?([^\s"'>]+)""", _mask(work), re.IGNORECASE)})
        reason = _skip_reason(work, name, span, new, accepts)
        if reason:
            notes.append(f"skipped the site {name} on {file}: {reason}")
            continue
        stubs = _stubs(work[:span[0]] + new + work[span[1]:], work[span[0]:span[1]], known, referenced, emitted)
        if stubs:
            new += stubs
            notes.append(f"added inert stub(s) after the site {name} on {file} for ids/classes the page's scripts still look up")
        work = work[:span[0]] + new + work[span[1]:]
        swapped.append(name)
    if not swapped:
        return html, notes
    retained = set().union(*(tokens for name, tokens in old_tokens.items() if name not in swapped))
    doomed_own = set().union(*(old_tokens.get(name, set()) for name in swapped)) - outside_all - retained
    tag_free = {name: re.search(rf"<{name}(?=[\s>/])", outside_masked, re.IGNORECASE) is None for name in swapped}

    def doomed(selector: str) -> bool:
        return any(_kind(selector, name, doomed_own, set(), tag_free[name]) == "own" for name in swapped)

    for low, high in reversed(_plain_styles(work)):
        text = work[low:high]
        edits, _ = _prune(_scan(text, 0, len(text)), doomed)
        for start, end, replacement in sorted(edits, reverse=True):
            text = text[:start] + replacement + text[end:]
        work = work[:low] + text + work[high:]
    styles = "\n".join(work[match.start("css"):match.end("css")] for match in _STYLE_RE.finditer(_blank_comments(work)))
    defined = set(re.findall(r"(?<![\w-])(--[\w-]+)\s*:", styles))
    rules = list(dict.fromkeys(rule for name in swapped for rule in getattr(chrome, f"{name}_css")))
    variables = [(name, value) for name, value in chrome.variables if name not in defined]
    declarations = "".join(f"{name}:{value};" for name, value in variables)
    block = (f":root{{{declarations}}}" if variables else "") + "".join(rules)
    insertion = ""
    if block:
        insertion += f'<style data-wra-repair="chrome">{block}</style>'
    new_tokens = set().union(*(_tokens(getattr(chrome, name)) for name in swapped)) & chrome.tokens
    present = [_references(script) for script in _inline_scripts(work)]
    inserted: set[str] = set()
    for script in chrome.scripts:
        refs = _chrome_references(script)
        if refs and refs <= new_tokens and not any(refs & other for other in present):
            insertion += f"<script {MARK}>{script}</script>"
            inserted |= refs
    if "header" in swapped and chrome.toggle and not inserted & chrome.toggle_tokens:
        insertion += f'<script {MARK} data-wra-repair="chrome">{chrome.toggle}</script>'
    if insertion:
        closings = list(re.finditer(r"</body\s*>", _mask(work), re.IGNORECASE))
        point = closings[-1].start() if closings else len(work)
        work = work[:point] + insertion + work[point:]
    notes.insert(0, f"applied the site {' and '.join(swapped)} to {file}")
    return work, notes


def apply_site_chrome(html: str, chrome: SiteChrome, file: str, accepts: Callable[[str], bool]) -> tuple[str, list[str]]:
    """Replace the page's header and footer with the lead page's, part by part; a part that would lose a fact or break a script stays."""
    try:
        return _apply(html, chrome, file, accepts)
    except Exception:
        logger.warning("Could not apply the site chrome to %s; the page is left unchanged", file, exc_info=True)
        return html, []
