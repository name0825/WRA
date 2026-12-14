import re
from difflib import SequenceMatcher

from wra.core.models import BusinessInfo, Button, Content, FeatureModel, Form, Heading, Image, Link, Section, Video

_SCRIPT_RE = re.compile(r"<script\b(?![^>]*type\s*=\s*[\"']?(application/(ld\+)?json|importmap))", re.IGNORECASE)
_NUMERIC_RE = re.compile(r"^[\d\s.,:%+\-/]+$")
_MIN_SHARED_WORDS = 3
_REMOTE_PREFIXES = ("data:", "file:", "http:", "https:", "//")


def has_executable_script(html: str) -> bool:
    return _SCRIPT_RE.search(html) is not None


def needs_dom_augmentation(html: str, features: FeatureModel, min_text_chars: int) -> bool:
    if sum(len(text) for text in features.content.text) >= min_text_chars:
        return False
    return has_executable_script(html)


def merge_rendered_dom(static: FeatureModel, dom: FeatureModel, known_assets: set[str]) -> int:
    added = 0
    static_strings = _strings(static.content, static.structure.sections)
    corpus = _key(" ".join(static_strings))
    seen: set[str] = set()
    new_headings: list[str] = []
    new_paragraphs: list[str] = []
    new_list_items: list[str] = []
    new_labels: list[str] = []

    def accept(text: str) -> bool:
        key = _key(text)
        if len(key) < 2 or _NUMERIC_RE.match(key) or key in corpus or key in seen:
            return False
        seen.add(key)
        return True

    for heading in dom.content.headings:
        if accept(heading.text):
            static.content.headings.append(Heading(level=heading.level, text=heading.text))
            new_headings.append(heading.text)
    for paragraph in dom.content.paragraphs:
        if accept(paragraph):
            static.content.paragraphs.append(paragraph)
            new_paragraphs.append(paragraph)
    for items in dom.content.lists:
        kept = [item for item in items if accept(item)]
        if kept:
            static.content.lists.append(kept)
            new_list_items.extend(kept)
    for label in dom.content.labels:
        if accept(label):
            static.content.labels.append(label)
            new_labels.append(label)
    added += len(new_headings) + len(new_paragraphs) + len(new_list_items) + len(new_labels)

    added += _merge_tables(static.content.tables, dom.content.tables)

    new_buttons: list[str] = []
    button_pairs = {(_key(button.text), button.href) for button in static.content.buttons}
    for button in dom.content.buttons:
        pair = (_key(button.text), button.href)
        if button.text.strip() and pair not in button_pairs:
            button_pairs.add(pair)
            static.content.buttons.append(Button(text=button.text, href=button.href))
            new_buttons.append(button.text)
            added += 1
    link_pairs = {(_key(link.text), link.href) for link in static.content.links}
    for link in dom.content.links:
        pair = (_key(link.text), link.href)
        if link.text.strip() and pair not in link_pairs:
            link_pairs.add(pair)
            static.content.links.append(Link(text=link.text, href=link.href, label=link.label, section=link.section))
            added += 1

    new_texts = new_headings + new_paragraphs + new_list_items + new_labels
    body_keys = {_key(text) for text in static.content.text}
    static_words = _key(" ".join(static.content.text)).split()
    rendered_texts = []
    for text in dom.content.text:
        for segment in _unseen_segments(text, static_words):
            key = _key(segment)
            if len(key) >= 2 and not _NUMERIC_RE.fullmatch(key) and key not in body_keys:
                rendered_texts.append(segment)
                body_keys.add(key)
    if rendered_texts:
        static.content.text.extend(rendered_texts)
        added += len(rendered_texts)
    elif new_texts:
        static.content.text.append(" ".join(new_texts))

    known_units = sorted({_key(text) for text in static_strings + new_texts if _is_unit(_key(text))}, key=len, reverse=True)
    seen_sections: set[str] = set()
    for section in dom.structure.sections:
        if _key(section.text) in corpus:
            continue
        remainder = _trim_known(section.text, known_units)
        key = _key(remainder)
        if len(key) < 2 or _NUMERIC_RE.match(key) or not any(char.isalnum() for char in key) or key in seen_sections:
            continue
        seen_sections.add(key)
        static.structure.sections.append(Section(tag=section.tag, text=remainder))
        added += 1
    form_keys = {(form.action, tuple(form.fields)) for form in static.structure.forms}
    for form in dom.structure.forms:
        form_key = (form.action, tuple(form.fields))
        if form_key not in form_keys:
            form_keys.add(form_key)
            static.structure.forms.append(Form(action=form.action, method=form.method, fields=list(form.fields)))
            added += 1
    for flag in ("header", "navigation", "main", "articles", "aside", "footer"):
        if getattr(dom.structure, flag) and not getattr(static.structure, flag):
            setattr(static.structure, flag, True)

    known = {_asset_key(path) for path in known_assets}
    static_sources = {_asset_key(image.src) for image in static.media.images if image.src}
    static_sources |= {_asset_key(video.src) for video in static.media.videos if video.src}
    new_alts: list[str] = []
    for image in dom.media.images:
        if _usable_asset(image.src, known, static_sources):
            static_sources.add(_asset_key(image.src))
            static.media.images.append(Image(src=image.src, alt=image.alt))
            _add_url(static, image.src)
            if image.alt:
                new_alts.append(image.alt)
            added += 1
    for video in dom.media.videos:
        if _usable_asset(video.src, known, static_sources):
            static_sources.add(_asset_key(video.src))
            static.media.videos.append(Video(src=video.src, poster=video.poster))
            _add_url(static, video.src)
            added += 1

    added += _merge_business(static, dom.business)

    must_preserve = static.requirements.must_preserve
    for text in new_headings + new_buttons + new_alts:
        if text not in must_preserve:
            must_preserve.append(text)
    return added


def _merge_tables(static: list[list[list[str]]], rendered: list[list[list[str]]]) -> int:
    def row_keys(table):
        return tuple(tuple(_key(cell) for cell in row) for row in table)

    existing = [row_keys(table) for table in static]
    rendered_keys = [row_keys(table) for table in rendered]
    added = 0
    for table, key in zip(rendered, rendered_keys):
        if key in existing or not any(any(row) for row in key):
            continue
        for index, previous in enumerate(existing):
            if previous and previous not in rendered_keys and key[:len(previous)] == previous:
                static[index].extend(list(row) for row in table[len(previous):])
                existing[index] = key
                break
        else:
            static.append([list(row) for row in table])
            existing.append(key)
        added += 1
    return added


def _unseen_segments(text: str, static_words: list[str]) -> list[str]:
    words = text.split()
    keys = [word.casefold() for word in words]
    blocks = [block for block in SequenceMatcher(None, static_words, keys, autojunk=False).get_matching_blocks() if block.size >= _MIN_SHARED_WORDS]
    segments = []
    start = 0
    for block in blocks + [None]:
        end = block.b if block else len(words)
        if end > start:
            segments.append(" ".join(words[start:end]))
        if block:
            start = block.b + block.size
    return segments


def _is_unit(key: str) -> bool:
    return len(key) >= 15 or len(key.split()) >= 3


def _trim_known(text: str, known_units: list[str]) -> str:
    remaining = " ".join(text.split())
    trimmed = True
    while trimmed and remaining:
        trimmed = False
        for known in known_units:
            leading = re.match(rf"{re.escape(known)}(?:\s*(?:[.!?](?=\s|$)|。)\s*|\s*$)", remaining, flags=re.IGNORECASE)
            trailing = re.search(rf"(?:^|(?<=[.!?])(?=\s)|(?<=。))\s*{re.escape(known)}\s*[.!?。]?\s*$", remaining, flags=re.IGNORECASE)
            match = leading or trailing
            if match:
                remaining = (remaining[match.end():] if leading else remaining[:match.start()]).strip()
                trimmed = True
                break
    return remaining


def _key(text: str) -> str:
    return " ".join(text.split()).casefold()


def _strings(content: Content, sections: list[Section]) -> list[str]:
    strings = list(content.text)
    strings.extend(heading.text for heading in content.headings)
    strings.extend(content.paragraphs)
    strings.extend(item for items in content.lists for item in items)
    strings.extend(cell for table in content.tables for row in table for cell in row)
    strings.extend(button.text for button in content.buttons)
    strings.extend(link.text for link in content.links)
    strings.extend(content.labels)
    strings.extend(section.text for section in sections)
    return strings


def _asset_key(src: str) -> str:
    path = src.split("#", 1)[0].split("?", 1)[0]
    if path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def _usable_asset(src: str | None, known: set[str], static_sources: set[str]) -> bool:
    if not src or src.lower().startswith(_REMOTE_PREFIXES):
        return False
    key = _asset_key(src)
    return key in known and key not in static_sources


def _add_url(static: FeatureModel, src: str) -> None:
    if src not in static.media.urls:
        static.media.urls.append(src)


def _merge_business(static: FeatureModel, dom: BusinessInfo | None) -> int:
    if dom is None:
        return 0
    target = static.business
    address = None
    if target is None:
        if not (dom.contact or dom.email or dom.phone):
            return 0
        target = BusinessInfo()
    else:
        address = dom.address if target.address is None else None
    added = 0
    for field in ("email", "phone", "contact"):
        values = getattr(target, field)
        present = {_key(value) for value in values}
        for value in getattr(dom, field):
            if _key(value) not in present:
                present.add(_key(value))
                values.append(value)
                added += 1
    if address:
        target.address = address
        added += 1
    if static.business is None:
        static.business = target
    return added
