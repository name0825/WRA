import re
import unicodedata
from dataclasses import dataclass
from html import escape, unescape
from urllib.parse import urlparse

from wra.core.models import FeatureModel, RecordSection
from wra.generator.fixed_trap_repair import mask_raw_text
from wra.validator.brief_facts import _EMAIL_RE, _URL_RE, _URL_TRAILING, _squash, _url_key
from wra.validator.link_targets import _CODE_HOSTS, _COPY_WORDS_RE, _INTERACTIVE_ATTRIBUTES, _REPOSITORY_WORDS_RE, _broken_contact, _destination_kind, _is_dead_href, _label_kind, _shows_destination, swap_repository_words

_ANCHOR_OPEN_RE = re.compile(r"""<a(?=[\s>/])(?:[^>"']|"[^"]*"|'[^']*')*>""", re.IGNORECASE)
_ANCHOR_CLOSE_RE = re.compile(r"</a\s*>", re.IGNORECASE)
_ATTRIBUTE_RE = re.compile(r"""([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")
_HEADING_RE = re.compile(r"<(h[1-6])\b[^>]*>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
_LANDMARK_RE = re.compile(r"<(?:footer|nav|header|aside)(?=[\s>/])", re.IGNORECASE)
_TEMPLATE_RE = re.compile(r"<template\b.*?</template\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]*>")
_OTHER_KIND_RE = re.compile(r"데모|블로그|메일|문서|사이트|(?<![a-z])(?:demo|blog|e-?mail|mail|docs?|documentation|web-?site|site)(?![a-z])")
_EMAIL_WORDS_RE = re.compile(r"이메일|(?<![가-힣])메일|(?<![a-z])(?:e-?mail|mail)(?![a-z])")
_EMAIL_CONTACT_RE = re.compile(r"(?:으로|로|을|를|주소|연락처|연락|문의|보내기|보내|하기|하세요|주세요|해|send|contact|get in touch|me|us|an|a|via|by|[\s→↗()])*")
_GENERIC_LABEL_RE = re.compile(r"(?:(?:github|gitlab|bitbucket|깃허브|깃랩|에서|프로젝트|저장소|레포지토리|리포지토리|레포|소스|코드|보러|보기|확인|방문|바로|둘러|열기|이동|가기|하기|새|창|링크|view|visit|see|browse|open|the|my|on|repositories|repository|repos|repo|project|source|code|link)[\s→↗()]*)*")
_HOST_WORDS_RE = re.compile(r"github|gitlab|bitbucket|깃허브|깃랩")
_HOST_OF_WORD = {"github": "github.com", "깃허브": "github.com", "gitlab": "gitlab.com", "깃랩": "gitlab.com", "bitbucket": "bitbucket.org"}
_WEBSITE_WORDS_RE = re.compile(r"웹사이트|(?<![a-z])website(?![a-z])")
_WEBSITE_FIELD_RE = re.compile(r"(?:웹사이트|홈페이지|website|homepage)(?:\s*(?:주소|url|링크|link))?", re.IGNORECASE)
_ACTION_LABEL_RE = re.compile(r"[\s→›»>↗➔➜()]*(?:(?:방문|보기|바로가기|바로|확인|하기|가기|이동|열기|둘러보기|링크|visit|view|open|my|link|the|on|to)[\s→›»>↗➔➜()]*)*")
_TAG_EVENT_RE = re.compile(r"""<(/?)([a-z][a-z0-9-]*)(?=[\s>/])(?:[^>"']|"[^"]*"|'[^']*')*>""", re.IGNORECASE)
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
_CONTACT_HEADING_RE = re.compile(r"연락|문의|contact")
_IMG_ALT_RE = re.compile(r"""<img\b(?:[^>"']|"[^"]*"|'[^']*')*?\salt\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_NON_TEXT_RE =re.compile(r"(<!--.*?-->|<(?:script|style|template)\b.*?</(?:script|style|template)\s*>|<[^>]*>)", re.IGNORECASE | re.DOTALL)


@dataclass
class _Element:
    name: str
    parent: int
    start: int
    end: int


@dataclass
class _Heading:
    start: int
    end: int
    text: str
    level: int
    parent: int


@dataclass
class _Page:
    masked: str
    elements: list[_Element]
    headings: list[_Heading]
    chains: dict[int, tuple[int, ...]]


@dataclass
class _Anchor:
    start: int
    tag_end: int
    close: int
    attributes: dict[str, tuple[str | None, int, int, bool]]
    text: str
    page: _Page
    chain: tuple[int, ...]
    heading: str = ""
    labels: str = ""


def _mask(html: str) -> str:
    return _TEMPLATE_RE.sub(lambda block: " " * len(block.group(0)), mask_raw_text(html))


def _attributes(html: str, start: int, end: int) -> dict[str, tuple[str | None, int, int, bool]]:
    attributes: dict[str, tuple[str | None, int, int, bool]] = {}
    for match in _ATTRIBUTE_RE.finditer(html, start + 2, end - 1):
        name = match.group(1).lower()
        if name in attributes:
            continue
        for group in (2, 3, 4):
            if match.group(group) is not None:
                attributes[name] = (match.group(group), match.start(group), match.end(group), group != 4)
                break
        else:
            attributes[name] = (None, match.end(), match.end(), False)
    return attributes


def _headings(masked: str) -> list[tuple[int, str]]:
    events = [(match.end(), " ".join(unescape(_TAG_RE.sub("", match.group(2))).split())) for match in _HEADING_RE.finditer(masked)]
    events += [(match.start(), "") for match in _LANDMARK_RE.finditer(masked)]
    return sorted(events, key=lambda event: event[0])


def _page(masked: str) -> _Page:
    page = _Page(masked, [], [], {})
    stack: list[int] = []
    for match in _TAG_EVENT_RE.finditer(masked):
        name = match.group(2).lower()
        if match.group(1):
            for depth in range(len(stack) - 1, -1, -1):
                if page.elements[stack[depth]].name == name:
                    for index in stack[depth:]:
                        page.elements[index].end = match.start()
                    del stack[depth:]
                    break
            continue
        parent = stack[-1] if stack else -1
        if name == "a":
            page.chains[match.start()] = tuple(stack)
        heading = _HEADING_RE.match(masked, match.start())
        if heading is not None:
            page.headings.append(_Heading(match.start(), heading.end(), " ".join(unescape(_TAG_RE.sub("", heading.group(2))).split()), int(name[1]), parent))
        if name in _VOID_TAGS or match.group(0).endswith("/>"):
            continue
        page.elements.append(_Element(name, parent, match.start(), len(masked)))
        stack.append(len(page.elements) - 1)
    return page


def _visible(page: _Page, start: int, end: int) -> str:
    return " ".join(unescape(_TAG_RE.sub("", page.masked[start:end])).split())


def _fragments(page: _Page, start: int, end: int) -> list[str]:
    alts = [match.group(1) or match.group(2) or "" for match in _IMG_ALT_RE.finditer(page.masked, start, end)]
    return [fragment for fragment in (" ".join(unescape(piece).split()) for piece in _TAG_RE.split(page.masked[start:end]) + alts) if fragment]


def _anchors(html: str, masked: str) -> list[_Anchor]:
    opens = list(_ANCHOR_OPEN_RE.finditer(masked))
    closes = [match.start() for match in _ANCHOR_CLOSE_RE.finditer(masked)]
    headings = _headings(masked)
    page = _page(masked)
    anchors: list[_Anchor] = []
    for index, match in enumerate(opens):
        close = next((position for position in closes if position >= match.end()), None)
        if close is None or (index + 1 < len(opens) and opens[index + 1].start() < close):
            continue
        attributes = _attributes(html, match.start(), match.end())
        heading = next((text for position, text in reversed(headings) if position <= match.start()), "")
        labels = " ".join(unescape(attributes[name][0] or "") for name in ("aria-label", "title") if name in attributes)
        anchors.append(_Anchor(match.start(), match.end(), close, attributes, unescape(_TAG_RE.sub("", masked[match.end():close])), page, page.chains.get(match.start(), ()), heading, labels))
    return anchors


def _target_key(target: str) -> str:
    return target.lower() if target.startswith("mailto:") else _url_key(target)


def _targets(value: str | list[str]) -> list[str]:
    found: list[str] = []
    for item in [value] if isinstance(value, str) else value:
        found.extend(url.rstrip(_URL_TRAILING) for url in _URL_RE.findall(item))
        found.extend(f"mailto:{email}" for email in _EMAIL_RE.findall(_URL_RE.sub(" ", item)))
    return found


def _unique(targets: list[str]) -> list[str]:
    return list({_target_key(target): target for target in targets}.values())


def _without(text: str, name: str) -> str:
    return re.sub(r"[\s\-]*".join(re.escape(character) for character in _squash(name)), " ", unicodedata.normalize("NFKC", text).lower())


def _names(text: str, name: str, strict: bool = False) -> bool:
    name = _squash(name)
    if len(name) < 2:
        return False
    text = unicodedata.normalize("NFKC", text).lower()
    kept = [position for position, character in enumerate(text) if not (character.isspace() or character == "-")]
    squashed = "".join(text[position] for position in kept)
    start = squashed.find(name)
    while start >= 0:
        first, last = kept[start], kept[start + len(name) - 1]
        before, after = text[first - 1:first] if first else "", text[last + 1:last + 2]
        joined = strict and ((name[0].isascii() and name[0].isalnum() and before == "-" and text[first - 2:first - 1].isascii() and text[first - 2:first - 1].isalnum()) or (name[-1].isascii() and name[-1].isalnum() and after == "-" and text[last + 2:last + 3].isascii() and text[last + 2:last + 3].isalnum()))
        if not (joined or (name[0].isascii() and name[0].isalnum() and before.isascii() and before.isalnum()) or (name[-1].isascii() and name[-1].isalnum() and after.isascii() and after.isalnum())):
            return True
        start = squashed.find(name, start + 1)
    return False


def _plain(anchor: _Anchor) -> bool:
    return all(name.startswith("data-wra-") or not name.startswith("data-") for name in anchor.attributes) and (anchor.attributes.get("role", ("link",))[0] or "").strip().lower() == "link"


def _is_generic(label: str) -> bool:
    return _GENERIC_LABEL_RE.fullmatch(unicodedata.normalize("NFKC", label).lower().strip()) is not None


def _project_names(sections: list[RecordSection]) -> set[str]:
    return {name for section in sections for record in section.records for field, value in record.fields.items() if any(_destination_kind(target) == "repository" for target in _targets(value)) for name in (section.heading, field) if not _is_generic(name)}


def _host(target: str) -> str:
    return (urlparse(target).hostname or "").removeprefix("www.")


def _action_label(anchor: _Anchor, words: re.Pattern[str]) -> list[str]:
    label = unicodedata.normalize("NFKC", f"{anchor.text} {anchor.labels}").lower()
    return words.findall(label) if _ACTION_LABEL_RE.fullmatch(words.sub(" ", label).strip()) else []


class _Known:
    def __init__(self, features: FeatureModel) -> None:
        self.sections: list[tuple[str, dict[str, list[str]]]] = []
        self.records: dict[str, dict[str, list[str]]] = {}
        every: list[str] = []
        websites: list[str] = []
        sections = features.records or features.link_records
        for section in sections:
            fields: dict[str, list[str]] = {}
            for record in section.records:
                found = {name: _targets(value) for name, value in record.fields.items()}
                self.records[record.id] = found
                for name, targets in found.items():
                    fields.setdefault(name, []).extend(targets)
                    every.extend(targets)
                    if _WEBSITE_FIELD_RE.fullmatch(unicodedata.normalize("NFKC", name).strip()):
                        websites.extend(target for target in targets if target.lower().startswith(("http://", "https://")) and _host(target) not in _CODE_HOSTS)
            self.sections.append((section.heading, fields))
        if features.business is not None:
            every.extend(target for value in (features.business.contact + features.business.email) for target in _targets(value))
        self.every = _unique(every)
        self.websites = _unique(websites)
        self.by_key = {_target_key(target): target for target in self.every}
        self.projects = _project_names(sections)
        self.project_sections = [(heading, fields) for heading, fields in self.sections if not _is_generic(heading) and any(_destination_kind(target) == "repository" for targets in fields.values() for target in targets)]

    def from_text(self, anchor: _Anchor) -> list[str] | None:
        urls = [url.rstrip(_URL_TRAILING) for url in _URL_RE.findall(anchor.text)]
        emails = [f"mailto:{email}" for email in _EMAIL_RE.findall(_URL_RE.sub(" ", anchor.text))]
        if not urls and not emails:
            return None
        keys = [_target_key(target) for target in urls + emails]
        return _unique([self.by_key[key] for key in keys]) if all(key in self.by_key for key in keys) else []

    def from_record(self, anchor: _Anchor) -> list[str]:
        record, name = (anchor.attributes.get(key, (None,))[0] for key in ("data-wra-record", "data-wra-field"))
        return _unique(self.records.get(record or "", {}).get(name or "", []))

    def from_label_section(self, anchor: _Anchor) -> list[str]:
        label = f"{anchor.text} {anchor.labels}"
        named = [(heading, fields) for heading, fields in self.sections if not _is_generic(heading) and _names(label, heading, True)]
        targets = _unique([target for targets in named[0][1].values() for target in targets]) if len(named) == 1 else []
        if _label_kind(label) == "repository":
            return [target for target in targets if _destination_kind(target) == "repository"] if len(named) == 1 and _is_generic(_without(label, named[0][0])) else []
        return [target for target in targets if _destination_kind(target) != "repository"] if _OTHER_KIND_RE.search(unicodedata.normalize("NFKC", label).lower()) else targets

    def from_field(self, anchor: _Anchor) -> list[str]:
        name = anchor.attributes.get("data-wra-field", (None,))[0] or ""
        holders = [(heading, fields[name]) for heading, fields in self.sections if name in fields]
        targets = _unique([target for _, found in holders for target in found])
        if len(targets) != 1:
            return targets
        owners = {heading for heading, found in holders if any(_target_key(target) == _target_key(targets[0]) for target in found)}
        label = f"{anchor.text} {anchor.labels}"
        named = {heading for heading, _ in self.sections if _names(label, heading) or _names(anchor.heading, heading)}
        if named - owners:
            return []
        if _destination_kind(targets[0]) == "repository" and not (any(not _is_generic(heading) and _names(label, heading, True) and _is_generic(_without(label, heading)) for heading in owners) or (_is_generic(label) and any(self._heading_names(anchor.heading, heading) for heading in named))):
            return []
        return targets

    def from_profile_label(self, anchor: _Anchor) -> list[str]:
        if _label_kind(f"{anchor.text} {anchor.labels}") != "profile":
            return []
        return [target for target in self.every if _destination_kind(target) == "profile"]

    def from_email_label(self, anchor: _Anchor) -> list[str]:
        label = unicodedata.normalize("NFKC", f"{anchor.text} {anchor.labels}").lower()
        rest = _EMAIL_WORDS_RE.sub(" ", label)
        if "data-wra-field" in anchor.attributes or rest == label or _EMAIL_CONTACT_RE.fullmatch(rest) is None:
            return []
        return [target for target in self.every if target.startswith("mailto:")]

    def _names_project(self, text: str) -> bool:
        return any(_names(text, project) for project in self.projects)

    def _heading_names(self, text: str, name: str) -> bool:
        """Whether a heading is about `name`, not a longer name that starts with it such as "DMW Web"."""
        if not _names(text, name, True) or any(len(_squash(other)) > len(_squash(name)) and _names(other, name) and _names(text, other) for other, _ in self.sections):
            return False
        pattern = r"[\s\-]*".join(re.escape(character) for character in _squash(name)) + r"\s+[a-z0-9]"
        return re.search(pattern, unicodedata.normalize("NFKC", text).lower()) is None

    def _owns_project(self, anchor: _Anchor) -> bool:
        elements = anchor.page.elements
        chain = {index for index in anchor.chain if elements[index].name not in ("html", "body")}
        for heading in anchor.page.headings:
            owners = {heading.parent}
            if heading.parent >= 0 and elements[heading.parent].name in ("header", "hgroup"):
                owners.add(elements[heading.parent].parent)
            if owners & chain and self._names_project(heading.text):
                return True
        return False

    def _page_level(self, anchor: _Anchor) -> bool:
        names = {anchor.page.elements[index].name for index in anchor.chain}
        return bool(names & {"footer", "header", "nav"}) and "article" not in names and not self._owns_project(anchor)

    def _in_hero(self, anchor: _Anchor) -> bool:
        page = anchor.page
        if any(page.elements[index].name == "article" for index in anchor.chain) or anchor.start > min((heading.start for heading in page.headings if heading.level == 2), default=len(page.masked)):
            return False
        opening = max((heading.start for heading in page.headings if heading.level == 1 and heading.start < anchor.start), default=0)
        return not self._names_project(_visible(page, opening, anchor.start))

    def _in_section(self, anchor: _Anchor, target: str) -> bool:
        page = anchor.page
        heading = next((heading for heading in reversed(page.headings) if heading.level <= 2 and heading.end <= anchor.start), None)
        if heading is None or any(page.elements[index].name == "article" for index in anchor.chain) or self._names_project(_visible(page, heading.end, anchor.start)):
            return False
        if _CONTACT_HEADING_RE.search(unicodedata.normalize("NFKC", heading.text).lower()):
            return True
        return any(_names(heading.text, name, True) and any(_target_key(found) == _target_key(target) for targets in fields.values() for found in targets) for name, fields in self.sections)

    def _in_project_card(self, anchor: _Anchor) -> bool:
        page = anchor.page
        for index in anchor.chain:
            element = page.elements[index]
            if element.name in ("html", "body", "main"):
                continue
            inside = [heading for heading in page.headings if element.start <= heading.start < element.end]
            if all(self._names_project(heading.text) for heading in inside if heading.level <= 2) and any(self._names_project(fragment) for fragment in _fragments(page, element.start, element.end)):
                return True
            if element.name in ("footer", "header", "nav") and (any(self._names_project(fragment) for fragment in _fragments(page, element.start, anchor.start)) or any(heading.level == 1 and self._names_project(heading.text) for heading in inside)):
                return True
        return False

    def _placed(self, anchor: _Anchor, targets: list[str]) -> list[str]:
        if "data-wra-field" in anchor.attributes or "data-wra-record" in anchor.attributes or self._in_project_card(anchor):
            return []
        if self._page_level(anchor) or self._in_hero(anchor):
            return targets
        return [target for target in targets if self._in_section(anchor, target)]

    def from_code_host_label(self, anchor: _Anchor) -> list[str]:
        hosts = {_HOST_OF_WORD[word] for word in _action_label(anchor, _HOST_WORDS_RE)}
        if len(hosts) != 1:
            return []
        return self._placed(anchor, [target for target in self.every if _destination_kind(target) == "profile" and _host(target) in hosts])

    def from_website_label(self, anchor: _Anchor) -> list[str]:
        if not _action_label(anchor, _WEBSITE_WORDS_RE):
            return []
        return self._placed(anchor, self.websites)

    def from_heading_section(self, anchor: _Anchor) -> list[str]:
        name = anchor.attributes.get("data-wra-field", (None,))[0] or ""
        holders = [(heading, fields[name]) for heading, fields in self.sections if name in fields]
        label = f"{anchor.text} {anchor.labels}"
        if not _is_generic(label):
            return []
        named = [targets for heading, targets in holders if self._heading_names(anchor.heading, heading)]
        return _unique(named[0]) if len(holders) > 1 and len(named) == 1 else []

    def _owners(self, anchor: _Anchor) -> set[int]:
        page = anchor.page
        for index in reversed(anchor.chain):
            element = page.elements[index]
            if element.name in ("html", "body", "main"):
                continue
            inside = [heading for heading in page.headings if element.start <= heading.start < element.end]
            owned = [(heading, number) for heading in inside for number, (name, _) in enumerate(self.project_sections) if self._heading_names(heading.text, name)]
            if owned:
                starts = {heading.start for heading, _ in owned}
                level = min(heading.level for heading, _ in owned)
                near = min((heading for heading, _ in owned), key=lambda heading: abs(heading.start - anchor.start))
                if any(heading.start not in starts and heading.level <= level and (heading.start > near.start if near.start < anchor.start else heading.start < near.start) for heading in inside):
                    return set()
                return {number for _, number in owned}
        return set()

    def from_project_card(self, anchor: _Anchor) -> list[str]:
        label = f"{anchor.text} {anchor.labels}"
        owners = self._owners(anchor)
        if not _is_generic(label) or _label_kind(label) != "repository" or len(owners) != 1:
            return []
        fields = self.project_sections[next(iter(owners))][1]
        name = anchor.attributes.get("data-wra-field", (None,))[0]
        found = [target for targets in fields.values() for target in targets] if name is None else fields.get(name, [])
        return _unique([target for target in found if _destination_kind(target) == "repository"])

    def resolve(self, anchor: _Anchor) -> str | None:
        found = self.from_text(anchor)
        if found is not None:
            return found[0] if len(found) == 1 else None
        recorded = "data-wra-record" in anchor.attributes
        for rule in [self.from_record, self.from_label_section] + ([] if recorded else [self.from_field]) + [self.from_profile_label, self.from_email_label, self.from_code_host_label, self.from_website_label] + ([] if recorded else [self.from_heading_section, self.from_project_card]):
            found = rule(anchor)
            if len(found) == 1:
                return found[0]
        return None


def _apply(html: str, edits: list[tuple[int, int, str]]) -> str:
    for start, end, text in sorted(edits, reverse=True):
        html = html[:start] + text + html[end:]
    return html


def repair_dead_links(html: str, features: FeatureModel) -> tuple[str, list[str]]:
    """Give a link that goes nowhere the one URL or email the brief gives for it.

    Only a page built from brief records is touched; a redesigned page keeps
    its source links. The target comes from the link's own visible URL or
    email, its `data-wra-record` field, the record section its label names, its
    `data-wra-field`, its profile label, its email label, a bare code-host
    label such as "GitHub 방문하기", a bare "Website" label, the heading it sits
    under or, for a bare repository label, the one project whose heading is
    in the nearest container holding any project heading, in that order, and
    only when that rule leaves exactly one candidate.
    The two bare labels are repaired only in a page-level footer, header or
    nav, in the hero before the first h2, or in a section whose h1 or h2 names
    the record section holding the target or is a contact heading, and never
    for a link carrying `data-wra-field` or `data-wra-record` or one in a
    project's card. Anything else stays as written.
    """
    if not (features.records or features.link_records):
        return html, []
    known = _Known(features)
    edits: list[tuple[int, int, str]] = []
    notes: list[str] = []
    for anchor in _anchors(html, _mask(html)):
        href = anchor.attributes.get("href")
        if href is None or href[0] is None:
            continue
        label = f"{anchor.text} {anchor.labels}"
        broken = _broken_contact(unescape(href[0]))
        if broken and broken[1]:
            target = f"{broken[0]}:{broken[1]}{broken[2]}"
        else:
            if not (broken or _is_dead_href(unescape(href[0]))) or _INTERACTIVE_ATTRIBUTES.intersection(anchor.attributes) or not _plain(anchor):
                continue
            if _COPY_WORDS_RE.search(label.lower()) or not ("data-wra-field" in anchor.attributes or _shows_destination(label)):
                continue
            target = known.resolve(anchor)
            if target is None or (broken and not target.lower().startswith(f"{broken[0].lower()}:")):
                continue
        edits.append((href[1], href[2], escape(target) if href[3] else f'"{escape(target)}"'))
        notes.append(f'"{" ".join(label.split())}" -> {target}')
    return _apply(html, edits), notes


def repair_profile_labels(html: str, features: FeatureModel) -> tuple[str, list[str]]:
    """Name the profile on a link to a code-host profile whose whole label is a bare "repository" call to action.

    Any label that says more, such as one naming a project, is left alone.
    """
    if not (features.records or features.link_records):
        return html, []
    projects = _project_names(features.records or features.link_records)
    edits: list[tuple[int, int, str]] = []
    notes: list[str] = []
    for anchor in _anchors(html, _mask(html)):
        href = anchor.attributes.get("href")
        label = f"{anchor.text} {anchor.labels}"
        if any(_names(label, project) or _names(anchor.heading, project) for project in projects):
            continue
        text = " ".join(anchor.text.split())
        if href is None or not _plain(anchor) or _destination_kind(unescape(href[0] or "").strip()) != "profile" or _label_kind(label) != "repository" or (text and swap_repository_words(text) == text):
            continue
        swapped = "".join(part if _NON_TEXT_RE.fullmatch(part) else swap_repository_words(part) for part in _NON_TEXT_RE.split(html[anchor.tag_end:anchor.close]))
        attributes = [(start, end, swap_repository_words(value)) for name in ("aria-label", "title") if (value := anchor.attributes.get(name, (None,))[0]) for start, end in [anchor.attributes[name][1:3]]]
        new_label = unescape(_TAG_RE.sub("", _mask(swapped))) + " " + " ".join(unescape(value) for _, _, value in attributes)
        if _REPOSITORY_WORDS_RE.search(unicodedata.normalize("NFKC", new_label).lower()):
            continue
        edits += attributes + [(anchor.tag_end, anchor.close, swapped)]
        notes.append(f'"{" ".join(label.split())}" -> "{" ".join(new_label.split())}"')
    return _apply(html, edits), notes
