import re
from html import escape, unescape
from html.parser import HTMLParser
from typing import NamedTuple

from wra.core.models import BriefRecord, ContentFreedom, RecordSection
from wra.validator.brief_facts import _ANCHOR_KEYS, _IDENTIFIER_KEYS, _PREDICATE_RE, _PROSE_KEYS, _SPACED_DATE_RE, _UrlIndex, _attribute_text, _bare, _is_label_key, _is_labelled_fact, _shown_standalone, _squash, _token_on_page, _tokens, _url_index, _url_key
from wra.validator.dates import date_is_present, date_keys, without_dates
from wra.validator.tokens import extract_visible_text

RECORD_ATTR = "data-wra-record"
FIELD_ATTR = "data-wra-field"
SECTION_ATTR = "data-wra-section"

_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
_URL_KEYS = frozenset({"url", "github", "href", "link"})
_LABELLED_VALUE_RE = re.compile(r"\s*([^:：]*)[:：](.*)", re.DOTALL)
_ENTRY_TAGS = frozenset({"li", "dd", "dt", "td", "th"})
_CONTAINERS = frozenset({"li", "article", "tr", "div", "section", "dl", "dd", "dt", "p"})
_SELF_SUFFICIENT = frozenset({"li", "tr", "article", "dd", "dt"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_CHROME = frozenset({"header", "nav", "footer"})
_SECTION_TAGS =frozenset({"section", "article", "div", "aside"})
_TAG_RE = re.compile(r"<[^>]*>")
_HREF_RE = re.compile(r"""(?<![\w-])href\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+)""", re.IGNORECASE)
_HTTP_RE = re.compile(r"^https?://", re.IGNORECASE)
_LIST_SPLIT_RE = re.compile(r"(?<!\d),|,(?!\d)|、")
_PARTICLE_PATTERN = "(?:입니다|이다|에서|으로|이랑|하고|보다|처럼|까지|부터|이나|에|의|은|는|이|가|을|를|와|과|로|도|만|나|랑)?"
_PAGE_LIST_RE = re.compile(r"\s*(?:(?<!\d),|,(?!\d)|、|·|\||\s/\s)\s*")
_INLINE = frozenset({"a", "abbr", "b", "code", "em", "i", "mark", "small", "span", "strong", "u"})
_UNCLONABLE = frozenset({"a", "button", "canvas", "iframe", "img", "input", "picture", "svg", "video"})
_CLONE_DROP_RE = re.compile(r"""\s(?:id|title|alt|on[a-z]+|(?:data|aria)-[\w-]+)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_CLASS_RE = re.compile(r"""(?<![\w-])class\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
_STYLE_RE = re.compile(r"""\sstyle\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_ABBREVIATION_RE = re.compile(r"\b\w\.\w|\b(?:co|ltd|inc|corp|jr|sr|dr|mr|ms|mrs|etc|vs|st|no)\.", re.IGNORECASE)
_PREDICATE_WORDS = 4
_SENTENCE_WORDS = 6
_SUBSTANTIAL_PAGE_CHARS = 300


class _Node:
    __slots__ = ("tag", "attrs", "start", "open_end", "close_start", "end", "parent", "children")

    def __init__(self, tag: str, attrs: dict, start: int, open_end: int, parent: "_Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.start = start
        self.open_end = open_end
        self.close_start = open_end
        self.end = open_end
        self.parent = parent
        self.children: list[_Node] = []

    def descendants(self):
        for child in self.children:
            yield child
            yield from child.descendants()

    def ancestors(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent


class _Tree(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=False)
        self._html = html
        self._line_starts = [0] + [match.end() for match in re.finditer("\n", html)]
        self.root = _Node("#root", {}, 0, 0, None)
        self.root.close_start = self.root.end = len(html)
        self.nodes: list[_Node] = []
        self._open = [self.root]

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    def _add(self, tag, attrs) -> _Node:
        start = self._offset()
        text = self.get_starttag_text() or ""
        node = _Node(tag, {key: value or "" for key, value in attrs}, start, start + len(text), self._open[-1])
        self._open[-1].children.append(node)
        self.nodes.append(node)
        return node

    def handle_starttag(self, tag, attrs):
        node = self._add(tag, attrs)
        if tag not in _VOID:
            self._open.append(node)

    def handle_startendtag(self, tag, attrs):
        self._add(tag, attrs)

    def handle_endtag(self, tag):
        position = self._offset()
        for index in range(len(self._open) - 1, 0, -1):
            if self._open[index].tag == tag:
                break
        else:
            return
        for node in self._open[index + 1:]:
            node.close_start = node.end = position
        matched = self._open[index]
        matched.close_start = position
        closing = self._html.find(">", position)
        matched.end = closing + 1 if closing >= 0 else len(self._html)
        del self._open[index:]

    def finish(self) -> None:
        for node in self._open[1:]:
            node.close_start = node.end = len(self._html)


class _View(NamedTuple):
    visible: str
    squashed: str
    urls: _UrlIndex
    bare: str
    html: str


def _view(fragment: str) -> _View:
    visible = extract_visible_text(fragment) + " " + _attribute_text(fragment)
    squashed = _squash(visible)
    return _View(_SPACED_DATE_RE.sub(r"\1.\2", visible), squashed, _url_index(fragment), _bare(visible), fragment)


class _Doc:
    def __init__(self, html: str) -> None:
        self.html = html
        tree = _Tree(html)
        tree.feed(html)
        tree.close()
        tree.finish()
        self.root = tree.root
        self.nodes = tree.nodes
        self.page = _view(html)

    def fragment(self, node: _Node) -> str:
        return self.html[node.start:node.end]

    def inner(self, node: _Node) -> str:
        return self.html[node.open_end:node.close_start]

    def tagged(self, attribute: str) -> dict[str, list[_Node]]:
        found: dict[str, list[_Node]] = {}
        for node in self.nodes:
            if attribute in node.attrs:
                found.setdefault(node.attrs[attribute], []).append(node)
        return found

    def fields_of(self, record: _Node) -> dict[str, _Node]:
        fields: dict[str, _Node] = {}
        pending = list(record.children)
        while pending:
            node = pending.pop(0)
            if RECORD_ATTR in node.attrs:
                continue
            if FIELD_ATTR in node.attrs:
                key = node.attrs[FIELD_ATTR]
                if fields.setdefault(key, node) is not node and _reads_as_label(self, fields[key], key) and not _reads_as_label(self, node, key):
                    fields[key] = node
            pending[0:0] = node.children
        return fields

    def main(self) -> _Node | None:
        return next((node for node in self.nodes if node.tag == "main"), None)


def _attrs(node: _Node, drop: tuple[str, ...] = ("id", "href")) -> str:
    return "".join(f' {key}="{escape(value, quote=True)}"' for key, value in node.attrs.items() if key not in drop and not key.startswith("data-wra-"))


def _is_url(value: str) -> bool:
    return bool(_HTTP_RE.match(value))


def _is_fact(key: str, value: str) -> bool:
    return _is_url(value) or key.lower() not in _URL_KEYS


def _is_sentence(value: str) -> bool:
    text = value.strip()
    if _is_url(text) or "@" in text or date_keys(text):
        return False
    words = len(text.split())
    if words >= _PREDICATE_WORDS and _PREDICATE_RE.search(text):
        return True
    return words >= _SENTENCE_WORDS and text.endswith((".", "!", "?")) and not _ABBREVIATION_RE.search(text)


def _is_prose(key: str, value: str, freedom: ContentFreedom, dated: bool = False) -> bool:
    name = _squash(key)
    return freedom != "low" and (name in _PROSE_KEYS or (not dated and name not in _IDENTIFIER_KEYS and _is_sentence(value)))


def _part_present(part: str, view: _View) -> bool:
    if len(_squash(part)) >= 3:
        return _squash(part) in view.squashed
    body = r"\s+".join(re.escape(word) for word in part.split())
    tail = r"(?![A-Za-z0-9_+#])" if part.isascii() else rf"{_PARTICLE_PATTERN}(?![\w+#])"
    return bool(re.search(rf"(?<![\w+#]){body}{tail}", view.visible, re.IGNORECASE))


def _present(value: str, view: _View) -> bool:
    if _is_url(value):
        return view.urls.has(value)
    keys = date_keys(value)
    if keys:
        found = date_keys(view.visible)
        remainder = _squash(re.sub(r"[\W_]+", "", without_dates(value)))
        return all(date_is_present(key, found) for key in keys) and remainder in view.bare
    if _squash(value) in view.squashed:
        return True
    parts = [part for part in _LIST_SPLIT_RE.split(value) if _squash(part)] if "://" not in value else []
    return len(parts) >= 2 and all(_part_present(part, view) for part in parts)


def _token_missing(value: str, view: _View) -> bool:
    tokens = _tokens(value)
    return bool(tokens) and not any(_token_on_page(token, view.squashed) for token in tokens)


def _items(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else value


def _missing(key: str, value: str | list[str], freedom: ContentFreedom, view: _View, page: _View, dated: bool = False) -> list[str]:
    return [
        item
        for item in _items(value)
        if (
            _token_missing(item, page)
            if _is_prose(key, item, freedom, dated)
            else _is_fact(key, item) and (not _present(item, view) or (_is_labelled_fact(key, item) and not _shown_standalone(page.html, key, item)))
        )
    ]


def _key_name(text: str) -> str:
    return _squash(text).rstrip(":")


def _has_anchor(node: _Node) -> bool:
    return any(other.tag == "a" for other in [node, *node.descendants()])


def _reads_as_label(doc: _Doc, node: _Node, key: str) -> bool:
    return _key_name(extract_visible_text(doc.inner(node))) == _key_name(key) and not _has_anchor(node)


def _is_label(doc: _Doc, node: _Node, key: str, value: str | list[str]) -> bool:
    """Whether the tagged element only names its field, so its text is not the value to overwrite."""
    name = _key_name(key)
    if node.tag in _VOID or _key_name(extract_visible_text(doc.inner(node))) != name:
        return False
    return all(_key_name(item) != name and not (_is_url(item) and _has_anchor(node)) for item in _items(value))


def _table_headers(node: _Node, doc: _Doc) -> set[str]:
    table = next((other for other in [node, *node.ancestors()] if other.tag == "table"), None)
    return set() if table is None else {_key_name(_text(doc, other)) for other in table.descendants() if other.tag == "th"}


def _shown_labels(doc: _Doc, node: _Node, keys: list[str]) -> set[str]:
    area = node.parent if node.tag in ("td", "th") else node
    texts = [_direct_text(doc, other) for other in [area, *area.descendants()]]
    names = {_key_name(text) for text in texts} | {_key_name(match.group(1)) for match in map(_LABELLED_VALUE_RE.match, texts) if match}
    return {_key_name(key) for key in keys} & (names | _table_headers(area, doc))


def _label_prefix(key: str, items: list[str], is_list: bool, shown: set[str]) -> str:
    if not _is_label_key(key) or _key_name(key) in shown or (not is_list and _is_url(items[0])):
        return ""
    return f"{escape(key)}: "


def _field_markup(key: str, items: list[str], is_list: bool, style: _Node | None, record_tag: str, shown: set[str] = frozenset()) -> str:
    labelled = _is_label_key(key)
    prefix = _label_prefix(key, items, is_list, shown)
    if labelled:
        wrapper = style.tag if style is not None and style.tag in _ENTRY_TAGS else "td" if record_tag == "tr" else None
        if wrapper is not None and (prefix or record_tag == "tr" and wrapper != "td"):
            attrs = _attrs(style) if style is not None and style.tag == wrapper else ""
            return f"<{wrapper}{attrs}>{prefix}{_value_markup(key, items, is_list, None, 'li')}</{wrapper}>"
    return prefix + _value_markup(key, items, is_list, style, record_tag)


def _value_markup(key: str, items: list[str], is_list: bool, style: _Node | None, record_tag: str) -> str:
    label = f' {FIELD_ATTR}="{escape(key, quote=True)}"'
    if not is_list:
        value = items[0]
        if _is_url(value):
            attrs = _attrs(style) if style is not None and style.tag == "a" else ""
            return f'<a{attrs}{label} href="{escape(value, quote=True)}">{escape(key if _is_label_key(key) else value)}</a>'
        style = None if style is not None and style.tag == "a" else style
        tag = style.tag if style is not None else "td" if record_tag == "tr" else "p" if _squash(key) in _PROSE_KEYS else "span"
        attrs = _attrs(style) if style is not None else ""
        return f"<{tag}{attrs}{label}>{escape(value)}</{tag}>"
    outer = style.tag if style is not None else "ul"
    child = style.children[-1] if style is not None and style.children else None
    child_tag = child.tag if child is not None else "li" if outer in ("ul", "ol") else "span"
    child_attrs = _attrs(child) if child is not None else ""
    entries = "".join(f"<{child_tag}{child_attrs}>{_item_markup(item)}</{child_tag}>" for item in items)
    return f"<{outer}{_attrs(style) if style is not None else ''}{label}>{entries}</{outer}>"


def _item_markup(item: str, text: str | None = None) -> str:
    if _is_url(item):
        return f'<a href="{escape(item, quote=True)}">{escape(text or item)}</a>'
    return escape(item)


def _list_entries(items: list[str], list_node: _Node) -> str:
    child = list_node.children[-1] if list_node.children else None
    tag = child.tag if child is not None else "li" if list_node.tag in ("ul", "ol") else "span"
    attrs = _attrs(child) if child is not None else ""
    return "".join(f"<{tag}{attrs}>{_item_markup(item)}</{tag}>" for item in items)


def _record_markup(record: BriefRecord, styles: dict[str, _Node], wrapper: str, attrs: str, shown: set[str] = frozenset()) -> str:
    parts = []
    for key, value in record.fields.items():
        items = [item for item in _items(value) if _is_fact(key, item)]
        if items:
            parts.append(_field_markup(key, items, isinstance(value, list), styles.get(key), wrapper, shown))
    return f'<{wrapper}{attrs} {RECORD_ATTR}="{escape(record.id, quote=True)}">{"".join(parts)}</{wrapper}>'


def _apply(html: str, edits: list[tuple[int, int, str]]) -> str:
    edits = [
        edit
        for edit in edits
        if not any(
            other[1] > other[0]
            and other[0] <= edit[0]
            and edit[1] <= other[1]
            and other[:2] != edit[:2]
            and not (edit[0] == edit[1] and edit[0] in other[:2])
            for other in edits
        )
    ]
    for start, end, text in sorted(edits, key=lambda edit: (edit[0], edit[1]), reverse=True):
        html = html[:start] + text + html[end:]
    return html


def _untag(html: str, node: _Node, attributes: tuple[str, ...] = (RECORD_ATTR,)) -> tuple[int, int, str]:
    tag = html[node.start:node.open_end]
    for attribute in attributes:
        tag = re.sub(rf"\s+{attribute}\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", tag, count=1)
    return node.start, node.open_end, tag


def _untag_headings(html: str, ids: set[str]) -> str:
    doc = _Doc(html)
    return _apply(html, [_untag(html, node) for record_id, nodes in doc.tagged(RECORD_ATTR).items() if record_id in ids for node in nodes if node.tag in _HEADINGS])


def _strip_duplicate_ids(html: str, ids: set[str], repairs: list[str]) -> str:
    doc = _Doc(html)
    edits = []
    for record_id, nodes in doc.tagged(RECORD_ATTR).items():
        if record_id not in ids:
            continue
        for node in nodes[1:]:
            edits.append(_untag(html, node))
            repairs.append(f"tagged: dropped duplicate record id {record_id}")
    return _apply(html, edits)


def _untag_misplaced(html: str, records: list[RecordSection], repairs: list[str]) -> str:
    doc = _Doc(html)
    tagged = doc.tagged(RECORD_ATTR)
    edits = []
    for section in records:
        values = {record.id: {_bare(item) for value in record.fields.values() for item in _items(value)} - {""} for record in section.records}
        shown = {record.id: values[record.id] | {_bare(key + item) for key, value in record.fields.items() for item in _items(value) if _bare(item)} for record in section.records}
        for record in section.records:
            for node in tagged.get(record.id, []):
                text = _bare(_text(doc, node))
                owners = [other for other in section.records if other.id != record.id and text in shown[other.id]]
                if owners and not any(value in text for value in values[record.id]):
                    foreign_field = FIELD_ATTR in node.attrs and not any(node.attrs[FIELD_ATTR] in owner.fields for owner in owners)
                    edits.append(_untag(html, node, (RECORD_ATTR, FIELD_ATTR) if foreign_field else (RECORD_ATTR,)))
                    repairs.append(f"tagged: dropped misplaced record id {record.id}")
    return _apply(html, edits)


def _lead_node(doc: _Doc, section: RecordSection, ids: set[str]) -> _Node | None:
    """The last element of the page's lead text, where a first section without a home of its own is shown."""
    leads = {_squash(value) for record in section.records for key, value in record.fields.items() if key == "body" and isinstance(value, str)}
    foreign = ids - {record.id for record in section.records}
    eligible = [
        node
        for node in doc.nodes
        if node.tag in ("h1", "p", "h2", "div")
        and not any(
            other.tag in _CHROME or other.tag in ("a", "button", "table") or other.attrs.get(SECTION_ATTR, section.id) != section.id or other.attrs.get(RECORD_ATTR) in foreign
            for other in [node, *node.ancestors()]
        )
    ]
    heading = next((node for node in eligible if node.tag == "h1"), None)
    matches = [node for node in eligible if node.tag != "h1" and _squash(_text(doc, node)) in leads]
    if heading is None:
        return matches[0] if matches else None
    home = next((node for node in heading.ancestors() if node.tag in ("section", "article")), None)
    unboxed, home = home is None, home or heading.parent
    near = [node for node in matches if any(other is home for other in node.ancestors()) and not (unboxed and any(other.tag in ("section", "article") for other in node.ancestors()))]
    return max([heading, *near], key=lambda node: node.end)


def _anchor_edit(doc: _Doc, element: _Node, value: str, is_field: bool) -> tuple[bool, tuple[int, int, str] | None]:
    anchors = []
    live = []
    pending = [(element, any(ancestor.tag == "a" for ancestor in element.ancestors()))]
    while pending:
        node, inside = pending.pop(0)
        if node.tag == "a":
            anchors.append((node, doc.html[node.start:node.open_end]))
            if not inside:
                live.append(anchors[-1])
        pending[0:0] = [(child, inside or node.tag == "a") for child in node.children]
    key = _url_key(value)
    if any(key in _url_index(tag).absolute for _, tag in live):
        return True, None
    target = next((anchor for anchor in anchors if key in _url_index(anchor[1]).broken), anchors[0] if is_field and element.tag == "a" else None)
    if target is None:
        return False, None
    node, tag = target
    href = f'href="{escape(value, quote=True)}"'
    if _HREF_RE.search(tag):
        return True, (node.start, node.open_end, _HREF_RE.sub(lambda _: href, tag, count=1))
    return True, (node.start, node.open_end, tag[: 1 + len(node.tag)] + " " + href + tag[1 + len(node.tag):])


def _overwrite(doc: _Doc, element: _Node, key: str, value: str) -> tuple[int, int, str] | None:
    if element.tag in _VOID:
        return None
    if _is_url(value):
        handled, edit = _anchor_edit(doc, element, value, True)
        if handled:
            return edit
    text = extract_visible_text(doc.inner(element))
    if element.children or _squash(text) == _squash(value):
        return None
    labelled = _LABELLED_VALUE_RE.match(text)
    if labelled and _squash(labelled.group(1)) == _squash(key):
        if _squash(labelled.group(2)) == _squash(value):
            return None
        return element.open_end, element.close_start, f"{escape(labelled.group(1).strip())}: {escape(value)}"
    return element.open_end, element.close_start, escape(value)


def _section_styles(doc: _Doc, section: RecordSection, skip: str) -> dict[str, _Node]:
    tagged = doc.tagged(RECORD_ATTR)
    styles: dict[str, _Node] = {}
    for record in section.records:
        if record.id == skip:
            continue
        for node in tagged.get(record.id, [])[:1]:
            for key, field_node in doc.fields_of(node).items():
                styles.setdefault(key, field_node)
    return styles


def _section_item(doc: _Doc, section: RecordSection) -> _Node | None:
    """The element holding a section's only record when the page tagged it with the section id."""
    if len(section.records) != 1:
        return None
    for node in doc.tagged(RECORD_ATTR).get(section.id, []):
        if node.tag != "a" and not any(other.tag in _CHROME for other in [node, *node.ancestors()]):
            return node
    return None


def _field_row(node: _Node, fields: dict[str, _Node]) -> _Node:
    parent = next((field.parent for field in fields.values()), node)
    row = parent if all(parent.start <= field.start and field.end <= parent.end for field in fields.values()) else node
    while row is not node and any(other.tag in _HEADINGS and other.start >= node.start for other in [row, *row.ancestors()]):
        row = row.parent
    return row


def _names(doc: _Doc, node: _Node, anchor: str) -> bool:
    """Whether the element is an entry for the anchor rather than prose that mentions it."""
    if node.tag in _SELF_SUFFICIENT:
        return True
    for other in node.descendants():
        text = _squash(extract_visible_text(doc.inner(other)))
        if text == anchor or (anchor in text and (other.tag in _HEADINGS or FIELD_ATTR in other.attrs)):
            return True
    return False


def _home(doc: _Doc, section: RecordSection) -> _Node | None:
    """The section's element, or the one around it when the match is only a heading wrapper or an anchor target."""
    node = _find_section(doc, section)
    if node is None:
        return None
    enclosing = next((other for other in [node, *node.ancestors()] if other.tag in ("section", "article")), None)
    if enclosing is not None:
        return enclosing
    while node is not None and _squash(extract_visible_text(doc.inner(node))) in ("", _squash(section.heading)):
        node = node.parent
    return None if node is None or node.tag in ("#root", "html", "body", "main") else node


def _locate(doc: _Doc, section: RecordSection, record: BriefRecord, freedom: ContentFreedom) -> _Node | None:
    node = _locate_by(doc, section, record, freedom, _ANCHOR_KEYS, needs_date=True)
    if node is None and all(isinstance(record.fields.get(key), str) for key in ("date", "title", "text")):
        node = _locate_by(doc, section, record, freedom, ("text",), needs_date=True)
    return node or _locate_by(doc, section, record, freedom, _ANCHOR_KEYS)


def _locate_by(doc: _Doc, section: RecordSection, record: BriefRecord, freedom: ContentFreedom, keys: tuple[str, ...], needs_date: bool = False) -> _Node | None:
    anchor = next((_squash(value) for key in keys for value in [record.fields.get(key)] if isinstance(value, str) and _squash(value)), None)
    if anchor is None:
        return None
    scope = doc.main() or doc.root
    facts = [(key, value) for key, value in record.fields.items() if isinstance(value, str) and _is_fact(key, value) and not _is_prose(key, value, freedom, "date" in record.fields)]
    date = record.fields.get("date")
    home = _home(doc, section) if isinstance(date, str) else None
    others = [value for _, value in facts if value != date and _squash(value) != anchor]
    best: tuple[int, int, _Node] | None = None
    for node in scope.descendants():
        if node.tag not in _CONTAINERS or RECORD_ATTR in node.attrs:
            continue
        if any(RECORD_ATTR in other.attrs for other in node.ancestors()) or any(RECORD_ATTR in other.attrs for other in node.descendants()):
            continue
        fragment = doc.fragment(node)
        if anchor not in _squash(unescape(_TAG_RE.sub("", fragment))):
            continue
        view = _view(fragment)
        if anchor not in view.squashed or (view.squashed == anchor and node.tag not in _SELF_SUFFICIENT):
            continue
        if isinstance(date, str) and not _present(date, view):
            if needs_date or (others and date_keys(view.visible) and not any(_present(value, view) for value in others)):
                continue
            if not (_names(doc, node, anchor) if home is None else home.start <= node.start and node.end <= home.end):
                continue
        score = sum(1 for _, value in facts if _present(value, view))
        candidate = (-score, node.end - node.start, node)
        if best is None or candidate[:2] < best[:2]:
            best = candidate
    return best[2] if best else None


def _find_section(doc: _Doc, section: RecordSection) -> _Node | None:
    heading = _squash(section.heading)
    for node in doc.nodes:
        if node.attrs.get(SECTION_ATTR) == section.id or node.attrs.get("id") == section.id:
            return node
    if not heading:
        return None
    for node in doc.nodes:
        if node.tag in _HEADINGS and _squash(extract_visible_text(doc.inner(node))) == heading:
            return next((ancestor for ancestor in node.ancestors() if ancestor.tag in _SECTION_TAGS), None)
    return None


def _new_section_edit(doc: _Doc, section: RecordSection, inner: str) -> tuple[int, int, str]:
    heading = f"<h2>{escape(section.heading)}</h2>" if section.heading else ""
    markup = f'<section id="{escape(section.id, quote=True)}" {SECTION_ATTR}="{escape(section.id, quote=True)}">{heading}<ul>{inner}</ul></section>'
    main = doc.main()
    if main is not None:
        footer = next((child for child in main.children if child.tag == "footer"), None)
        position = footer.start if footer is not None else main.close_start
    else:
        footer = next((node for node in doc.nodes if node.tag == "footer"), None)
        body = next((node for node in doc.nodes if node.tag == "body"), None)
        position = footer.start if footer is not None else body.close_start if body is not None else len(doc.html)
    return position, position, markup


def _content_chars(doc: _Doc) -> int:
    main = doc.main()
    if main is not None:
        return len(_squash(extract_visible_text(doc.inner(main))))
    scope = next((node for node in doc.nodes if node.tag == "body"), doc.root)
    chrome = [(node.start - scope.open_end, node.end - scope.open_end, "") for node in scope.descendants() if node.tag in _CHROME]
    return len(_squash(extract_visible_text(_apply(doc.inner(scope), chrome))))


def _text(doc: _Doc, node: _Node) -> str:
    return " ".join(extract_visible_text(doc.inner(node)).split())


def _shortens(part: str, member: str) -> bool:
    if part.casefold() == member.casefold():
        return True
    if re.fullmatch(r"[A-Z]{2,}", part) and not member.isupper() and part == "".join(char for char in member if char.isupper()):
        return True
    words = iter(word.strip("()") for word in member.casefold().split())
    wanted = [word.strip("()") for word in part.casefold().split()]
    return bool(wanted) and wanted[0] == next(words, None) and all(word in words for word in wanted[1:])


def _pair(parts: list[str], members: list[str]) -> list[int] | None:
    """The member each part stands for, when the parts are a shortened form of the list."""
    if len(parts) < max(2, (len(members) + 1) // 2) or len(parts) > len(members):
        return None
    found: list[int | None] = [next((index for index, member in enumerate(members) if member.casefold() == part.casefold()), None) for part in parts]
    for position, part in enumerate(parts):
        if found[position] is None:
            found[position] = next((index for index, member in enumerate(members) if index not in found and _shortens(part, member)), None)
    return None if None in found or len(set(found)) != len(found) else found


def _list_scope(doc: _Doc, section: RecordSection, headings: set[str]) -> _Node | None:
    node = _find_section(doc, section)
    if node is None:
        return None
    others = headings - {_squash(section.heading), ""}
    while node.parent is not None and node.parent.tag not in ("#root", "html", "body", "main"):
        levels = [other.tag for other in [node, *node.descendants()] if other.tag in _HEADINGS]
        outside = [other for other in node.parent.descendants() if other.tag in _HEADINGS and not node.start <= other.start < node.end]
        if any((levels and other.tag < min(levels)) or ((not levels or other.tag <= min(levels)) and any(name in _squash(_text(doc, other)) for name in others)) for other in outside):
            break
        node = node.parent
    return node


def _chip_leaf(doc: _Doc, chip: _Node) -> _Node | None:
    while chip.children:
        shown = [child for child in chip.children if _text(doc, child)]
        if len(shown) != 1 or _text(doc, shown[0]) != _text(doc, chip):
            return None
        chip = shown[0]
    return chip


def _chip_copy(doc: _Doc, chip: _Node, leaf: _Node, member: str, chips: list[_Node]) -> str:
    copy = doc.html[chip.start:leaf.open_end] + escape(member) + doc.html[leaf.close_start:chip.end]
    fragments = [doc.fragment(other) for other in chips]
    common = set.intersection(*[{name for match in _CLASS_RE.finditer(fragment) for name in match.group(match.lastindex).split()} for fragment in fragments])
    copy = _CLASS_RE.sub(lambda match: f'class="{" ".join(name for name in match.group(match.lastindex).split() if name in common)}"', copy)
    copy = _STYLE_RE.sub(lambda match: match.group(0) if all(match.group(0) in fragment for fragment in fragments) else "", copy)
    return _CLONE_DROP_RE.sub("", copy)


def _slash_members(part: str, members: list[str]) -> list[int] | None:
    """The members a chip such as `HTML/JS` merges, when every side of the slash names a different one."""
    pieces = [piece.strip() for piece in part.split("/")]
    if len(pieces) < 2 or not all(pieces) or any(member.casefold() == part.casefold() for member in members):
        return None
    found = []
    for piece in pieces:
        matches = [index for index, member in enumerate(members) if member.casefold() == piece.casefold()]
        matches = matches or [index for index, member in enumerate(members) if _shortens(piece, member)]
        if len(matches) != 1:
            return None
        found.append(matches[0])
    return found if len(set(found)) == len(found) else None


def _chip_edits(doc: _Doc, chips: list[_Node], leaves: list[_Node], groups: list[list[int]], members: list[str]) -> list[tuple[int, int, str]] | None:
    edits = [(leaf.open_end, leaf.close_start, escape(members[group[0]])) for leaf, group in zip(leaves, groups) if len(group) == 1 and _text(doc, leaf).casefold() != members[group[0]].casefold()]
    gap = doc.html[chips[0].end:chips[1].start]
    gap = "" if gap.strip() else gap
    plain = [position for position, chip in enumerate(chips) if not any(node.tag in _UNCLONABLE for node in [chip, *chip.descendants()])]
    closed = all(chip.end > chip.close_start for chip in chips)
    for position, group in enumerate(groups):
        if len(group) == 1:
            continue
        if position not in plain or not closed:
            return None
        copies = [_chip_copy(doc, chips[position], leaves[position], members[index], chips) for index in group]
        edits.append((chips[position].start, chips[position].end, gap.join(copies)))
    found = [index for group in groups for index in group]
    added: dict[int, str] = {}
    for index, member in enumerate(members):
        if index in found:
            continue
        if not plain or not closed:
            return None
        after = max((position for position, group in enumerate(groups) if min(group) < index), key=lambda position: max(groups[position]), default=None)
        donor = after if after in plain else plain[-1]
        copy = _chip_copy(doc, chips[donor], leaves[donor], member, chips)
        position = chips[0].start if after is None else chips[after].end
        added[position] = added.get(position, "") + (copy + gap if after is None else gap + copy)
    return edits + [(position, position, markup) for position, markup in added.items()]


def _direct_text(doc: _Doc, node: _Node) -> str:
    pieces, position = [], node.open_end
    for child in node.children:
        pieces.append(doc.html[position:child.start])
        position = child.end
    pieces.append(doc.html[position:node.close_start])
    return " ".join(extract_visible_text(" ".join(pieces)).split())


def _is_running_text(doc: _Doc, node: _Node) -> bool:
    text = _text(doc, node)
    return bool(_squash(_direct_text(doc, node))) and (text.endswith((".", "!", "?")) or bool(_PREDICATE_RE.search(text)))


def _in_sentence(doc: _Doc, node: _Node) -> bool:
    if node.tag not in _INLINE or node.parent is None:
        return False
    around = _direct_text(doc, node.parent)
    return bool(_squash(around)) and not around.endswith(":")


def _shown_outside(doc: _Doc, scope: _Node, node: _Node, members: list[str]) -> bool:
    """Whether the scope lists any of the members somewhere other than the element, prose aside."""
    for other in [scope, *scope.descendants()]:
        if node.start <= other.start < node.end or other.tag in ("script", "style"):
            continue
        text = _direct_text(doc, other)
        if not text or _is_running_text(doc, other) or (other.tag in _INLINE and _is_running_text(doc, other.parent)):
            continue
        view = _view(escape(text))
        parts = _PAGE_LIST_RE.split(text)
        if any(_part_present(member, view) or any(_shortens(part, member) for part in parts if part) for member in members):
            return True
    return False


def _repair_list(doc: _Doc, scope: _Node, key: str, value: str | list[str], record_id: str, ids: set[str], keys: set[str], lists: list[set[str]], taken: list[tuple[int, int]]) -> tuple[_Node, list[tuple[int, int, str]]] | None:
    """Edits that complete the shortened copy of a comma list the scope already shows."""
    members = [part.strip() for part in (_LIST_SPLIT_RE.split(value) if isinstance(value, str) else value) if part.strip()]
    if len(members) < 2 or any("://" in member for member in members):
        return None
    foreign = ids - {record_id}
    own = {member.casefold() for member in members}
    other_lists = [other for other in lists if other != own]
    other_keys = keys - {key}
    best = None
    for node in [scope, *scope.descendants()]:
        if any(other.tag in _CHROME or other.tag in _HEADINGS or other.attrs.get(RECORD_ATTR) in foreign or other.attrs.get(FIELD_ATTR) in other_keys for other in [node, *node.ancestors()]):
            continue
        if any(other.attrs.get(RECORD_ATTR) in foreign or other.attrs.get(FIELD_ATTR) in other_keys for other in node.descendants()):
            continue
        if any(start < node.end and end > node.start for start, end in taken) or _in_sentence(doc, node):
            continue
        if not node.children:
            text = _text(doc, node)
            parts = [part for part in _PAGE_LIST_RE.split(text) if part]
            found = _pair(parts, members)
            if found is None or node.tag in _VOID:
                continue
            edits = [(node.open_end, node.close_start, escape(value if isinstance(value, str) else ", ".join(value)))]
        else:
            chips = [child for child in node.children if _squash(_text(doc, child))]
            leaves = [_chip_leaf(doc, chip) for chip in chips]
            if len(chips) < 2 or None in leaves or _squash(_text(doc, node)) != _squash("".join(_text(doc, chip) for chip in chips)):
                continue
            parts = [_text(doc, leaf) for leaf in leaves]
            merged = [_slash_members(part, members) for part in parts]
            found = _pair([name for part, group in zip(parts, merged) for name in ([part] if group is None else [members[index] for index in group])], members)
            if found is None:
                continue
            remaining = iter(found)
            edits = _chip_edits(doc, chips, leaves, [[next(remaining) for _ in group or [0]] for group in merged], members)
        if not edits or {part.casefold() for part in parts} in other_lists or _shown_outside(doc, scope, node, [member for index, member in enumerate(members) if index not in found]):
            continue
        if best is None or len(found) > best[0]:
            best = len(found), node, edits
    return best[1:] if best else None


def _inject(doc: _Doc, section: RecordSection, record: BriefRecord, freedom: ContentFreedom, repairs: list[str], ids: set[str], headings: set[str], keys: set[str], lists: list[set[str]], first: bool) -> str:
    page = doc.page
    missing = [(key, value) for key, value in record.fields.items() if _missing(key, value, freedom, page, page, "date" in record.fields)]
    if not missing:
        return doc.html
    scope = _list_scope(doc, section, headings)
    if scope is not None:
        fixes: list[tuple[_Node, list[tuple[int, int, str]]]] = []
        for key, value in missing:
            fix = _repair_list(doc, scope, key, value, record.id, ids, keys, lists, [(node.start, node.end) for node, _ in fixes])
            if fix is None:
                break
            fixes.append(fix)
        if len(fixes) == len(missing):
            repairs.append(f"fallback: completed list of record {record.id}")
            return _apply(doc.html, [edit for _, edits in fixes for edit in edits])
    tagged = doc.tagged(RECORD_ATTR)
    styles = _section_styles(doc, section, record.id)
    siblings = [node for other in section.records if other.id != record.id for node in tagged.get(other.id, [])[:1]]
    if siblings:
        sibling = max(siblings, key=lambda node: node.end)
        markup = _record_markup(record, styles, sibling.tag, _attrs(sibling), _table_headers(sibling, doc))
        edit = (sibling.end, sibling.end, markup)
        repairs.append(f"fallback: injected record {record.id}")
        return _apply(doc.html, [edit])
    markup = _record_markup(record, styles, "li", "")
    container = _find_section(doc, section)
    if container is not None:
        repairs.append(f"fallback: injected record {record.id}")
        return _apply(doc.html, [(container.close_start, container.close_start, f"<ul>{markup}</ul>")])
    lead = _lead_node(doc, section, ids) if first and any(isinstance(value, str) and _is_labelled_fact(key, value) for key, value in record.fields.items()) else None
    if lead is not None:
        repairs.append(f"fallback: injected record {record.id}")
        return _apply(doc.html, [(lead.end, lead.end, f"<ul>{markup}</ul>")])
    if freedom not in ("low", "medium") and _content_chars(doc) >= _SUBSTANTIAL_PAGE_CHARS:
        repairs.append(f"skipped: no section for record {record.id}")
        return doc.html
    repairs.append(f"fallback: created section {section.id} for record {record.id}")
    return _apply(doc.html, [_new_section_edit(doc, section, markup)])


def _shown_around(doc: _Doc, section: RecordSection, record: BriefRecord, node: _Node, freedom: ContentFreedom, ids: set[str], headings: set[str]) -> set[str]:
    """The keys a record tagged on one of its own fields already shows beside that element."""
    foreign = ids - {record.id}
    own = {_squash(item) for value in record.fields.values() for item in _items(value)}
    rivals = [item for other in section.records if other.id != record.id for key, value in other.fields.items() for item in _items(value) if _is_fact(key, item) and _squash(item) not in own]
    scope = _list_scope(doc, section, headings)
    area = node
    row = node.parent
    if node.tag in ("td", "th") and row is not None and row.tag == "tr" and not any(inner.attrs.get(RECORD_ATTR) in foreign for inner in [row, *row.descendants()]):
        area = row
    for other in area.ancestors():
        if area.tag in ("section", "article") or other.tag in ("#root", "html", "body", "main"):
            break
        if scope is not None and not (scope.start <= other.start and other.end <= scope.end):
            break
        if any(inner.attrs.get(RECORD_ATTR) in foreign for inner in [other, *other.descendants()]):
            break
        view = _view(doc.fragment(other))
        if any(_present(item, view) for item in rivals):
            break
        area = other
    end = area.end
    if area is node and node.parent is not None:
        for sibling in node.parent.children:
            if sibling.start < node.end:
                continue
            described = node.tag in ("dt", "dd") and sibling.tag == "dd"
            if (FIELD_ATTR not in sibling.attrs and not described) or RECORD_ATTR in sibling.attrs:
                break
            end = sibling.end
    view = _view(doc.html[area.start:end])
    titles = {_squash(_text(doc, other)) for other in doc.nodes if other.tag == "h1"}
    return {
        key
        for key, value in record.fields.items()
        if not _missing(key, value, freedom, view, doc.page, "date" in record.fields) or (isinstance(value, str) and _squash(value) in titles)
    }


def _span(cell: _Node, name: str) -> int:
    value = cell.attrs.get(name, "").strip()
    return int(value) if value.isdigit() else 1


def _row_widths(table: _Node) -> dict[int, int]:
    """The columns each row of the table fills, counting spans, keyed by where the row starts."""
    widths: dict[int, int] = {}
    carried: list[tuple[int, int]] = []
    for row in table.descendants():
        if row.tag != "tr" or next(other for other in row.ancestors() if other.tag == "table") is not table:
            continue
        cells = [child for child in row.children if child.tag in ("td", "th")]
        widths[row.start] = sum(columns for _, columns in carried) + sum(_span(cell, "colspan") for cell in cells)
        carried = [(rows - 1, columns) for rows, columns in carried if rows > 1]
        carried += [(_span(cell, "rowspan") - 1, _span(cell, "colspan")) for cell in cells if _span(cell, "rowspan") > 1]
    return widths


def _beside_cell(doc: _Doc, cell: _Node, tail: list[tuple[str, list[str], bool]], ids: set[str], shown: set[str]) -> tuple[int, int, str]:
    """Where the fields missing beside a tagged cell go without changing the table's column count."""
    body = "<br>".join(_field_markup(key, items, is_list, None, "td", shown) for key, items, is_list in tail)
    cells = [child for child in cell.parent.children if child.tag in ("td", "th")]
    others = [other for other in cells if other is not cell and not any(inner.attrs.get(RECORD_ATTR) in ids for inner in [other, *other.descendants()])]
    free = [other for other in others if FIELD_ATTR not in other.attrs]
    if not free:
        table = next((other for other in cell.ancestors() if other.tag == "table"), None)
        widths = {} if table is None else _row_widths(table)
        if widths and widths[cell.parent.start] < max(widths.values()):
            return cells[-1].end, cells[-1].end, f"<td>{body}</td>"
    host = (free or others or [cell])[-1]
    return host.close_start, host.close_start, ("<br>" if _text(doc, host) else "") + body


def _beside_field(doc: _Doc, node: _Node, tail: list[tuple[str, list[str], bool]], styles: dict[str, _Node], ids: set[str], shown: set[str]) -> tuple[int, int, str]:
    """Where the fields missing from an element that is itself one field go, so none joins its text."""
    if node.tag in ("td", "th") and node.parent is not None and node.parent.tag == "tr":
        return _beside_cell(doc, node, tail, ids, shown)
    if node.tag in ("li", "dd", "dt"):
        tag = "li" if node.tag == "li" else "dd"
        attrs = _attrs(node) if tag == node.tag else ""
        entries = []
        for key, items, is_list in tail:
            field = f' {FIELD_ATTR}="{escape(key, quote=True)}"'
            text = key if _is_label_key(key) and not is_list else None
            value = ", ".join(_item_markup(item, text) for item in items)
            prefix = _label_prefix(key, items, is_list, shown)
            entries.append(f"<{tag}{attrs}>{prefix}<span{field}>{value}</span></{tag}>" if prefix else f"<{tag}{attrs}{field}>{value}</{tag}>")
        return node.end, node.end, "".join(entries)
    markup = "".join(_field_markup(key, items, is_list, styles.get(key), node.tag, shown) for key, items, is_list in tail)
    if node.tag == "tr":
        return node.close_start, node.close_start, markup
    return node.end, node.end, (" " if node.tag in _INLINE else "") + markup


def _sync_record(html: str, section: RecordSection, record: BriefRecord, freedom: ContentFreedom, repairs: list[str], ids: set[str], headings: set[str], keys: set[str], lists: list[set[str]], first: bool) -> str:
    doc = _Doc(html)
    tagged = doc.tagged(RECORD_ATTR).get(record.id, [])
    node = tagged[0] if tagged else None
    by_section = node is None
    if node is None:
        node = _section_item(doc, section)
    located = node
    if node is None:
        node = _locate(doc, section, record, freedom)
        if node is None:
            return _inject(doc, section, record, freedom, repairs, ids, headings, keys, lists, first)
    fields = doc.fields_of(node)
    row = _field_row(node, fields) if by_section and located is not None else node
    labels = {key for key, value in record.fields.items() if key in fields and _is_label(doc, fields[key], key, value)}
    overwrites = {
        key: _overwrite(doc, fields[key], key, value)
        for key, value in record.fields.items()
        if key in fields and key not in labels and isinstance(value, str) and _is_fact(key, value) and not _is_prose(key, value, freedom, "date" in record.fields)
    }
    claimed = {edit[:2] for edit in overwrites.values() if edit is not None}
    loose: dict[str, tuple[int, int, str]] = {}
    shown = _shown_around(doc, section, record, node, freedom, ids, headings) if FIELD_ATTR in node.attrs else set()
    for key, value in record.fields.items():
        if (key in fields and key not in labels) or key in shown or not isinstance(value, str) or not _is_url(value) or not _is_fact(key, value):
            continue
        _, edit = _anchor_edit(doc, node, value, False)
        if edit is not None and edit[:2] not in claimed:
            claimed.add(edit[:2])
            loose[key] = edit
    shifted = [(edit[0] - node.start, edit[1] - node.start, edit[2]) for edit in [*overwrites.values(), *loose.values()] if edit is not None]
    view = _view(_apply(doc.fragment(node), shifted))
    styles = _section_styles(doc, section, record.id)
    prefix = "tagged" if located is not None else "fallback"
    edits: list[tuple[int, int, str]] = []
    tail: list[tuple[str, list[str], bool]] = []
    used: list[tuple[int, int]] = []
    notes: list[str] = []
    for key, value in record.fields.items():
        element = fields.get(key)
        is_list = isinstance(value, list)
        if key in loose:
            edits.append(loose[key])
            notes.append(f"{prefix}: overwrote {record.id}.{key}")
            continue
        if key in overwrites:
            edit = overwrites[key]
            if edit is not None:
                edits.append(edit)
                notes.append(f"{prefix}: overwrote {record.id}.{key}")
                continue
            if not element.children:
                continue
        if element is None and key in shown:
            continue
        missing = _missing(key, value, freedom, view, doc.page, "date" in record.fields)
        if not missing:
            continue
        completed = _repair_list(doc, node, key, value, record.id, ids, keys, lists, [*claimed, *[edit[:2] for edit in edits], *used])
        if completed is not None:
            used.append((completed[0].start, completed[0].end))
            edits.extend(completed[1])
            notes.append(f"{prefix}: completed {record.id}.{key}")
            continue
        if key in labels:
            entries = [(key, [item], False) for item in missing]
            if is_list and element.tag not in _ENTRY_TAGS:
                inline = element.tag in _INLINE or element.parent.tag == "p"
                entries = [(key, [", ".join(missing)], False)] if inline and not any(map(_is_url, missing)) else [(key, missing, True)]
            edits.append(_beside_field(doc, element, entries, {}, ids - {record.id}, {_key_name(key)}))
        elif element is not None and is_list and (element.children or element.tag in ("ul", "ol")):
            edits.append((element.close_start, element.close_start, _list_entries(missing, element)))
        elif element is not None and is_list:
            anchor = element.parent if element.parent is not node and element.parent.tag == "li" else element
            siblings = [_field_markup(key, [item], False, element, node.tag) for item in missing]
            if anchor is not element:
                siblings = [f"<li{_attrs(anchor)}>{sibling}</li>" for sibling in siblings]
            separator = "" if anchor is not element else " "
            edits.append((anchor.end, anchor.end, "".join(f"{separator}{sibling}" for sibling in siblings)))
        else:
            tail.append((key, missing if is_list else [missing[0]], is_list))
        notes.append(f"{prefix}: appended {record.id}.{key}")
    if tail:
        named = _shown_labels(doc, row, [key for key, _, _ in tail])
        if FIELD_ATTR in row.attrs:
            edits.append(_beside_field(doc, row, tail, styles, ids - {record.id}, named))
        else:
            separator = " " if row.tag in _INLINE and _text(doc, row) else ""
            edits.append((row.close_start, row.close_start, separator + "".join(_field_markup(key, items, is_list, styles.get(key), row.tag, named) for key, items, is_list in tail)))
    if not edits:
        return html
    if located is None:
        position = node.start + 1 + len(node.tag)
        edits.append((position, position, f' {RECORD_ATTR}="{escape(record.id, quote=True)}"'))
    repairs.extend(notes)
    return _apply(html, edits)


def sync_brief_records(html: str, records: list[RecordSection], freedom: ContentFreedom) -> tuple[str, list[str]]:
    """Make the page carry every brief record, verbatim where it states a fact.

    A record element tagged `data-wra-record` has its tagged fact fields
    overwritten and its missing fields appended; a record the page lost is
    injected beside its tagged siblings or into its section. A lost section is
    created inside `<main>` only when the page is near-empty or freedom is low or
    medium; otherwise it is skipped and reported as `skipped:`. Prose fields are only restored when none of their
    key words is on the page, the same test the fact-loss check applies.
    """
    if not records:
        return html, []
    repairs: list[str] = []
    ids = {record.id for section in records for record in section.records}
    html = _strip_duplicate_ids(_untag_headings(html, ids | {section.id for section in records}), ids, repairs)
    html = _untag_misplaced(html, records, repairs)
    headings = {_squash(section.heading) for section in records}
    keys = {key for section in records for record in section.records for key in record.fields}
    values = [value for section in records for record in section.records for value in record.fields.values()]
    lists = [{part.strip().casefold() for part in (_LIST_SPLIT_RE.split(value) if isinstance(value, str) else value) if part.strip()} for value in values]
    lists = [members for members in lists if len(members) > 1]
    for section in records:
        for record in section.records:
            html = _sync_record(html, section, record, freedom, repairs, ids, headings, keys, lists, section is records[0])
    return html, repairs
