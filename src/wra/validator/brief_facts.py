import re
import unicodedata
from dataclasses import dataclass
from html import escape, unescape
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import quote, unquote

from wra.validator.dates import date_keys, find_dropped_dates
from wra.validator.tokens import _VISIBLE_TEXT_SKIP_TAGS, extract_visible_text

MISSING_BRIEF_FACT_PREFIX = "brief fact missing from page"

_MAX_FINDINGS = 12
_MAX_ENTRY_LINES = 6
_MAX_SOURCE_CHARS = 400
_ENTRY_RE = re.compile(r"^(\s*)-\s+\S")
_FACT_FINDING_RE = re.compile(rf"^{re.escape(MISSING_BRIEF_FACT_PREFIX)}: (date|url|item) (.+?)(?: \(missing under \"(.+)\"\))?$")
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
_PAREN_RE = re.compile(r"\(([^()]{3,40})\)")
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:시간|분|일|주|개월|년)$")
_PERIOD_MEMBERS = frozenset({"일간", "주간", "월간", "연간", "매일", "매주", "매월", "매년", "주당", "월당", "일일"})
_PERIOD_WORDS = "주당|매주|주간|하루|매일|매월|월간|월당"
_RUN_BREAK = "\ue000"
_TRANSLITERATIONS = {
    "docker": "도커", "python": "파이썬", "websocket": "웹소켓", "react": "리액트", "node": "노드", "java": "자바",
    "javascript": "자바스크립트", "typescript": "타입스크립트", "linux": "리눅스", "windows": "윈도우", "github": "깃허브",
    "kubernetes": "쿠버네티스", "redis": "레디스", "playwright": "플레이라이트", "vite": "비트",
}
_REMAINING_RE = re.compile(r"([가-힣A-Za-z0-9]+)까지\s*남은\s*(?:시간|기간|일수)")
_RESET_WORDS = ("리셋", "초기화", "재설정", "reset")
_DATE_IN_VALUE_RE = re.compile(r"(?<![\d.])(20\d{2})\s*(?:[.\-/]|년)\s*(\d{1,2})(?:\s*(?:[.\-/]|월)\s*(\d{1,2})(?!\d))?(?!\d)")
_LABEL_WINDOW = 60
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
_LABEL_CHUNK_MAX = 40
_LONG_MEMBER_SHARE = 0.5
_REGION_ATTRIBUTES = ("alt", "title", "aria-label", "href")
_STOPWORDS = frozenset({
    "and", "the", "using", "use", "with", "for", "of", "to", "in", "on", "an", "or", "is", "are", "by", "from", "as", "at", "be",
})
_PROSE_KEYS = frozenset({"summary", "points", "body", "note", "description", "소개", "설명", "요약", "내용", "특징", "주요기능", "자기소개"})
_ANCHOR_KEYS = ("title", "name", "label", "text", "value")
_UNLABELLED_KEYS = _PROSE_KEYS | frozenset(_ANCHOR_KEYS) | {"paper", "project", "publication", "thesis", "award", "book", "talk", "이름", "제목", "논문", "프로젝트", "프로젝트명", "발표", "수상", "저서", "책"}
_SCHEMA_KEY_RE = re.compile(r"[a-z0-9_-]+")
_PREDICATE_RE = re.compile(r"(?:니다[.!?]*|(?<=[아어여해예에세네지군래데])요[.!?]*|죠[.!?]*|다[.!?]+)$")
_SHORT_FACT_CHARS = 30
_SHORT_FACT_WORDS = 6
_IDENTIFIER_KEYS = frozenset(
    {
        "title", "name", "label", "value", "role", "company", "position", "school", "organization", "org", "institution", "degree", "major",
        "author", "authors", "venue", "location", "address", "phone", "email", "tel", "date", "period",
        "paper", "papers", "project", "projects", "publication", "publications", "thesis", "award", "awards", "book", "talk", "논문", "프로젝트", "발표", "수상", "저서", "책",
        "이름", "제목", "회사", "직책", "직위", "학교", "학과", "전공", "학위", "소속", "기관", "저자", "주소", "연락처", "이메일", "전화", "기간", "날짜",
    }
)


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
    for label, value, _ in _list_entries(brief):
        if label:
            items.append(label)
        items.append(value)
    return items


def _list_entries(brief: str) -> list[tuple[str, str, str]]:
    items: list[tuple[str, str, str]] = []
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
                items.extend(("", member.strip(), member.strip()) for member in flow.group(1).split(",") if member.strip())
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
        raw = item
        fact_label = ""
        labelled = _LABEL_RE.match(item)
        if labelled:
            label = item.split(":", 1)[0].strip()
            if label.lower() in _INVISIBLE_KEYS:
                continue
            if len(_squash(label)) >= _FACT_LABEL_MIN_LENGTH and re.search("[가-힣]", label) and not re.search("[A-Za-z]", label):
                fact_label = label
            item = labelled.group(1)
        items.append((fact_label, item, raw))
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
        if member.endswith(("다", "요", ".")):
            return [item]
    long_flags = [_is_long_member(member, _tokens(member)) for member in members]
    if any(long_flags) and len(members) < 3 and all(long_flags):
        return [item]
    return members


def _stem(token: str) -> str:
    return token[:2] if re.fullmatch(r"[가-힣]{3,}", token) else token


def _is_long_member(member: str, tokens: list[str]) -> bool:
    return len(member) > 40 or len(tokens) > 4


def _token_on_page(token: str, page: str, words: str | None = None) -> bool:
    if words is not None and token.isascii() and len(token) <= 3:
        return re.search(rf"(?<![a-z0-9]){re.escape(token.lower())}(?![a-z0-9])", words) is not None
    needle = _squash(token)
    if re.fullmatch(r"[가-힣]+", token) and len(needle) >= 3:
        needle = needle[:-1]
    return needle in page


def _transliterated_on_page(token: str, page: str) -> bool:
    hangul = _TRANSLITERATIONS.get(token.lower())
    if hangul is None:
        return False
    for other in _TRANSLITERATIONS.values():
        if other != hangul and hangul in other:
            page = page.replace(other, "")
    return hangul in page


def _merged_rate(quantities: list[str], text: str, brief_squashed: str) -> bool:
    for quantity in quantities:
        pattern = rf"(?:{_PERIOD_WORDS}) ?" + r" ?".join(re.escape(part) for part in quantity.lower().split())
        for found in re.finditer(pattern, text):
            if _squash(found.group(0)) not in brief_squashed:
                return True
    return False


def _quantity_enumeration_findings(item: str, page: str, text: str, brief_squashed: str) -> list[str]:
    findings = []
    for match in _PAREN_RE.finditer(item):
        inner = match.group(1).strip()
        members = [member.strip() for member in re.split(r"[·/,]", inner)]
        if len(members) < 2 or any(not member or len(member) > 12 for member in members):
            continue
        if not all(_DURATION_RE.match(member) or member in _PERIOD_MEMBERS for member in members):
            continue
        quantities = [member for member in members if _DURATION_RE.match(member)]
        if not quantities:
            continue
        merged = _merged_rate(quantities, text, brief_squashed)
        if merged or any(_squash(member) not in page for member in members):
            findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: item {inner}")
    return findings


def _remaining_time_findings(item: str, page: str, words: str) -> list[str]:
    findings = []
    for match in _REMAINING_RE.finditer(item):
        subject = match.group(1)
        same = _RESET_WORDS if subject.lower() in _RESET_WORDS else (subject,)
        if not any(_token_on_page(word, page, words) for word in same):
            findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: item {match.group(0)}")
    return findings


def _dated_entry_findings(label: str, value: str, raw: str, text: str) -> list[str]:
    needles = []
    for index, token in enumerate(_tokens(label)):
        squashed = _squash(token)
        if re.fullmatch(r"[가-힣]+", token) and len(squashed) >= 3:
            if index == 0 and len(squashed) >= 5:
                needles.append(squashed[:3])
            squashed = squashed[:-1]
        needles.append(squashed)
    if not label or not needles:
        return []
    squashed_text, positions = [], []
    for index, char in enumerate(text):
        if not re.match(r"[\s\-]", char):
            squashed_text.append(char)
            positions.append(index)
    squashed_text = "".join(squashed_text)
    for date in _DATE_IN_VALUE_RE.finditer(value):
        year, month, day = date.group(1), int(date.group(2)), date.group(3)
        pattern = rf"(?<!\d){year}\s*[.\-/년]\s*0?{month}(?!\d)"
        if day:
            pattern += rf"\s*[.\-/월]\s*0?{int(day)}(?!\d)"
        spans = [occurrence.span() for occurrence in re.finditer(pattern, text)]
        if not spans:
            continue
        labelled = False
        for start, end in spans:
            first = next((i for i, position in enumerate(positions) if position >= start), len(positions))
            last = next((i for i, position in enumerate(positions) if position >= end), len(positions))
            window = squashed_text[max(0, first - _LABEL_WINDOW): last + _LABEL_WINDOW]
            if any(needle in window for needle in needles):
                labelled = True
                break
        if not labelled:
            return [f"{MISSING_BRIEF_FACT_PREFIX}: item {raw}"]
    return []


@dataclass(eq=False)
class _Element:
    tag: str
    start: int
    end: int = 0


@dataclass(eq=False)
class _Heading:
    level: int
    element: _Element
    ancestors: list[_Element]


class _RegionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.headings: list[_Heading] = []
        self._stack: list[_Element] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VISIBLE_TEXT_SKIP_TAGS:
            self._skip += 1
            return
        attributes = dict(attrs)
        if tag not in _VOID_TAGS:
            self._stack.append(_Element(tag, len(self.chunks)))
        if not self._skip:
            self.chunks.extend(attributes[name] for name in _REGION_ATTRIBUTES if attributes.get(name))
        if re.fullmatch("h[1-6]", tag):
            self.headings.append(_Heading(int(tag[1]), self._stack[-1], list(self._stack)))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in _VISIBLE_TEXT_SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if any(element.tag == tag for element in self._stack):
            while True:
                element = self._stack.pop()
                element.end = len(self.chunks)
                if element.tag == tag:
                    break

    def close(self) -> None:
        super().close()
        while self._stack:
            self._stack.pop().end = len(self.chunks)


def _title_pattern(title: str) -> re.Pattern[str]:
    parts = re.findall(r"[^\s\-_]+", unicodedata.normalize("NFKC", title).lower())
    return re.compile(r"(?<![a-z0-9가-힣])" + r"[\s\-_]*".join(map(re.escape, parts)) + r"(?![a-z0-9])")


def _title_evidence(html: str, titles: list[str]) -> dict[str, list[str]]:
    parser = _RegionParser()
    parser.feed(html)
    parser.close()
    patterns = {title: _title_pattern(title) for title in titles}
    headings: list[tuple[_Heading, set[str]]] = []
    for heading in parser.headings:
        text = unicodedata.normalize("NFKC", " ".join(parser.chunks[heading.element.start:heading.element.end])).lower()
        headings.append((heading, {title for title, pattern in patterns.items() if pattern.search(text)}))
    evidence: dict[str, list[str]] = {}
    for title in titles:
        if not any(title in named for _, named in headings):
            continue
        own_boxes = [
            (heading.level, next(candidate for candidate in heading.ancestors if not any(candidate.start <= other.element.start < candidate.end and others and title not in others and other.level <= heading.level for other, others in headings)))
            for heading, named in headings
            if title in named
        ]
        hidden: set[int] = set()
        for heading, named in headings:
            if not named or title in named:
                continue
            if any(heading.level > level and box.start <= heading.element.start < box.end for level, box in own_boxes):
                continue
            box = next((candidate for candidate in heading.ancestors if not any(candidate.start <= other.element.start < candidate.end and (title in others or not others <= named or (not others and other.level < heading.level)) for other, others in headings)), heading.element)
            hidden.update(range(box.start, box.end))
        if hidden:
            evidence[title] = [chunk for position, chunk in enumerate(parser.chunks) if position not in hidden]
    return evidence


def _item_records(brief: str) -> list[tuple[str, str]]:
    headings = list(_HEADING_RE.finditer(brief))
    parent, parent_title = "", ""
    groups: dict[str, list[tuple[str, str]]] = {}
    for index, heading in enumerate(headings):
        level = len(heading.group(1))
        if level < 3:
            parent, parent_title = str(heading.start()), heading.group(2)
            continue
        if level > 3 or not parent or _is_directive(parent_title):
            continue
        end = next((other.start() for other in headings[index + 1:] if len(other.group(1)) <= 3), len(brief))
        body = brief[heading.end():end]
        if _URL_RE.search(body) or any((item := _LIST_ITEM_RE.match(line)) and _LABEL_RE.match(item.group(1)) for line in body.splitlines()):
            groups.setdefault(parent, []).append((heading.group(2).strip(), body))
    records = [record for group in groups.values() if len(group) > 1 for record in group]
    names = [_squash(title) for title, _ in records]
    return [record for record in records if names.count(_squash(record[0])) == 1]


def _misplaced_members(html: str, brief: str) -> list[tuple[str, str]]:
    records = _item_records(brief)
    evidence = _title_evidence(html, [title for title, _ in records])
    misplaced: list[tuple[str, str]] = []
    for title, body in records:
        if title not in evidence:
            continue
        chunks = evidence[title]
        text = " ".join(chunks)
        page = _squash(text)
        words = unicodedata.normalize("NFKC", text).lower()
        labels = _squash(" ".join(chunk for chunk in chunks if len(" ".join(chunk.split())) <= _LABEL_CHUNK_MAX))
        values = [value for _, value, _ in _list_entries(f"### {title}\n{body}")]
        prose = _squash(" ".join(value for value in values if len(_list_members(value)) == 1))
        missing: list[str] = []
        total = 0
        for value in values:
            members = _list_members(value)
            for member in members:
                tokens = _tokens(member)
                if not tokens:
                    continue
                total += 1
                shared = [token for token in tokens if len(members) > 1 and re.fullmatch("[가-힣]{2}", token) and _token_on_page(token, prose)]
                own = [token for token in tokens if token not in shared]
                if not own:
                    own, shared = tokens, []
                latin = [token for token in own if len(token) >= 3 and token[0].isascii()]
                if len(members) > 1 and latin and not _is_long_member(member, tokens):
                    own = latin
                if not (any(_token_on_page(token, page, words) or _transliterated_on_page(token, page) for token in own) or any(_token_on_page(token, labels) for token in shared)):
                    missing.append(member)
        if len(missing) * 2 <= total:
            misplaced.extend((title, member) for member in missing)
    return misplaced


def _is_label_key(key: str) -> bool:
    """Whether the key is wording the brief author chose for readers rather than a schema name."""
    return _squash(key) not in _UNLABELLED_KEYS and not _SCHEMA_KEY_RE.fullmatch(key)


def _bare(text: str) -> str:
    return re.sub(r"[\W_]+", "", _squash(text))


def _is_labelled_fact(label: str, value: str) -> bool:
    text = value.strip()
    if label.strip().casefold() in _IDENTIFIER_KEYS or not _is_label_key(label) or re.search(r"\d", label) or not _bare(text) or re.search(r"(?<!\d),|,(?!\d)|、", text):
        return False
    if _URL_RE.search(text) or _EMAIL_RE.search(text) or _PHONE_RE.search(text) or date_keys(text):
        return False
    return len(_squash(text)) <= _SHORT_FACT_CHARS and len(text.split()) < _SHORT_FACT_WORDS and not text.endswith((".", "!", "?")) and not _PREDICATE_RE.search(text)


class _LoneInlineParser(HTMLParser):
    """The texts of inline elements whose parent has no text of its own."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.texts: set[str] = set()
        self._open: list[tuple[str, list[str], list[str], list[str]]] = [("", [], [], [])]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _VOID_TAGS:
            self._open.append((tag, [], [], []))

    def handle_data(self, data: str) -> None:
        tag, text, direct, _ = self._open[-1]
        if tag not in _VISIBLE_TEXT_SKIP_TAGS:
            text.append(data)
            if _bare(data):
                direct.append(data)

    def handle_endtag(self, tag: str) -> None:
        index = next((index for index in range(len(self._open) - 1, 0, -1) if self._open[index][0] == tag), 0)
        while index and len(self._open) > index:
            self._pop()

    def close(self) -> None:
        super().close()
        while len(self._open) > 1:
            self._pop()
        if not self._open[0][2]:
            self.texts.update(self._open[0][3])

    def _pop(self) -> None:
        tag, text, direct, inline = self._open.pop()
        if not direct:
            self.texts.update(inline)
        self._open[-1][1].extend(text)
        if tag in _INLINE_TAGS:
            self._open[-1][3].append(_bare("".join(text)))


def _bounded(target: str) -> re.Pattern[str]:
    """The bare target as it may be spaced or punctuated on the page, without taking digits out of a longer number."""
    pattern = r"[\W_]*".join(map(re.escape, target))
    return re.compile((r"(?<!\d)(?<!\d[.,])" if target[:1].isdigit() else "") + pattern + (r"(?![.,]?\d)" if target[-1:].isdigit() else ""))


def _shown_standalone(html: str, label: str, value: str) -> bool:
    """Whether the page shows the value; one holding a number must also stand outside running sentences, or beside its label."""
    name, target = _bare(label), _bare(value)
    blocks = _blocks(html)
    bare = [_bare(block) for block in blocks]
    folded = [unicodedata.normalize("NFKC", block).lower() for block in blocks]
    found = _bounded(target)
    beside = re.compile(r"[\W_]*".join(map(re.escape, name)) + r"(?:[\W_]*[^\W_]){0,4}?[\W_]*" + found.pattern)
    numeric = re.search(r"\d", value)
    standalone = [
        text if not numeric or beside.search(text) or not (block.endswith((".", "!", "?")) or _PREDICATE_RE.search(block)) else ""
        for block, text in zip(blocks, folded)
    ]
    words = [word for word in map(_bare, value.split()) if word]
    only_words = re.compile(f"(?:{'|'.join(map(re.escape, words))})+")
    if target in bare or any(found.search(text) for text in standalone) or any(
        len(words) > 1 and first and second and (only_words.fullmatch(_bare(first)) or only_words.fullmatch(_bare(second)))
        and all(_bounded(word).search(first) or _bounded(word).search(second) for word in words)
        for first, second in zip(standalone, standalone[1:])
    ):
        return True
    if any(first and second and first + second == target for first, second in zip(bare, bare[1:])):
        return True
    if any(before == name and found.search(after) for before, after in zip(bare, folded[1:])):
        return True
    if any(found.match(re.sub(r"^[\W_]+", "", text[colon.end():])) for text in folded for colon in re.finditer(r"[:：]", text)):
        return True
    parser = _LoneInlineParser()
    parser.feed(html)
    parser.close()
    return target in parser.texts


def find_dropped_brief_facts(html: str, brief: str, limit: int = _MAX_FINDINGS) -> list[str]:
    """Dates, URLs and list items the brief states that the page no longer carries.

    A list item counts as dropped only when none of its key words (Latin
    identifiers, Hangul words) is on the page, so a reworded item is tolerated.
    Phones and emails belong to `find_missing_business_facts`.
    A member of a brief item that is on the page only inside the blocks of
    other items is reported last, naming the item it is missing under.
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
    visible = unicodedata.normalize("NFKC", extract_visible_text(html)).lower()
    runs = re.sub(rf"[^\S{_RUN_BREAK}]+", " ", unicodedata.normalize("NFKC", extract_visible_text(html, _RUN_BREAK)).lower())
    brief_squashed = _squash(brief)
    seen_items: set[str] = set()
    for label, value, raw in _list_entries(brief):
        extra = _quantity_enumeration_findings(value, page, runs, brief_squashed) + _remaining_time_findings(value, page, words)
        if label:
            extra += _dated_entry_findings(label, value, raw, visible)
        for finding in extra:
            key = _squash(finding)
            if key not in seen_items:
                seen_items.add(key)
                findings.append(finding)
        for item in ([label] if label else []) + [value]:
            members = _list_members(item)
            for member in members:
                tokens = _tokens(member)
                if not tokens:
                    continue
                key = _squash(member)
                if key in seen_items:
                    continue
                seen_items.add(key)
                transliterate = False
                if len(members) > 1 and _is_long_member(member, tokens):
                    distinct = list({_squash(token): token for token in tokens}.values())
                    present = sum(_token_on_page(_stem(token), page, words) or _transliterated_on_page(token, page) for token in distinct)
                    if present < len(distinct) * _LONG_MEMBER_SHARE:
                        findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: item {member.strip()}")
                    continue
                if len(members) > 1:
                    latin = [token for token in tokens if len(token) >= 3 and re.match("[A-Za-z]", token)]
                    if latin and any(re.match("[가-힣]", token) for token in tokens):
                        tokens, transliterate = latin, True
                if not any(_token_on_page(token, page, words) or (transliterate and _transliterated_on_page(token, page)) for token in tokens):
                    findings.append(f"{MISSING_BRIEF_FACT_PREFIX}: item {member.strip()}")

    for _, _, raw in _list_entries(brief):
        labelled = _LABEL_RE.match(raw)
        if not labelled:
            continue
        label, value = raw.split(":", 1)[0].strip(), labelled.group(1).strip()
        finding = f"{MISSING_BRIEF_FACT_PREFIX}: item {value}"
        if label.lower() not in _INVISIBLE_KEYS and finding not in findings and _is_labelled_fact(label, value) and not _shown_standalone(html, label, value):
            findings.append(finding)

    reported = set(findings)
    for title, member in _misplaced_members(html, brief):
        if f"{MISSING_BRIEF_FACT_PREFIX}: item {member.strip()}" not in reported:
            findings.append(f'{MISSING_BRIEF_FACT_PREFIX}: item {member.strip()} (missing under "{title}")')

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


_INLINE_TAGS = frozenset({"a", "abbr", "b", "code", "em", "font", "i", "mark", "small", "span", "strong", "sub", "sup", "u"})
_INLINE_TAG_RE = re.compile(rf"</?(?:{'|'.join(sorted(_INLINE_TAGS))})(?![\w-])[^<>]*>", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?。])\s+")
_ROLE_NOUNS = ("개발자", "엔지니어", "디자이너", "기획자", "연구원", "분석가")
_FIELD_NOUNS = dict(zip(_ROLE_NOUNS, ("개발", "엔지니어링", "디자인", "기획", "연구", "분석")))
_WISH_RE = re.compile(r"목표|지망|꿈|희망|준비|성장|되고|되기|되려|되겠|학생|예비|지향|배우|배워|향해")
_SUBJECT_RE = re.compile(r"([가-힣A-Za-z0-9]+?)(께서는|께서|은|는|이|가)(?=[\s,])")
_VERB_ENDINGS = ("하는", "되는", "있는", "없는", "만드는", "다루는", "배우는", "즐기는")
_GROUP_RE = re.compile(r"모두|대상|사용자|팀원")
_COMMON_ACRONYMS = frozenset("AI API AR AWS CD CI CLI CMS CRM CSS CV DB DNS ERP ETL GCP GPU HTML HTTP IDE IOT IT JSON JWT LLM ML NLP OCR ORM OS QA RAG REST SDK SEO SQL SSH SSL TCP UI URL UX VPN VR XML".split())
_NAME_VALUE_RE = re.compile(r"(?:이름|성명)\s*[:：]\s*([가-힣A-Za-z]+)")
_ACRONYM_RE = re.compile(r"[A-Z]{2,6}")
_PURSUIT_RE = re.compile(r"싶|겠|될|다짐|포부|미래|앞으로|키우|키워|쌓|익히|익혀|공부|학습|발전|갖추|거듭|나아(?:갈|가(?![\s,]))")
_OTHER_AIM_RE = re.compile("".join(f"(?<!{word})" for word in ("것", "기", *_ROLE_NOUNS)) + r"[을를]\s*목표(?:로)?")
_ASPIRE_RE = re.compile(r"고자|려고|시작(?=합니다|하는|하려|할)|첫발|첫걸음|내딛|나아갈|익[힙힐]|갖춰야")
_OTHER_PERSON_RE = re.compile(r"선배|동료|멘토|선생|교수")
_THANKS_RE = re.compile(r"주신\s*(?:선배|동료|멘토|선생|교수|분)|(?<!함)께\s*감사")
_AIM_WORDING_RE = re.compile(r"고자|려고")
_ROLE_NAMES = dict(zip(_ROLE_NOUNS, ("개발자|엔지니어|developer|engineer", "엔지니어|개발자|engineer|developer", "디자이너|designer", "기획자|planner|product manager", "연구원|researcher", "분석가|analyst")))
_AIM_LABEL_RE = re.compile(r"^\W*(?:(?:진로|커리어|최종|나의)\s*)?(?:목표|진로|희망\s*(?:직무|직업|직군|분야)|지망\s*(?:직무|직군|분야)|장래\s*희망|꿈|(?:career\s*)?(?:goal|objective))(?![가-힣A-Za-z])", re.IGNORECASE)


def _blocks(html: str) -> list[str]:
    blocks = extract_visible_text(_INLINE_TAG_RE.sub("", re.sub(r"<br\s*/?>", " ", html)), "\x00").split("\x00")
    return [text for text in (" ".join(block.split()) for block in blocks) if text]


def _sentences(html: str) -> list[str]:
    return [sentence for block in _blocks(html) for sentence in _SENTENCE_END_RE.split(block) if sentence]


def _predicate(sentence: str, role: str, name: str) -> re.Match[str] | None:
    named = rf"|\s+{re.escape(name)}\s*(?:입니다|이에요|예요)" if name else ""
    return re.search(rf"{role}(?:입니다|이에요|예요|이다|이며|다(?![가-힣]){named})", sentence)


def _states_role(sentence: str, role: str, name: str) -> bool:
    match = _predicate(sentence, role, name)
    if match is None or _WISH_RE.search(sentence) or _GROUP_RE.search(sentence):
        return False
    return _about_self(sentence[:match.start()], name)


def _about_self(before: str, name: str) -> bool:
    selves = {"저", "나", "내", "제", "본인", name, name[1:]}
    return not re.search("[:：]", before) and all(stem in selves or (particle in ("은", "는") and (stem + particle).endswith(_VERB_ENDINGS)) for stem, particle in _SUBJECT_RE.findall(before))


def _wishes(sentence: str, role: str) -> bool:
    if re.search(rf"{role}로[서써]", sentence):
        sentence = _OTHER_AIM_RE.sub("", sentence)
    return bool(_WISH_RE.search(sentence) or _PURSUIT_RE.search(sentence))


def _acts_as_role(sentence: str, role: str, name: str) -> bool:
    match = re.search(rf"{role}로[서써](?!의)", sentence)
    if match is None or _GROUP_RE.search(sentence) or _wishes(sentence, role) or _ASPIRE_RE.search(sentence) or _OTHER_PERSON_RE.search(sentence[:match.start()]) or _THANKS_RE.search(sentence, match.end()):
        return False
    return _about_self(sentence[:match.start()], name)


def _goal_roles(brief: str) -> list[tuple[str, str]]:
    """Roles the brief gives only as a goal, each with the line that says so."""
    lines = [re.sub(r"[*_`]", "", line).strip().lstrip("-# ") for line in brief.splitlines()]
    goals: list[tuple[str, str]] = []
    for role in _ROLE_NOUNS:
        aim = re.compile(rf"{role}(?:를|을)?\s*(?:목표|지망|꿈)|{role}(?:가|이)?\s*되|^(?:진로\s*목표|목표|희망\s*(?:직무|직업|직군|분야)|장래\s*희망|꿈)\s*[:：]\s*(?:[가-힣A-Za-z\-]+\s+){{0,2}}{role}$")
        goal = next((line for line in lines if aim.search(line)), None)
        if goal is not None and not any(role in aim.sub("", line) for line in lines):
            goals.append((role, goal))
    return goals


def find_overstated_role(html: str, brief: str) -> list[str]:
    """Sentences stating as present fact a role the brief gives only as a goal."""
    match = _NAME_VALUE_RE.search(brief)
    name = match.group(1) if match else ""
    findings: list[str] = []
    for role, goal in _goal_roles(brief):
        findings += [f'overstated role: "{sentence}" states {role} as a present fact, but the brief gives it only as a goal; restore the brief\'s wording: "{goal}"' for sentence in _sentences(html) if _states_role(sentence, role, name) or _acts_as_role(sentence, role, name)]
    return list(dict.fromkeys(findings))[:_MAX_FINDINGS]


def find_unstated_goal(html: str, brief: str) -> list[str]:
    """A Korean page that nowhere says the brief's goal role is a goal."""
    goals = _goal_roles(brief)
    if not goals:
        return []
    blocks = _blocks(html)
    text = " ".join(blocks)
    hangul = len(re.findall(r"[가-힣]", text))
    if not hangul or hangul < 0.2 * (hangul + len(re.findall(r"[A-Za-z]", text))):
        return []
    for role, _ in goals:
        if re.search(rf"{_FIELD_NOUNS[role]}(?:\s*(?:분야|직무|직군)[을를]?|[을를])\s*(?:목표|지망|희망)", text):
            return []
        names = f"(?:{_ROLE_NAMES[role]})"
        named = re.compile(names, re.IGNORECASE)
        if any(named.search(sentence) and (_wishes(sentence, names) or _AIM_WORDING_RE.search(sentence) or re.search(rf"{names}[을를]?\s*향한", sentence, re.IGNORECASE)) for block in blocks for sentence in _SENTENCE_END_RE.split(block)):
            return []
        if any(_AIM_LABEL_RE.match(block) and named.search(" ".join(blocks[index:index + 2])) for index, block in enumerate(blocks)):
            return []
    role, goal = goals[0]
    return [f'unstated goal: the page never says that becoming a {role} is the goal; state it as an aim, in the brief\'s wording: "{goal}"']


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[-‐-―]", " ", re.sub(r"[*_`~]", "", text)).split()).lower()


def _made_of(words: list[str], members: set[str]) -> bool:
    return not words or any(" ".join(words[:end]) in members and _made_of(words[end:], members) for end in range(1, len(words) + 1))


def _first_chunks(parser: _RegionParser, mentions: re.Pattern[str]) -> set[int]:
    covered: set[int] = set()
    for heading in parser.headings:
        if mentions.search(" ".join(parser.chunks[heading.element.start:heading.element.end])):
            later = [other.element.start for other in parser.headings if other.element.start >= heading.element.end]
            covered.update(range(heading.element.start, min([heading.element.end + 3] + later)))
    return covered


def find_invented_expansions(html: str, brief: str) -> list[str]:
    """Spelled-out forms of a brief heading's acronym, labelling it, that the brief never gives."""
    parser = _RegionParser()
    parser.feed(html)
    parser.close()
    chunks = [" ".join(chunk.split()) for chunk in parser.chunks]
    given = _plain(brief)
    members = {_plain(re.sub(r"\(.*?\)", "", part)) for line in brief.splitlines() for part in re.split(r"[,/·|]", re.split(r"[:：]", line)[-1])}
    findings: list[str] = []
    for acronym in dict.fromkeys(title for _, title in _HEADING_RE.findall(brief) if _ACRONYM_RE.fullmatch(title)):
        if acronym in _COMMON_ACRONYMS:
            continue
        words = r"[ \-]".join(f"{letter}[a-z][A-Za-z]*" for letter in acronym)
        pattern = re.compile(rf"(?<![A-Za-z])(?=({words})(?![A-Za-z]))")
        mentions = re.compile(rf"(?<![A-Za-z]){acronym}(?![A-Za-z])")
        first = _first_chunks(parser, mentions) if len(acronym) > 2 else set()
        for index, chunk in enumerate(chunks):
            for phrase in pattern.findall(chunk):
                if _plain(phrase) in given or _made_of(_plain(phrase).split(), members):
                    continue
                parenthesised = re.search(rf"(?<![A-Za-z]){acronym}\s*\(\s*{phrase}\s*\)|(?<![A-Za-z]){phrase}\s*\(\s*{acronym}\s*\)", chunk)
                if parenthesised or (index in first and re.fullmatch(rf"(?:{acronym}\s*[:\-–—|]\s*)?{phrase}", chunk)):
                    findings.append(f'invented expansion: "{phrase}" spells out {acronym}, which the brief does not do; remove the expansion and write only "{acronym}"')
    return list(dict.fromkeys(findings))[:_MAX_FINDINGS]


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


def _item_lines(lines: list[str], title: str) -> range:
    start = next((index for index, line in enumerate(lines) if (heading := _HEADING_RE.match(line)) and len(heading.group(1)) == 3 and heading.group(2) == title), None)
    if start is None:
        return range(0)
    end = next((index for index in range(start + 1, len(lines)) if (heading := _HEADING_RE.match(lines[index])) and len(heading.group(1)) <= 3), len(lines))
    return range(start + 1, end)


def _labelled_value(line: str) -> str:
    item = _LIST_ITEM_RE.match(line)
    labelled = _LABEL_RE.match(item.group(1)) if item else None
    return labelled.group(1).strip() if labelled else ""


def brief_fact_sections(brief: str, findings: list[str]) -> list[str]:
    """The heading each dropped brief fact sits under, or an empty string where it has none."""
    lines = brief.splitlines()
    normalised = [_SPACED_DATE_RE.sub(r"\1.\2", line) for line in lines]
    sections: list[str] = []
    for finding in findings:
        match = _FACT_FINDING_RE.match(finding)
        section = ""
        if match is not None and match.group(3):
            section = match.group(3)
        elif match is not None:
            fact = match.group(2).strip()
            for index in sorted(range(len(lines)), key=lambda index: _labelled_value(lines[index]) != fact):
                if fact in lines[index] or fact in normalised[index]:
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
        scope = range(len(lines))
        if match.group(3):
            fact_entry["section"] = match.group(3)
            scope = _item_lines(lines, match.group(3))
        boundary = None
        if match.group(1) == "item" and fact.isascii() and len(fact) <= 3:
            boundary = re.compile(rf"(?<![a-z0-9]){re.escape(fact.lower())}(?![a-z0-9])")
        for index in sorted(scope, key=lambda index: _labelled_value(lines[index]) != fact):
            line = lines[index]
            if boundary is not None:
                found = boundary.search(line.lower()) is not None
            else:
                found = fact in line or fact in normalised[index]
            if found:
                fact_entry["source_line"] = " | ".join(_entry_lines(lines, index))[:_MAX_SOURCE_CHARS]
                break
        located.append(fact_entry)
    return located
