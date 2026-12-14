import re
from collections import Counter
from collections.abc import Iterable

from wra.analyzer.html_parser import HTMLNode
from wra.core.models import (
    BusinessInfo,
    Button,
    Content,
    Form,
    Heading,
    Image,
    Link,
    Media,
    Metadata,
    Requirements,
    Section,
    Structure,
    Video,
)


EMAIL_RE = re.compile(r"[A-Z0-9._%+-]{1,64}@[A-Z0-9.-]{1,253}\.[A-Z]{2,63}", re.I)
PHONE_RE = re.compile(r"(?<![\d)])(?:\+\d{1,3}[\s.-]?\(?\d{1,4}\)?[\s.-]\d{3,4}[\s.-]\d{4}|\(?0\d{1,2}\)?[\s.-]?\d{3,4}[\s.-]?\d{4}|1[5-8]\d{2}[\s.-]?\d{4})(?!\d)")


def iter_nodes(root: HTMLNode) -> Iterable[HTMLNode]:
    for child in root.children:
        yield child
        yield from iter_nodes(child)


def find_nodes(root: HTMLNode, tag: str) -> list[HTMLNode]:
    return [node for node in iter_nodes(root) if node.tag == tag]


def extract_metadata(root: HTMLNode) -> Metadata:
    title_nodes = find_nodes(root, "title")
    description = None
    keywords: list[str] = []
    canonical = None
    open_graph: dict[str, str] = {}

    for node in find_nodes(root, "meta"):
        name = node.attrs.get("name", "").lower()
        property_name = node.attrs.get("property", "").lower()
        content = node.attrs.get("content", "")
        if name == "description":
            description = content
        elif name == "keywords":
            keywords = [item.strip() for item in content.split(",") if item.strip()]
        elif property_name.startswith("og:"):
            open_graph[property_name] = content

    canonical_nodes = [node for node in find_nodes(root, "link") if node.attrs.get("rel", "").lower() == "canonical"]
    if canonical_nodes:
        canonical = canonical_nodes[0].attrs.get("href") or None

    html_nodes = find_nodes(root, "html")
    language = html_nodes[0].attrs.get("lang") or None if html_nodes else None

    return Metadata(
        title=title_nodes[0].text_content() if title_nodes else None,
        description=description,
        keywords=keywords,
        language=language,
        canonical=canonical,
        open_graph=open_graph,
    )


def _link_sections(root: HTMLNode) -> dict[int, str | None]:
    order = {id(node): index for index, node in enumerate(iter_nodes(root))}
    inside_cache: dict[int, list[tuple[int, str]]] = {}

    def inside(node: HTMLNode) -> list[tuple[int, str]]:
        if id(node) not in inside_cache:
            text = node.text_content() if node is not root and len(node.tag) == 2 and node.tag[0] == "h" and "1" <= node.tag[1] <= "6" else ""
            found = [(order[id(node)], text)] if text else []
            for child in node.children:
                found += inside(child)
            inside_cache[id(node)] = found
        return inside_cache[id(node)]

    counts = Counter(text for _, text in inside(root))

    def section_of(anchor: HTMLNode, chain: tuple[HTMLNode, ...]) -> str | None:
        position = order[id(anchor)]
        fallback = None
        for ancestor in reversed(chain):
            found = inside(ancestor)
            if not found:
                continue
            texts = [text for index, text in found if index < position] or [found[0][1]]
            if fallback is None:
                fallback = texts[-1]
            for text in reversed(texts):
                if counts[text] == 1:
                    return text
        if fallback is not None:
            return fallback
        preceding = [text for index, text in inside(root) if index < position]
        return preceding[-1] if preceding else None

    sections: dict[int, str | None] = {}

    def walk(node: HTMLNode, chain: tuple[HTMLNode, ...]) -> None:
        for child in node.children:
            below = (*chain, child)
            if child.tag == "a":
                sections[id(child)] = section_of(child, below)
            walk(child, below)

    walk(root, (root,))
    return sections


def extract_content(root: HTMLNode) -> Content:
    headings = [Heading(level=int(node.tag[1]), text=node.text_content()) for node in iter_nodes(root) if len(node.tag) == 2 and node.tag[0] == "h" and "1" <= node.tag[1] <= "6"]
    paragraphs = [node.text_content() for node in find_nodes(root, "p") if node.text_content()]
    sections = _link_sections(root)
    links: list[Link] = []
    for node in find_nodes(root, "a"):
        text = node.text_content()
        label = " ".join((node.attrs.get("aria-label") or node.attrs.get("title") or "").split())
        links.append(Link(text=text, href=node.attrs.get("href") or None, label=label if label and label != text else None, section=sections[id(node)]))
    buttons: list[Button] = []
    for node in find_nodes(root, "button"):
        buttons.append(Button(text=node.text_content(), href=node.attrs.get("formaction") or None))
    for node in find_nodes(root, "a"):
        if "button" in node.attrs.get("class", "").lower():
            buttons.append(Button(text=node.text_content(), href=node.attrs.get("href") or None))
    labels = [node.text_content() for node in find_nodes(root, "label") if node.text_content()]

    lists: list[list[str]] = []
    for node in find_nodes(root, "ul") + find_nodes(root, "ol"):
        items = [child.text_content() for child in node.children if child.tag == "li" and child.text_content()]
        if items:
            lists.append(items)

    for node in find_nodes(root, "dl"):
        entries: list[str] = []
        term: str | None = None
        definitions: list[str] = []
        for child in [grandchild for child in node.children for grandchild in (child.children if child.tag == "div" else [child])]:
            if child.tag == "dt":
                if term is not None:
                    entries.append(f"{term} — {', '.join(definitions)}" if definitions else term)
                term = child.text_content() or None
                definitions = []
            elif child.tag == "dd" and term is not None:
                text = child.text_content()
                if text:
                    definitions.append(text)
        if term is not None:
            entries.append(f"{term} — {', '.join(definitions)}" if definitions else term)
        if entries:
            lists.append(entries)

    tables: list[list[list[str]]] = []
    for table in find_nodes(root, "table"):
        rows: list[list[str]] = []
        for row in find_nodes(table, "tr"):
            cells = [cell.text_content() for cell in row.children if cell.tag in {"th", "td"}]
            if any(cells):
                rows.append(cells)
        if rows:
            tables.append(rows)

    return Content(
        headings=headings,
        paragraphs=paragraphs,
        lists=lists,
        tables=tables,
        buttons=buttons,
        links=links,
        labels=labels,
        text=[node.text_content() for node in find_nodes(root, "body") if node.text_content()],
    )


def extract_structure(root: HTMLNode) -> Structure:
    forms: list[Form] = []
    for node in find_nodes(root, "form"):
        fields = []
        for field in iter_nodes(node):
            if field.tag in {"input", "select", "textarea"}:
                name = field.attrs.get("name") or field.attrs.get("id")
                if name:
                    fields.append(name)
        forms.append(Form(action=node.attrs.get("action") or None, method=node.attrs.get("method") or None, fields=fields))

    sections = [Section(tag=node.tag, text=node.text_content()) for node in iter_nodes(root) if node.tag == "section"]
    return Structure(
        header=bool(find_nodes(root, "header")),
        navigation=bool(find_nodes(root, "nav")),
        main=bool(find_nodes(root, "main")),
        sections=sections,
        articles=bool(find_nodes(root, "article")),
        aside=bool(find_nodes(root, "aside")),
        footer=bool(find_nodes(root, "footer")),
        forms=forms,
    )


def extract_media(root: HTMLNode) -> Media:
    images = [Image(src=node.attrs.get("src") or None, alt=node.attrs.get("alt") or None) for node in find_nodes(root, "img")]
    videos: list[Video] = []
    for node in find_nodes(root, "video"):
        sources = [source.attrs.get("src") for source in find_nodes(node, "source") if source.attrs.get("src")]
        videos.append(Video(src=node.attrs.get("src") or (sources[0] if sources else None), poster=node.attrs.get("poster") or None))
    urls = [image.src for image in images if image.src] + [video.src for video in videos if video.src]
    icons = [node.attrs.get("class", "") for node in iter_nodes(root) if "icon" in node.attrs.get("class", "").lower()]
    return Media(images=images, videos=videos, icons=icons, urls=urls)


def extract_business_info(root: HTMLNode, content: Content) -> BusinessInfo:
    text = " ".join(content.text)
    emails = sorted(set(EMAIL_RE.findall(text)))
    phones = sorted(set(PHONE_RE.findall(text)))
    addresses = [node.text_content() for node in find_nodes(root, "address") if node.text_content()]
    cta = [button.text for button in content.buttons if button.text]
    return BusinessInfo(
        contact=emails + phones,
        address=addresses[0] if addresses else None,
        email=emails,
        phone=phones,
        cta=cta,
    )


def extract_requirements(content: Content, media: Media) -> Requirements:
    must_preserve = [heading.text for heading in content.headings if heading.text]
    must_preserve.extend(button.text for button in content.buttons if button.text)
    must_preserve.extend(image.alt for image in media.images if image.alt)
    return Requirements(must_preserve=must_preserve)
