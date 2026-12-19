import re
import unicodedata
from html import escape, unescape
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import quote, unquote

from wra.validator.dates import find_dropped_dates
from wra.validator.tokens import extract_visible_text

MISSING_BRIEF_FACT_PREFIX = "brief fact missing from page"

_MAX_FINDINGS = 12
_MAX_ENTRY_LINES = 6
_MAX_SOURCE_CHARS = 400
_ENTRY_RE = re.compile(r"^(\s*)-\s+\S")
_FACT_FINDING_RE = re.compile(rf"^{re.escape(MISSING_BRIEF_FACT_PREFIX)}: (date|url|item) (.+)$")
_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#@$&+,;=%!()]+", re.IGNORECASE)
_URL_TRAILING = ".,;:!*)"
_ATTR_RE = re.compile(r"""\b(?:alt|title|aria-label|href)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_URL_PARTS_RE = re.compile(r"^https?://(?:www\.)?([^/?#]*)([^?#]*)(?:\?([^#]*))?(?:#(.*))?$", re.IGNORECASE | re.DOTALL)
_LINK_ATTR_RE = re.compile(r"""(?<![\w-])(?:href|src)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)
_ABSOLUTE_RE = re.compile(r"(?:https?:)?//", re.IGNORECASE)
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:(?!\d+(?:[/?#]|$))")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{6,}\d")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d{1,3}[.)])\s+(.+?)\s*$")
_FLOW_LIST_RE = re.compile(r":\s*\[([^\[\]\n]*)\]\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_KEY_RE = re.compile(r"^\s*([A-Za-z_][\w-]*):(?:\s|$)")
_DIRECTIVE_KEYS = frozenset({"nav", "tone", "mood", "layout", "must", "avoid", "palette", "typography", "style", "rules", "constraints"})
_DIRECTIVE_HEADING_WORDS = ("디자인", "design", "스타일", "style", "분위기", "요구", "지침", "규칙", "제약")
_SPACED_DATE_RE = re.compile(r"(?<![\d.])(20\d{2})\.\s+(\d{1,2})(?!\d)(?!\.\s*\d)\.?")
_NAME_ITEM_RE = re.compile(r"^\s*-\s+name:\s")
_LABEL_RE = re.compile(r"^[^:\[\]]{1,24}:\s+(.+)$")
_INVISIBLE_KEYS = ("id", "href", "url", "src", "link", "github", "label")
_FACT_LABEL_MIN_LENGTH = 8
_TOKEN_RE = re.compile(r"[가-힣]{2,}|[A-Za-z][A-Za-z0-9+#.\-]*")
_DATE_SPELLING_RE = re.compile(r"'([^']+)' is in the source")
_STOPWORDS = frozenset({
    "and", "the", "using", "use", "with", "for", "of", "to", "in", "on", "an", "or", "is", "are", "by", "from", "as", "at", "be",
})


def _squash(text: str) -> str:
    return re.sub(r"[\s\-]+", "", unicodedata.normalize("NFKC", text).lower())


def _url_keys(url: str) -> list[str]:
    match = _URL_PARTS_RE.match(unescape(url.strip().rstrip(_URL_TRAILING)))
    if not match:
        return []

    def normalize(component: str) -> str:
        def normalize_escape(escape: re.Match[str]) -> str:
            decoded = unquote(escape[0])
            return decoded if decoded.isascii() and (decoded.isalnum() or decoded in "-._~") else escape[0].upper()
        escaped = re.sub(r"%[a-f0-9]{2}", normalize_escape, component, flags=re.I)
        return quote(escaped, safe=":/?@!$&'()*+,;=-._~%[]")

    base = normalize(match[1]).lower() + normalize(match[2]).rstrip("/")
    query, fragment = (normalize(value or "") for value in match.group(3, 4))
    keys = [base]
    if query:
        keys.append(f"{base}?{query}")
    if fragment:
        keys.append(f"{base}#{fragment}")
        if query:
            keys.append(f"{base}?{query}#{fragment}")
    return keys


def _url_key(url: str) -> str:
    keys = _url_keys(url)
    return keys[-1] if keys else ""


class _UrlIndex(NamedTuple):
    absolute: frozenset[str]
    text: frozenset[str]
    broken: frozenset[str]

    def has(self, url: str) -> bool:
        key = _url_key(url)
        return bool(key) and (key in self.absolute or (key in self.text and key not in self.broken))


class _LiveHrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in ("a", "area"):
            return
        href = dict(attrs).get("href")
        if href and self._depth == 0:
            self.hrefs.append(href.strip())
        if tag == "a":
            self._depth = 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._depth = max(0, self._depth - 1)


def _live_hrefs(html: str) -> list[str]:
    parser = _LiveHrefParser()
    parser.feed(html)
    parser.close()
    return parser.hrefs


def _url_index(html: str, live_links_only: bool = False) -> _UrlIndex:
    absolute: set[str] = set()
    broken: set[str] = set()
    values = _live_hrefs(html) if live_links_only else [unescape(first or second or third).strip() for first, second, third in _LINK_ATTR_RE.findall(html)]
    for value in values:
        if _ABSOLUTE_RE.match(value):
            absolute.update(_url_keys("https:" + value if value.startswith("//") else value))
        elif re.match(r"[A-Za-z0-9]", value) and not _SCHEME_RE.match(value):
            broken.update(_url_keys("https://" + value))
    text: set[str] = set()
    if not live_links_only:
        for url in _URL_RE.findall(extract_visible_text(html)):
            text.update(_url_keys(url))
    return _UrlIndex(frozenset(absolute), frozenset(text), frozenset(broken))


def _attribute_text(html: str) -> str:
    return " ".join(unquote(unescape(first or second)) for first, second in _ATTR_RE.findall(html))


def _is_directive(context: str) -> bool:
    lowered = context.lower()
    return lowered in _DIRECTIVE_KEYS or any(word in lowered for word in _DIRECTIVE_HEADING_WORDS)


def _is_group_label(lines: list[str], index: int) -> bool:
    line = lines[index]
    if not _NAME_ITEM_RE.match(line):
        return False
    column = len(line) - len(line.lstrip(" -"))
    for sibling in lines[index + 1:]:
        if not sibling.strip():
            continue
        indent = len(sibling) - len(sibling.lstrip(" "))
        if indent < column:
            return False
        if indent == column and re.match(r"items:(?:\s|$)", sibling.strip()):
            return True
    return False


def _list_items(brief: str) -> list[str]:
    items: list[str] = []
    levels = [len(match.group(1)) for match in _HEADING_RE.finditer(brief)]
    has_sections = any(level >= 2 for level in levels)
    context, level = "", 0
    lines = brief.splitlines()
    for index, line in enumerate(lines):
        heading = _HEADING_RE.match(line)
        if heading:
            level, context = len(heading.group(1)), heading.group(2).strip()
            continue
        flow = _FLOW_LIST_RE.search(line)
        if flow:
            key = line.split(":", 1)[0].strip().lower()
            if not _is_directive(key) and not _is_directive(context) and not (has_sections and level < 2):
                items.extend(member.strip() for member in flow.group(1).split(",") if member.strip())
            continue
        match = _LIST_ITEM_RE.match(line)
        if not match:
            key = _KEY_RE.match(line)
            if key:
                context = key.group(1)
            continue
        if _is_directive(context) or (has_sections and level < 2) or _is_group_label(lines, index):
            continue
        item = match.group(1)
        labelled = _LABEL_RE.match(item)
        if labelled:
            label = item.split(":", 1)[0].strip()
            if label.lower() in _INVISIBLE_KEYS:
                continue
            if len(_squash(label)) >= _FACT_LABEL_MIN_LENGTH and re.search("[가-힣]", label) and not re.search("[A-Za-z]", label):
                items.append(label)
            item = labelled.group(1)
        items.append(item)
    return items


def _tokens(item: str) -> list[str]:
    stripped = _PHONE_RE.sub(" ", _EMAIL_RE.sub(" ", _URL_RE.sub(" ", item)))
    tokens = []
    for raw in _TOKEN_RE.findall(stripped):
        token = raw.rstrip(".-")
        if len(token) >= 2 and token.lower() not in _STOPWORDS:
            tokens.append(token)
    return tokens


def _list_members(item: str) -> list[str]:
    members = [member.strip() for member in re.split(r"(?<!\d)[,、]|[,、](?!\d)", item)]
    members = [member for member in members if member]
    if len(members) < 2 or members[:-1] and any(member.endswith(("고", "며", "서", "여")) for member in members[:-1]):
        return [item]
    for member in members:
        if len(member) > 40 or len(_tokens(member)) > 4 or member.endswith(("다", "요", ".")):
            return [item]
    return members


def _token_on_page(token: str, page: str, words: str | None = None) -> bool:
    if words is not None and token.isascii() and len(token) <= 3:
        return re.search(rf"(?<![a-z0-9]){re.escape(token.lower())}(?![a-z0-9])", words) is not None
    needle = _squash(token)
    if re.fullmatch(r"[가-힣]+", token) and len(needle) >= 3:
        needle = needle[:-1]
    return needle in page


def find_dropped_brief_facts(html: str, brief: str, limit: int = _MAX_FINDINGS) -> list[str]:
    """Dates, URLs and list items the brief states that the page no longer carries.

    A list item counts as dropped only when none of its key words (Latin
    identifiers, Hangul words) is on the page, so a reworded item is tolerated.
    Phones and emails belong to `find_missing_business_facts`.
    """
    if not brief or not brief.strip():
        return []
    findings: list[str] = []

    page_html = _SPACED_DATE_RE.sub(r"\1.\2", html)
    brief_html = "<p>" + escape(_SPACED_DATE_RE.sub(r"\1.\2", brief)) + "</p>"
    for finding in find_dropped_dates(page_html, brief_html, check_pairs=False):
        spelling = _DATE_SPELLING_RE.search(finding)
        findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: date {spelling.group(1) if spelling else finding}")

    page_links = _url_index(html, live_links_only=True)
    seen_urls: set[str] = set()
    for url in _URL_RE.findall(brief):
        key = _url_key(url)
        if key in seen_urls:
            continue
        seen_urls.add(key)
        if not page_links.has(url):
            findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: url {url.rstrip(_URL_TRAILING)}")

    page_text = extract_visible_text(html) + " " + _attribute_text(html)
    page = _squash(page_text)
    words = unicodedata.normalize("NFKC", page_text).lower()
    seen_items: set[str] = set()
    for item in _list_items(brief):
        for member in _list_members(item):
            tokens = _tokens(member)
            if not tokens:
                continue
            key = _squash(member)
            if key in seen_items:
                continue
            seen_items.add(key)
            if not any(_token_on_page(token, page, words) for token in tokens):
                findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: item {member.strip()}")

    return findings[:limit]


_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9-]|:[^\s/]*/)")


class _MailtoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.addresses: dict[str, str] = {}
        self._template_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "template":
            self._template_depth += 1
        href = dict(attrs).get("href")
        if tag in ("a", "area") and href and not self._template_depth and href.strip().lower().startswith("mailto:"):
            self.addresses.update({address.lower(): address for address in _ADDRESS_RE.findall(unquote(href.strip()[7:].partition("?")[0]))})

    def handle_endtag(self, tag: str) -> None:
        if tag == "template":
            self._template_depth = max(0, self._template_depth - 1)


def find_invented_emails(html: str, brief: str) -> list[str]:
    """Email addresses the page shows or links with `mailto:` that the brief never gives."""
    if not brief or not brief.strip():
        return []
    given = {address.lower(): address for address in _ADDRESS_RE.findall(unquote(unescape(brief)))}
    parser = _MailtoParser()
    parser.feed(html)
    parser.close()
    found = dict(parser.addresses)
    found.update({address.lower(): address for address in _ADDRESS_RE.findall(extract_visible_text(html))})
    own = ", ".join(given.values()) or "none"
    return [f'invented email: "{address}" is not in the brief; the brief\'s own email address(es): {own}' for key, address in found.items() if key not in given]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _entry_lines(lines: list[str], index: int) -> list[str]:
    start = index
    if not _ENTRY_RE.match(lines[index]):
        for back in range(index - 1, max(index - 4, -1), -1):
            entry = _ENTRY_RE.match(lines[back])
            if entry and len(entry.group(1)) < _indent(lines[index]):
                start = back
                break
            if not lines[back].strip() or _indent(lines[back]) < _indent(lines[index]):
                break
    entry = _ENTRY_RE.match(lines[start])
    if entry is None:
        return [lines[index].strip()]
    end = start + 1
    while end < len(lines) and end - start < _MAX_ENTRY_LINES and lines[end].strip() and _indent(lines[end]) > len(entry.group(1)):
        end += 1
    return [line.strip() for line in lines[start:end]]


def brief_fact_sections(brief: str, findings: list[str]) -> list[str]:
    """The heading each dropped brief fact sits under, or an empty string where it has none."""
    lines = brief.splitlines()
    normalised = [_SPACED_DATE_RE.sub(r"\1.\2", line) for line in lines]
    sections: list[str] = []
    for finding in findings:
        match = _FACT_FINDING_RE.match(finding)
        section = ""
        if match is not None:
            fact = match.group(2).strip()
            for index, line in enumerate(lines):
                if fact in line or fact in normalised[index]:
                    for back in range(index, -1, -1):
                        heading = _HEADING_RE.match(lines[back])
                        if heading is not None:
                            section = heading.group(2)
                            break
                    break
        sections.append(section)
    return sections


def locate_brief_facts(brief: str, findings: list[str]) -> list[dict]:
    """Each dropped brief fact with the brief entry that states it, so the entry can be restored whole."""
    lines = brief.splitlines()
    normalised = [_SPACED_DATE_RE.sub(r"\1.\2", line) for line in lines]
    located: list[dict] = []
    for finding in findings:
        match = _FACT_FINDING_RE.match(finding)
        if match is None:
            continue
        fact = match.group(2).strip()
        fact_entry = {"fact": fact}
        if match.group(1) == "url":
            fact_entry["restore_as"] = f'<a href="{fact}">'
        boundary = None
        if match.group(1) == "item" and fact.isascii() and len(fact) <= 3:
            boundary = re.compile(rf"(?<![a-z0-9]){re.escape(fact.lower())}(?![a-z0-9])")
        for index, line in enumerate(lines):
            if boundary is not None:
                found = boundary.search(line.lower()) is not None
            else:
                found = fact in line or fact in normalised[index]
            if found:
                fact_entry["source_line"] = " | ".join(_entry_lines(lines, index))[:_MAX_SOURCE_CHARS]
                break
        located.append(fact_entry)
    return located
