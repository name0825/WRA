import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from wra.validator.brief_facts import _EMAIL_RE, _HEADING_RE, _URL_RE, _squash, _url_key

_CODE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_LANDMARK_TAGS = frozenset({"footer", "nav", "header", "aside"})
_NON_REPOSITORY_ROOTS = frozenset({"orgs", "sponsors"})
_PROFILE_WORDS_RE = re.compile(r"프로필|(?<![a-z])profile(?![a-z])")
_REPOSITORY_WORDS_RE = re.compile(r"저장소|레포|(?<![a-z])repo(?:s|sitor(?:y|ies))?(?![a-z])|source code|소스 ?코드")
_HOST_PATTERN = r"(?:github|gitlab|bitbucket|깃허브|깃랩)"
_ARROW_PATTERN = r"(?:\s*(?:[→›»>↗➔➜]|&rarr;|&gt;))?"
_KOREAN_REPOSITORY_LABEL_RE = re.compile(rf"\s*(?:(?P<host>{_HOST_PATTERN})\s*)?(?P<word>저장소|레포지토리|리포지토리|레포|repositories|repository|repos|repo)(?:\s*(?:보기|확인하기|확인|방문하기|방문|바로가기|가기|둘러보기|열기))?{_ARROW_PATTERN}\s*", re.IGNORECASE)
_ENGLISH_REPOSITORY_LABEL_RE = re.compile(rf"\s*(?:view|visit|see|browse|open)\s+(?:(?:my|the)\s+)?(?:(?P<host>{_HOST_PATTERN})\s+)?(?P<word>repository|repo){_ARROW_PATTERN}\s*", re.IGNORECASE)
_DESTINATION_WORDS_RE =re.compile(r"github|gitlab|linkedin|이메일|메일|(?:웹)?사이트(?!\s*(?:메뉴|맵))|블로그|데모|(?<![a-z])(?:e-?mail|mail|blog|demo)(?![a-z])|(?<![a-z])website(?![a-z])(?!\s*(?:menu|map))")
_COPY_WORDS_RE = re.compile(r"복사|(?<![a-z])copy(?![a-z])")
_INTERACTIVE_ATTRIBUTES = frozenset({"onclick", "aria-controls", "aria-expanded", "data-bs-toggle", "data-toggle"})


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, str, str]] = []
        self._heading = ""
        self._heading_parts: list[str] | None = None
        self._link: list | None = None
        self.anchors: list[tuple[str | None, bool, str, str, bool]] = []
        self.nested: list[tuple[str, str]] = []
        self._open: list[list] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        labels = " ".join(attr_dict.get(name) or "" for name in ("aria-label", "title"))
        if tag in _HEADING_TAGS:
            self._heading_parts = []
        elif tag in _LANDMARK_TAGS:
            self._heading = ""
        elif tag == "a" and attr_dict.get("href"):
            self._link = [attr_dict["href"].strip(), self._heading, labels, []]
        if tag == "a":
            if self._open:
                outer = self._open.pop()
                self.nested.append((attr_dict.get("href") or "", outer[0] or ""))
                self.anchors.append((outer[0], outer[1], "".join(outer[3]), outer[2], outer[4]))
            interactive = bool(_INTERACTIVE_ATTRIBUTES.intersection(attr_dict)) or attr_dict.get("role") == "button"
            self._open.append([attr_dict.get("href") if "href" in attr_dict else None, "data-wra-field" in attr_dict, labels, [], interactive])

    def handle_data(self, data: str) -> None:
        if self._heading_parts is not None:
            self._heading_parts.append(data)
        if self._link is not None:
            self._link[3].append(data)
        for anchor in self._open:
            anchor[3].append(data)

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
        if tag == "a" and self._open:
            href, field, labels, parts, interactive = self._open.pop()
            self.anchors.append((href, field, "".join(parts), labels, interactive))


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


def is_account_repositories_url(href: str) -> bool:
    """Whether the URL is a code-host account's repository list (`github.com/name?tab=repositories`)."""
    parsed = urlparse(href)
    segments = [segment for segment in parsed.path.split("/") if segment]
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").removeprefix("www.") in _CODE_HOSTS and len(segments) == 1 and "repositories" in parse_qs(parsed.query).get("tab", [])


def swap_repository_words(text: str, require_host: bool = False) -> str:
    """Name the profile in a label that is nothing but an optional code host, a repository word and a generic action; any other label comes back unchanged."""
    for pattern in (_KOREAN_REPOSITORY_LABEL_RE, _ENGLISH_REPOSITORY_LABEL_RE):
        match = pattern.fullmatch(text)
        if match is not None and not (require_host and not match.group("host")):
            word = match.group("word")
            return text[:match.start("word")] + ("프로필" if not word.isascii() else "Profile" if word[0].isupper() else "profile") + text[match.end("word"):]
    return text


def _label_kind(label: str) -> str | None:
    text = unicodedata.normalize("NFKC", label).lower()
    profile, repository = _PROFILE_WORDS_RE.search(text), _REPOSITORY_WORDS_RE.search(text)
    if profile and not repository:
        return "profile"
    if repository and not profile:
        return "repository"
    return None


def _is_dead_href(href: str | None) -> bool:
    if href is None:
        return False
    target = href.strip().lower()
    return target in ("", "#") or target.startswith("javascript:")


def _shows_destination(label: str) -> bool:
    text = unicodedata.normalize("NFKC", label).lower()
    return bool(_URL_RE.search(text) or _EMAIL_RE.search(text) or _DESTINATION_WORDS_RE.search(text) or _REPOSITORY_WORDS_RE.search(text) or _PROFILE_WORDS_RE.search(text))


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


def find_dead_links(html: str) -> list[str]:
    """Report links that name a destination but have an empty, "#" or javascript: href."""
    parser = _LinkParser()
    parser.feed(html)
    parser.close()

    findings: list[str] = []
    for href, field, text, labels, interactive in parser.anchors:
        if interactive or not _is_dead_href(href) or _COPY_WORDS_RE.search(unicodedata.normalize("NFKC", f"{text} {labels}").lower()):
            continue
        if not (field or _shows_destination(f"{text} {labels}")):
            continue
        shown = " ".join(text.split()) or " ".join(labels.split()) or "data-wra-field"
        findings.append(f'dead link: "{shown}" has href="{(href or "").strip()}" and goes nowhere')
    return list(dict.fromkeys(findings))


def find_nested_links(html: str) -> list[str]:
    """Report links that start inside another link, which browsers cannot render as written."""
    parser = _LinkParser()
    parser.feed(html)
    parser.close()
    return list(dict.fromkeys(f'link nested inside another link: <a href="{inner}"> inside <a href="{outer}">' for inner, outer in parser.nested))
