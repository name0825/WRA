import re
import unicodedata
from dataclasses import dataclass
from html import escape, unescape

from wra.core.models import FeatureModel
from wra.generator.fixed_trap_repair import mask_raw_text
from wra.validator.brief_facts import _EMAIL_RE, _URL_RE, _URL_TRAILING, _squash, _url_key
from wra.validator.link_targets import _COPY_WORDS_RE, _INTERACTIVE_ATTRIBUTES, _REPOSITORY_WORDS_RE, _destination_kind, _is_dead_href, _label_kind, _shows_destination, swap_repository_words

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
_NON_TEXT_RE = re.compile(r"(<!--.*?-->|<(?:script|style|template)\b.*?</(?:script|style|template)\s*>|<[^>]*>)", re.IGNORECASE | re.DOTALL)


@dataclass
class _Anchor:
    start: int
    tag_end: int
    close: int
    attributes: dict[str, tuple[str | None, int, int, bool]]
    text: str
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


def _anchors(html: str, masked: str) -> list[_Anchor]:
    opens = list(_ANCHOR_OPEN_RE.finditer(masked))
    closes = [match.start() for match in _ANCHOR_CLOSE_RE.finditer(masked)]
    headings = _headings(masked)
    anchors: list[_Anchor] = []
    for index, match in enumerate(opens):
        close = next((position for position in closes if position >= match.end()), None)
        if close is None or (index + 1 < len(opens) and opens[index + 1].start() < close):
            continue
        attributes = _attributes(html, match.start(), match.end())
        heading = next((text for position, text in reversed(headings) if position <= match.start()), "")
        labels = " ".join(unescape(attributes[name][0] or "") for name in ("aria-label", "title") if name in attributes)
        anchors.append(_Anchor(match.start(), match.end(), close, attributes, unescape(_TAG_RE.sub("", masked[match.end():close])), heading, labels))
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


def _names(text: str, name: str) -> bool:
    text, name = _squash(text), _squash(name)
    if len(name) < 2:
        return False
    start = text.find(name)
    while start >= 0:
        before, after = text[start - 1:start], text[start + len(name):start + len(name) + 1]
        if not ((name[0].isascii() and name[0].isalnum() and before.isascii() and before.isalnum()) or (name[-1].isascii() and name[-1].isalnum() and after.isascii() and after.isalnum())):
            return True
        start = text.find(name, start + 1)
    return False


def _plain(anchor: _Anchor) -> bool:
    return all(name.startswith("data-wra-") or not name.startswith("data-") for name in anchor.attributes) and (anchor.attributes.get("role", ("link",))[0] or "").strip().lower() == "link"


def _is_generic(label: str) -> bool:
    return _GENERIC_LABEL_RE.fullmatch(unicodedata.normalize("NFKC", label).lower().strip()) is not None


class _Known:
    def __init__(self, features: FeatureModel) -> None:
        self.sections: list[tuple[str, dict[str, list[str]]]] = []
        self.records: dict[str, dict[str, list[str]]] = {}
        every: list[str] = []
        for section in features.records:
            fields: dict[str, list[str]] = {}
            for record in section.records:
                found = {name: _targets(value) for name, value in record.fields.items()}
                self.records[record.id] = found
                for name, targets in found.items():
                    fields.setdefault(name, []).extend(targets)
                    every.extend(targets)
            self.sections.append((section.heading, fields))
        if features.business is not None:
            every.extend(target for value in (features.business.contact + features.business.email) for target in _targets(value))
        self.every = _unique(every)
        self.by_key = {_target_key(target): target for target in self.every}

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
        named = [fields for heading, fields in self.sections if not _is_generic(heading) and _names(label, heading)]
        targets = _unique([target for targets in named[0].values() for target in targets]) if len(named) == 1 else []
        if _label_kind(label) == "repository":
            return [target for target in targets if _destination_kind(target) == "repository"]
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
        if _destination_kind(targets[0]) == "repository" and not (any(not _is_generic(heading) and _names(label, heading) for heading in owners) or (named and _is_generic(label))):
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

    def from_heading_section(self, anchor: _Anchor) -> list[str]:
        name = anchor.attributes.get("data-wra-field", (None,))[0] or ""
        holders = [(heading, fields[name]) for heading, fields in self.sections if name in fields]
        label = f"{anchor.text} {anchor.labels}"
        if not _is_generic(label):
            return []
        named = [targets for heading, targets in holders if _names(anchor.heading, heading)]
        return _unique(named[0]) if len(holders) > 1 and len(named) == 1 else []

    def resolve(self, anchor: _Anchor) -> str | None:
        found = self.from_text(anchor)
        if found is not None:
            return found[0] if len(found) == 1 else None
        recorded = "data-wra-record" in anchor.attributes
        for rule in [self.from_record, self.from_label_section] + ([] if recorded else [self.from_field]) + [self.from_profile_label, self.from_email_label] + ([] if recorded else [self.from_heading_section]):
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
    `data-wra-field`, its profile label, its email label or the heading it sits
    under, in that order, and only when that rule leaves exactly one candidate. Anything
    else stays as written.
    """
    if not features.records:
        return html, []
    known = _Known(features)
    edits: list[tuple[int, int, str]] = []
    notes: list[str] = []
    for anchor in _anchors(html, _mask(html)):
        href = anchor.attributes.get("href")
        if href is None or href[0] is None or not _is_dead_href(unescape(href[0])) or _INTERACTIVE_ATTRIBUTES.intersection(anchor.attributes) or not _plain(anchor):
            continue
        label = f"{anchor.text} {anchor.labels}"
        if _COPY_WORDS_RE.search(label.lower()) or not ("data-wra-field" in anchor.attributes or _shows_destination(label)):
            continue
        target = known.resolve(anchor)
        if target is None:
            continue
        edits.append((href[1], href[2], escape(target) if href[3] else f'"{escape(target)}"'))
        notes.append(f'"{" ".join(label.split())}" -> {target}')
    return _apply(html, edits), notes


def repair_profile_labels(html: str, features: FeatureModel) -> tuple[str, list[str]]:
    """Name the profile on a link to a code-host profile whose whole label is a bare "repository" call to action.

    Any label that says more, such as one naming a project, is left alone.
    """
    if not features.records:
        return html, []
    projects = {name for section in features.records for record in section.records for field, value in record.fields.items() if any(_destination_kind(target) == "repository" for target in _targets(value)) for name in (section.heading, field) if not _is_generic(name)}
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
