import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from wra.validator.brief_facts import _HEADING_RE, _URL_RE, _squash, _url_key

_CODE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_LANDMARK_TAGS = frozenset({"footer", "nav", "header", "aside"})
_NON_REPOSITORY_ROOTS = frozenset({"orgs", "sponsors"})
_PROFILE_WORDS_RE = re.compile(r"프로필|(?<![a-z])profile(?![a-z])")
_REPOSITORY_WORDS_RE = re.compile(r"저장소|레포|(?<![a-z])repo(?:s|sitor(?:y|ies))?(?![a-z])|source code|소스 ?코드")


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, str, str]] = []
        self._heading = ""
        self._heading_parts: list[str] | None = None
        self._link: list | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        if tag in _HEADING_TAGS:
            self._heading_parts = []
        elif tag in _LANDMARK_TAGS:
            self._heading = ""
        elif tag == "a" and attr_dict.get("href"):
            labels = " ".join(attr_dict.get(name) or "" for name in ("aria-label", "title"))
            self._link = [attr_dict["href"].strip(), self._heading, labels, []]

    def handle_data(self, data: str) -> None:
        if self._heading_parts is not None:
            self._heading_parts.append(data)
        if self._link is not None:
            self._link[3].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in _HEADING_TAGS and self._heading_parts is not None:
            self._heading = " ".join("".join(self._heading_parts).split())
            self._heading_parts = None
            if self._link is not None:
                self._link[1] = self._heading
        elif tag == "a" and self._link is not None:
            href, heading, labels, parts = self._link
            self.links.append((href, heading, "".join(parts), labels))
            self._link = None


def _destination_kind(href: str) -> str | None:
    parsed = urlparse(href)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").removeprefix("www.") not in _CODE_HOSTS:
        return None
    segments = [segment for segment in parsed.path.split("/") if segment]
    if segments and segments[0].lower() in _NON_REPOSITORY_ROOTS:
        return None
    if len(segments) == 1 and "repositories" in parse_qs(parsed.query).get("tab", []):
        return "repository"
    return "profile" if len(segments) == 1 else "repository"


def _label_kind(label: str) -> str | None:
    text = unicodedata.normalize("NFKC", label).lower()
    profile, repository = _PROFILE_WORDS_RE.search(text), _REPOSITORY_WORDS_RE.search(text)
    if profile and not repository:
        return "profile"
    if repository and not profile:
        return "repository"
    return None


def _brief_item_sections(brief: str) -> dict[str, str]:
    owners: dict[str, set[str]] = {}
    levels: dict[str, int] = {}
    section, level = "", 0
    for line in brief.splitlines():
        heading = _HEADING_RE.match(line)
        if heading is not None:
            level, section = len(heading.group(1)), heading.group(2)
            continue
        for url in _URL_RE.findall(line):
            key = _url_key(url)
            owners.setdefault(key, set()).add(section)
            levels[key] = level
    return {key: next(iter(sections)) for key, sections in owners.items() if len(sections) == 1 and levels[key] >= 3}


def _same_name(left: str, right: str) -> bool:
    left, right = _squash(left), _squash(right)
    return bool(left) and bool(right) and (left in right or right in left)


def find_mislabeled_links(html: str, brief: str = "") -> list[str]:
    """Report links whose visible label names a different kind of destination than the URL they open."""
    parser = _LinkParser()
    parser.feed(html)
    sections = _brief_item_sections(brief) if brief else {}

    findings: list[str] = []
    for href, heading, text, attributes in parser.links:
        kind = _destination_kind(href)
        wanted = _label_kind(f"{text} {attributes}")
        if kind is not None and wanted is not None and kind != wanted:
            shown = " ".join(text.split()) or " ".join(attributes.split())
            findings.append(f'link label does not match its destination: "{shown}" links to {href} (a {kind} URL)')
            continue
        own = sections.get(_url_key(href))
        if own is None or _same_name(heading, own):
            continue
        if any(other != own and _same_name(heading, other) for other in sections.values()):
            findings.append(f'link sits under "{heading}" but points to {href}, which the brief gives for "{own}"')
    return list(dict.fromkeys(findings))
