import re
import unicodedata
from html import unescape
from urllib.parse import unquote

from wra.analyzer.extractor import iter_nodes
from wra.analyzer.html_parser import HTMLNode, parse_html
from wra.browser.models import BrowserEvaluationResult
from wra.core.models import FeatureModel
from wra.validator.claims import find_meta_notes
from wra.validator.facts import find_missing_business_facts
from wra.validator.tokens import all_source_text, extract_visible_text, normalize_for_match
from wra.validator.visual import _references_image, _source_image_basenames

PREFIX = "regression:"
_MAX_ITEM_LENGTH = 60
_MAX_LOST_ITEMS = 10
_WORD_RE = re.compile(r"\w+")
_HANGUL_RE = re.compile(r"[ᄀ-ᇿ㄰-㆏가-힯]")

_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_BRACKET_PLACEHOLDER_RE = re.compile(r"\[\s*[A-Za-z][A-Za-z0-9 _\-]{2,38}\]")
_KEY_LINK_SCHEMES = ("mailto:", "tel:", "http://", "https://")


def _normalize_href(href: str) -> str:
    href = unquote(unescape(href.strip()))
    lowered = href.lower()
    if lowered.startswith("tel:"):
        number = href[4:].strip()
        digits = re.sub(r"\D", "", number)
        if number.startswith("+") and digits.startswith("82"):
            return "tel:0" + digits[2:]
        return "tel:" + ("+" if number.startswith("+") else "") + digits
    if lowered.startswith("mailto:"):
        return "mailto:" + href[7:].split("?", 1)[0].strip().lower()
    origin = re.match(r"https?://[^/?#]*", href, re.IGNORECASE)
    if origin:
        href = origin.group(0).lower() + href[origin.end():]
    return href.rstrip("/")


def _source_key_links(features: FeatureModel) -> list[str]:
    hrefs = [item.href for item in (*features.content.links, *features.content.buttons) if item.href]
    return list(dict.fromkeys(href.strip() for href in hrefs if href.strip().lower().startswith(_KEY_LINK_SCHEMES)))


def _visible(html: str) -> str:
    return unicodedata.normalize("NFKC", extract_visible_text(html))


def _placeholders(html: str) -> set[str]:
    text = _visible(html)
    found = {match.group(0) for match in _BRACKET_PLACEHOLDER_RE.finditer(text)}
    found.update(note.split(": ", 1)[1] for note in find_meta_notes(text))
    return found


def _viewports(browser: BrowserEvaluationResult | None) -> dict | None:
    if browser is None or not browser.enabled:
        return None
    return {viewport.name: viewport for viewport in browser.viewports}


def _source_item_groups(features: FeatureModel) -> dict[str, list[str]]:
    business = features.business
    groups = {
        "service": list(business.services) if business else [],
        "CTA": list(business.cta) if business else [],
        "product": list(business.products) if business else [],
        "button": [button.text for button in features.content.buttons],
    }
    return {name: list(dict.fromkeys(item.strip() for item in items if item and item.strip() and len(item.strip()) <= _MAX_ITEM_LENGTH)) for name, items in groups.items()}


def _long_enough(text: str) -> bool:
    return len(text) >= (2 if _HANGUL_RE.search(text) else 3)


def _page_forms(html: str) -> tuple[str, set[str]]:
    visible = _visible(html).casefold()
    return normalize_for_match(visible).casefold(), set(_WORD_RE.findall(visible))


def _has_counterpart(item: str, page: tuple[str, set[str]]) -> bool:
    page_text, tokens = page
    key = normalize_for_match(item).casefold()
    if not key or key in page_text:
        return bool(key)
    words = [word for word in _WORD_RE.findall(unicodedata.normalize("NFKC", item).casefold()) if _long_enough(word)]
    if not words:
        return False
    return sum(any(token.startswith(word) for token in tokens) for word in words) * 2 >= len(words)


def _lost_source_items(base_html: str, html: str, features: FeatureModel, allow_rewording: bool) -> list[str]:
    base_page, page = _page_forms(base_html), _page_forms(html)
    found: list[str] = []
    for name, items in _source_item_groups(features).items():
        if allow_rewording:
            before = sum(_has_counterpart(item, base_page) for item in items)
            after = sum(_has_counterpart(item, page) for item in items)
            if after < before:
                found.append(f"{PREFIX} source {name} items shown on the page dropped from {before} to {after}")
        else:
            keys = [(item, normalize_for_match(item).casefold()) for item in items]
            found += [f"{PREFIX} source item no longer on the page: {item}" for item, key in keys if _long_enough(key) and key in base_page[0] and key not in page[0]]
    return found[:_MAX_LOST_ITEMS]


def missing_source_links(html: str, features: FeatureModel) -> set[str]:
    hrefs = {_normalize_href(href) for href in _HREF_RE.findall(html)}
    return {key for key in (_normalize_href(link) for link in _source_key_links(features)) if key not in hrefs}


def _sectioned_source_links(features: FeatureModel) -> dict[str, tuple[str, str]]:
    key_links = {link.strip() for link in _source_key_links(features)}
    counts: dict[str, int] = {}
    for item in features.content.links:
        if item.href:
            key = _normalize_href(item.href)
            counts[key] = counts.get(key, 0) + 1
    found: dict[str, tuple[str, str]] = {}
    for link in features.content.links:
        if not link.href or not link.section or link.href.strip() not in key_links:
            continue
        key = _normalize_href(link.href)
        if counts[key] == 1 and normalize_for_match(link.section):
            found[key] = (link.href.strip(), link.section)
    return found


def _heading_text(node: HTMLNode) -> str:
    return normalize_for_match(node.text_content()) if len(node.tag) == 2 and node.tag[0] == "h" and "1" <= node.tag[1] <= "6" else ""


def _subtree_ids(node: HTMLNode, cache: dict) -> set[int]:
    key = ("ids", id(node))
    if key not in cache:
        found = {id(node)}
        for child in node.children:
            found |= _subtree_ids(child, cache)
        cache[key] = found
    return cache[key]


def _neutral_headings(features: FeatureModel, sections: set[str]) -> set[str]:
    outline: list[tuple[int, str]] = []
    states: dict[str, list[bool]] = {}
    for heading in features.content.headings:
        text = normalize_for_match(heading.text)
        if not text:
            continue
        while outline and outline[-1][0] >= heading.level:
            outline.pop()
        states.setdefault(text, []).append(text not in sections and bool(outline) and outline[-1][1] in sections)
        outline.append((heading.level, text))
    return {text for text, flags in states.items() if all(flags) or (len(flags) > 1 and text not in sections)}


def _competing_headings(root: HTMLNode, names: set[str], neutral: set[str]) -> set[int]:
    return {id(node) for node in iter_nodes(root) if _heading_text(node) in names - neutral}


def _subtree_headings(node: HTMLNode, cache: dict, competing: set[int]) -> set[str]:
    if id(node) not in cache:
        found = {text for text in (_heading_text(node),) if text and id(node) in competing}
        for child in node.children:
            found |= _subtree_headings(child, cache, competing)
        cache[id(node)] = found
    return cache[id(node)]


def _collect_anchors(node: HTMLNode, chain: tuple[HTMLNode, ...], preceding: list[tuple[HTMLNode, str]], competing: set[int], anchors: dict[str, list[tuple[tuple[HTMLNode, ...], tuple[tuple[HTMLNode, str], ...]]]]) -> None:
    for child in node.children:
        if id(child) in competing:
            preceding.append((child, _heading_text(child)))
        below = (*chain, child)
        if child.tag == "a" and child.attrs.get("href"):
            anchors.setdefault(_normalize_href(child.attrs["href"]), []).append((below, tuple(preceding)))
        _collect_anchors(child, below, preceding, competing, anchors)


def _placed_under(chain: tuple[HTMLNode, ...], preceding: tuple[tuple[HTMLNode, str], ...], expected: str, competing: set[int], cache: dict) -> bool | None:
    for ancestor in reversed(chain):
        inside = _subtree_headings(ancestor, cache, competing)
        if inside == {expected}:
            return True
        if inside and expected not in inside:
            return False
        if inside:
            ids = _subtree_ids(ancestor, cache)
            seen = [text for node, text in preceding if id(node) in ids]
            return not seen or seen[-1] == expected
        if ancestor.tag in ("footer", "nav"):
            return None
    return None


def _source_link_verdicts(html: str, features: FeatureModel) -> dict[str, tuple[str, str, bool | None]]:
    sectioned = _sectioned_source_links(features)
    if not sectioned:
        return {}
    sections = {normalize_for_match(section) for _, section in sectioned.values()}
    names = sections | {normalize_for_match(heading.text) for heading in features.content.headings} - {""}
    root, cache = parse_html(html), {}
    competing = _competing_headings(root, names, _neutral_headings(features, sections))
    anchors: dict[str, list[tuple[tuple[HTMLNode, ...], tuple[tuple[HTMLNode, str], ...]]]] = {}
    _collect_anchors(root, (root,), [], competing, anchors)
    headings = _subtree_headings(root, cache, competing)
    verdicts: dict[str, tuple[str, str, bool | None]] = {}
    for key, (href, section) in sectioned.items():
        expected = normalize_for_match(section)
        if key not in anchors:
            continue
        placed = [_placed_under(chain, preceding, expected, competing, cache) for chain, preceding in anchors[key]] if expected in headings else [None]
        verdicts[key] = (href, section, True if True in placed else False if False in placed else None)
    return verdicts


def _misplaced_source_links(html: str, features: FeatureModel) -> dict[str, tuple[str, str]]:
    return {key: (href, section) for key, (href, section, placed) in _source_link_verdicts(html, features).items() if placed is False}


def undecidable_source_links(html: str, features: FeatureModel) -> set[str]:
    return {key for key, (_, _, placed) in _source_link_verdicts(html, features).items() if placed is None}


def misplaced_source_links(html: str, features: FeatureModel) -> set[str]:
    return set(_misplaced_source_links(html, features))


def source_link_defects(html: str, features: FeatureModel) -> set[str]:
    return missing_source_links(html, features) | {"misplaced:" + href for href in misplaced_source_links(html, features)}


def find_regressions(base_html: str, base_browser: BrowserEvaluationResult | None, html: str, browser: BrowserEvaluationResult | None, features: FeatureModel, check_brief_facts: bool = False, check_source_items: bool = False, allow_rewording: bool = False) -> list[str]:
    """What a candidate lost or broke that the page it was derived from did not."""
    found: list[str] = []

    if check_source_items:
        found += _lost_source_items(base_html, html, features, allow_rewording)

    if check_brief_facts:
        before = set(find_missing_business_facts(base_html, features))
        found += [f"{PREFIX} {item}" for item in find_missing_business_facts(html, features) if item not in before]

    base_hrefs = {_normalize_href(href) for href in _HREF_RE.findall(base_html)}
    hrefs = {_normalize_href(href) for href in _HREF_RE.findall(html)}
    for link in _source_key_links(features):
        key = _normalize_href(link)
        if key in base_hrefs and key not in hrefs:
            found.append(f"{PREFIX} source link no longer on the page: {link}")

    base_misplaced = _misplaced_source_links(base_html, features)
    for key, (link, section) in _misplaced_source_links(html, features).items():
        if key not in base_misplaced:
            found.append(f"{PREFIX} source link moved away from its section: {link} (expected under '{section}')")

    source_text = unicodedata.normalize("NFKC", all_source_text(features)).casefold()
    for item in sorted(_placeholders(html) - _placeholders(base_html)):
        label = item[1:-1].strip() if item.startswith("[") else item
        if item.casefold() not in source_text and not re.search(rf"\b{re.escape(label.casefold())}\b", source_text):
            found.append(f"{PREFIX} placeholder text added: {item}")

    names = _source_image_basenames(features)
    if any(_references_image(base_html, name) for name in names) and not any(_references_image(html, name) for name in names):
        found.append(f"{PREFIX} every source image that the page used was dropped")

    base_viewports, viewports = _viewports(base_browser), _viewports(browser)
    if base_viewports is not None and viewports is not None:
        base_broken = {src for viewport in base_viewports.values() for src in viewport.broken_images}
        new_broken = list(dict.fromkeys(src for viewport in viewports.values() for src in viewport.broken_images if src not in base_broken))
        if new_broken:
            found.append(f"{PREFIX} new broken image(s): " + ", ".join(new_broken[:3]))
        for name, viewport in viewports.items():
            was = base_viewports.get(name)
            if was is not None and viewport.scroll_width - viewport.viewport_width > 1 and not was.scroll_width - was.viewport_width > 1:
                found.append(f"{PREFIX} new horizontal overflow at {name} {viewport.width}px")
        base_errors = {error for viewport in base_viewports.values() for error in viewport.page_errors}
        new_errors = list(dict.fromkeys(error for viewport in viewports.values() for error in viewport.page_errors if error not in base_errors))
        if new_errors:
            found.append(f"{PREFIX} new script error(s): " + "; ".join(new_errors[:3]))

    return found
