import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from wra.validator.brief_facts import _EMAIL_RE, _HEADING_RE, _URL_RE, _squash, _url_key

_CODE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_LANDMARK_TAGS = frozenset({"footer", "nav", "header", "aside"})
_PAGE_TAGS = frozenset({"html", "body", "main"})
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
_NON_REPOSITORY_ROOTS = frozenset({"orgs", "sponsors"})
_PROFILE_WORDS_RE = re.compile(r"프로필|(?<![a-z])profile(?![a-z])")
_REPOSITORY_WORDS_RE = re.compile(r"저장소|레포|(?<![a-z])repo(?:s|sitor(?:y|ies))?(?![a-z])|source code|소스 ?코드")
_HOST_PATTERN = r"(?:github|gitlab|bitbucket|깃허브|깃랩)"
_ARROW_PATTERN = r"(?:\s*(?:[→›»>↗➔➜]|&rarr;|&gt;))?"
_KOREAN_REPOSITORY_LABEL_RE = re.compile(rf"\s*(?:(?P<host>{_HOST_PATTERN})\s*)?(?P<word>저장소|레포지토리|리포지토리|레포|repositories|repository|repos|repo)(?:\s*(?:보기|확인하기|확인|방문하기|방문|바로가기|가기|둘러보기|열기))?{_ARROW_PATTERN}\s*", re.IGNORECASE)
_ENGLISH_REPOSITORY_LABEL_RE = re.compile(rf"\s*(?:view|visit|see|browse|open)\s+(?:(?:my|the)\s+)?(?:(?P<host>{_HOST_PATTERN})\s+)?(?P<word>repository|repo){_ARROW_PATTERN}\s*", re.IGNORECASE)
_DESTINATION_WORDS_RE =re.compile(r"github|gitlab|linkedin|이메일|메일|(?:웹)?사이트(?!\s*(?:메뉴|맵))|블로그|데모|(?<![a-z])(?:e-?mail|mail|blog|demo)(?![a-z])|(?<![a-z])website(?![a-z])(?!\s*(?:menu|map))")
_COPY_WORDS_RE = re.compile(r"복사|(?<![a-z])copy(?![a-z])")
_CONTACT_HREF_RE = re.compile(r"\s*(?P<scheme>mailto|tel):\s*(?P<target>[^?]*?)\s*(?P<query>\?.*?)?\s*", re.IGNORECASE | re.DOTALL)
_PHONE_HREF_RE = re.compile(r"[0-9\s().+-]+")
_INTERACTIVE_ATTRIBUTES = frozenset({"onclick", "aria-controls", "aria-expanded", "data-bs-toggle", "data-toggle"})
_POLICY_LABEL_RE = re.compile(r"개인\s*정보\s*(?:(?:처리|취급|보호)\s*)?(?:방침|정책)?|(?:(?:서비스\s*)?이용\s*)?약관|privacy(?: policy| notice)?|terms(?: (?:of|and|&) (?:service|use|conditions))?|legal(?: notice)?|cookie policy")
_PROJECT_LABEL_RE = re.compile(rf"(?:.+?\s*)?프로젝트 (?:보기|바로가기){_ARROW_PATTERN}|(?:view|see) (?:(?:the|my|all) )?projects?{_ARROW_PATTERN}")


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, str, str]] = []
        self._heading = ""
        self._heading_parts: list[str] | None = None
        self._link: list | None = None
        self.anchors: list[tuple[str | None, bool, str, str, bool, dict[str, str | None], list[dict[str, str | None]]]] = []
        self.nested: list[tuple[str, str]] = []
        self._open: list[list] = []
        self._elements: list[tuple[str, dict[str, str | None], list[str]]] = []
        self.scopes: list[list[tuple[list[str], int]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        labels = " ".join(attr_dict.get(name) or "" for name in ("aria-label", "title"))
        if tag in _HEADING_TAGS:
            self._heading_parts = []
        elif tag in _LANDMARK_TAGS:
            self._heading = ""
        elif tag == "a" and attr_dict.get("href"):
            self._link = [attr_dict["href"].strip(), self._heading, labels, [], []]
        if tag == "a":
            if self._open:
                outer = self._open.pop()
                self.nested.append((attr_dict.get("href") or "", outer[0] or ""))
                self.anchors.append((outer[0], outer[1], "".join(outer[3]), outer[2], outer[4], outer[5], outer[6]))
            interactive = bool(_INTERACTIVE_ATTRIBUTES.intersection(attr_dict)) or attr_dict.get("role") == "button"
            self._open.append([attr_dict.get("href") if "href" in attr_dict else None, "data-wra-field" in attr_dict, labels, [], interactive, attr_dict, [attributes for _, attributes, _ in self._elements]])
        if tag not in _VOID_TAGS:
            self._elements.append((tag, attr_dict, []))
            if tag == "a" and attr_dict.get("href") and self._link is not None:
                scope = []
                for name, _, headings in reversed(self._elements):
                    if name not in _PAGE_TAGS:
                        scope.append((headings, len(headings)))
                    if name in _LANDMARK_TAGS:
                        break
                self._link[4] = scope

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
            if self._heading:
                for _, _, headings in self._elements:
                    headings.append(self._heading)
        elif tag == "a" and self._link is not None:
            href, heading, labels, parts, scope = self._link
            self.links.append((href, heading, "".join(parts), labels))
            self.scopes.append(scope)
            self._link = None
        if tag == "a" and self._open:
            href, field, labels, parts, interactive, attributes, ancestors = self._open.pop()
            self.anchors.append((href, field, "".join(parts), labels, interactive, attributes, ancestors))
        for index in range(len(self._elements) - 1, -1, -1):
            if self._elements[index][0] == tag:
                del self._elements[index:]
                break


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


def _broken_contact(href: str | None) -> tuple[str, str, str] | None:
    """Scheme, address and query of a mailto: or tel: href that cannot work; the address is empty when there is none to keep."""
    match = _CONTACT_HREF_RE.fullmatch(href or "")
    if match is None:
        return None
    scheme, target, query = match["scheme"], match["target"], match["query"] or ""
    if target == "#" or (not target and not query):
        return scheme, "", query
    if not target.startswith("#"):
        return None
    address = target[1:].strip()
    if scheme.lower() == "mailto":
        valid = _EMAIL_RE.fullmatch(address) is not None
    else:
        valid = _PHONE_HREF_RE.fullmatch(address) is not None and sum(char.isdigit() for char in address) >= 7
    return (scheme, address, query) if valid else None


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


def _owning_heading(scope: list[tuple[list[str], int]], items: set[str]) -> str | None:
    for headings, before in scope:
        if headings:
            if before:
                return None
            named = [(heading, {item for item in items if _same_name(heading, item)}) for heading in headings]
            named = [(heading, matched) for heading, matched in named if matched]
            return named[0][0] if named and len(set().union(*(matched for _, matched in named))) == 1 else None
    return None


def find_mislabeled_links(html: str, brief: str = "") -> list[str]:
    """Report links whose visible label names a different kind of destination than the URL they open."""
    parser = _LinkParser()
    parser.feed(html)
    sections = _brief_item_sections(brief) if brief else {}
    items = set(sections.values())

    findings: list[str] = []
    for (href, heading, text, attributes), scope in zip(parser.links, parser.scopes):
        kind = _destination_kind(href)
        wanted = _label_kind(f"{text} {attributes}")
        if kind is not None and wanted is not None and kind != wanted:
            shown = " ".join(text.split()) or " ".join(attributes.split())
            findings.append(f'link label does not match its destination: "{shown}" links to {href} (a {kind} URL)')
            continue
        own = sections.get(_url_key(href))
        if own is None:
            continue
        heading = _owning_heading(scope, items) or heading
        if _same_name(heading, own):
            continue
        if any(other != own and _same_name(heading, other) for other in sections.values()):
            findings.append(f'link sits under "{heading}" but points to {href}, which the brief gives for "{own}"')
    return list(dict.fromkeys(findings))


_WIRING_ATTRIBUTE_PREFIXES = ("@click", "x-on:", "v-on:", "hx-", "on")


_CLICK_LISTENER_RE = re.compile(r"""addEventListener\(\s*["'`]click|\.onclick\b|\.on\(\s*["'`]click""")


def _ancestor_selectors(attributes: dict[str, str | None]) -> list[str]:
    selectors = [rf"\.{re.escape(name)}" for name in (attributes.get("class") or "").split()]
    identifier = attributes.get("id")
    return selectors + ([rf"#{re.escape(identifier)}"] if identifier else [])


def _is_wired(attributes: dict[str, str | None], ancestors: list[dict[str, str | None]], scripts: str) -> bool:
    if "aria-haspopup" in attributes or any(name.startswith(_WIRING_ATTRIBUTE_PREFIXES) for name in attributes):
        return True
    literals = re.findall(r"\"[^\"\n]*\"|'[^'\n]*'|`[^`]*`", scripts)
    anchor_id = attributes.get("id") or ""
    if anchor_id and re.search(rf"""(["'`])#?{re.escape(anchor_id)}\1""", scripts):
        return True
    for name in (attributes.get("class") or "").split():
        escaped = re.escape(name)
        if re.search(rf"""(?:getElementsByClassName|classList\.contains|matches|closest)\(\s*(["'`])\.?{escaped}\1""", scripts) or any(re.search(rf"\.{escaped}(?![\w-])", literal) for literal in literals):
            return True
    for name in attributes:
        if name.startswith("data-") and not name.startswith("data-wra-"):
            camel = re.sub(r"-([a-z])", lambda match: match.group(1).upper(), name[len("data-"):])
            if re.search(rf"\[{re.escape(name)}(?![\w-])", scripts) or re.search(rf"dataset\.{re.escape(camel)}(?![\w$])", scripts):
                return True
    listens = _CLICK_LISTENER_RE.search(scripts) is not None
    for ancestor in ancestors:
        for selector in _ancestor_selectors(ancestor):
            if any(re.search(rf"{selector}(?![\w-])[\s>+~]+[^,\"'`{{}}]*?(?<![\w-])a(?![\w-])", literal) for literal in literals):
                return True
            if listens and any(re.search(rf"{selector}(?![\w-])", literal) for literal in literals):
                return True
    return False


def find_dead_links(html: str) -> list[str]:
    """Report links that name a destination but have an empty, "#" or javascript: href, and policy or project links with no target."""
    parser = _LinkParser()
    parser.feed(html)
    parser.close()
    scripts = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.IGNORECASE | re.DOTALL))

    findings: list[str] = []
    for href, field, text, labels, interactive, attributes, ancestors in parser.anchors:
        broken = _broken_contact(href)
        exempt = interactive or _COPY_WORDS_RE.search(unicodedata.normalize("NFKC", f"{text} {labels}").lower())
        if not (broken and broken[1]) and (exempt or not (broken or _is_dead_href(href))):
            continue
        shown = " ".join(text.split()) or " ".join(labels.split()) or "data-wra-field"
        message = f'dead link: "{shown}" has href="{(href or "").strip()}" and goes nowhere'
        if broken:
            findings.append(message)
            continue
        label = unicodedata.normalize("NFKC", shown).lower()
        if field or _shows_destination(f"{text} {labels}"):
            findings.append(message)
        elif _POLICY_LABEL_RE.fullmatch(label) and not _is_wired(attributes, ancestors, scripts):
            findings.append(f"{message}; remove it unless the brief gives its URL")
        elif _PROJECT_LABEL_RE.fullmatch(label) and not _is_wired(attributes, ancestors, scripts):
            findings.append(message)
    return list(dict.fromkeys(findings))


def find_nested_links(html: str) -> list[str]:
    """Report links that start inside another link, which browsers cannot render as written."""
    parser = _LinkParser()
    parser.feed(html)
    parser.close()
    return list(dict.fromkeys(f'link nested inside another link: <a href="{inner}"> inside <a href="{outer}">' for inner, outer in parser.nested))
