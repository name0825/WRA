import re
from html.parser import HTMLParser

_FONT_HREF_RE = re.compile(r"fonts\.googleapis\.com|fonts\.gstatic\.com|pretendard", re.IGNORECASE)
_TAILWIND_SRC_RE = re.compile(r"tailwindcss", re.IGNORECASE)
_UTILITY_RE = re.compile(
    r"^(?:[a-z0-9-]+:)*-?(?:flex|grid|block|inline-flex|inline-block|hidden|relative|absolute|fixed|sticky|container|"
    r"(?:p|px|py|pt|pb|pl|pr|m|mx|my|mt|mb|ml|mr|gap|space-x|space-y|w|h|min-w|max-w|min-h|max-h|text|bg|border|rounded|"
    r"font|leading|tracking|items|justify|shadow|opacity|z|top|left|right|bottom|inset|col|row|grid-cols|object|overflow|ring)-[\w./\[\]%#()-]+)$"
)
_MIN_UTILITY_CLASSES = 3
_MIN_INLINE_STYLED_ELEMENTS = 5


class _StyleScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.author_css = False
        self.tailwind_script = False
        self.utility_classes: set[str] = set()
        self.inline_styled = 0
        self._style_attrs: dict[str, str | None] | None = None
        self._style_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "style":
            self._style_attrs = values
            self._style_text = []
        elif tag == "link":
            if "stylesheet" in (values.get("rel") or "").lower() and not _FONT_HREF_RE.search(values.get("href") or ""):
                self.author_css = True
        elif tag == "script":
            if _TAILWIND_SRC_RE.search(values.get("src") or ""):
                self.tailwind_script = True
        if ":" in (values.get("style") or ""):
            self.inline_styled += 1
        self.utility_classes.update(token for token in (values.get("class") or "").split() if _UTILITY_RE.match(token))

    def handle_data(self, data: str) -> None:
        if self._style_attrs is not None:
            self._style_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "style" or self._style_attrs is None:
            return
        attrs, text = self._style_attrs, "".join(self._style_text)
        self._style_attrs = None
        if "data-wra-repair" in attrs or attrs.get("id") == "wra-theme":
            return
        if "{" in text:
            self.author_css = True


def find_missing_stylesheet(html: str) -> list[str]:
    """Report a generated page that carries no CSS of its own.

    WRA's own injected `<style>` blocks (the theme tokens and the repair
    passes) are not the model's work, so a page whose only styling is those is
    a body-only fragment: it validates as HTML and renders as unstyled text.
    A framework stylesheet link, authored rules, enough inline styling, or a
    Tailwind script paired with utility classes all count as styled.
    """
    scan = _StyleScan()
    scan.feed(html)
    if scan.author_css or scan.inline_styled >= _MIN_INLINE_STYLED_ELEMENTS:
        return []
    if scan.tailwind_script and len(scan.utility_classes) >= _MIN_UTILITY_CLASSES:
        return []
    return ["generated page has no CSS of its own: no <style> rules, no stylesheet link, and no framework utility classes; write the complete stylesheet in a <style> block"]


_TAILWIND_WORDS = frozenset({
    "flex", "grid", "block", "inline", "inline-block", "inline-flex", "inline-grid", "hidden", "relative", "absolute", "fixed", "sticky", "static",
    "italic", "not-italic", "underline", "overline", "line-through", "no-underline", "uppercase", "lowercase", "capitalize", "normal-case",
    "transition", "transform", "antialiased", "subpixel-antialiased", "group", "peer", "grow", "shrink", "truncate", "sr-only", "not-sr-only",
    "isolate", "visible", "invisible", "outline", "border", "rounded", "shadow", "ring", "blur",
    "backdrop-blur", "flex-row", "flex-col", "flex-wrap", "flex-nowrap", "flex-1", "flex-auto", "flex-none", "pointer-events-none", "pointer-events-auto",
})
_TAILWIND_PREFIXES = (
    "p", "px", "py", "pt", "pb", "pl", "pr", "ps", "pe", "m", "mx", "my", "mt", "mb", "ml", "mr", "ms", "me", "gap", "gap-x", "gap-y", "space-x", "space-y",
    "w", "h", "size", "min-w", "max-w", "min-h", "max-h", "text", "bg", "border", "rounded", "font", "leading", "tracking", "items", "justify", "content",
    "place", "self", "order", "basis", "grow", "shrink", "flex", "shadow", "opacity", "z", "top", "left", "right", "bottom", "start", "end", "inset", "col",
    "row", "grid-cols", "grid-rows", "grid-flow", "auto-cols", "auto-rows", "object", "overflow", "overscroll", "ring", "outline", "divide", "list", "animate",
    "duration", "ease", "delay", "transition", "scale", "rotate", "translate", "skew", "origin", "cursor", "select", "whitespace", "break", "line-clamp",
    "aspect", "columns", "from", "via", "to", "fill", "stroke", "backdrop", "blur", "brightness", "contrast", "grayscale", "drop-shadow", "saturate",
    "mix-blend", "accent", "caret", "decoration", "underline-offset", "indent", "align", "float", "clear", "box", "scroll", "snap", "touch", "will-change",
    "appearance", "sr", "underline", "pointer-events",
)
_TAILWIND_RE = re.compile(rf"^(?:{'|'.join(re.escape(word) for word in _TAILWIND_WORDS)}|(?:{'|'.join(re.escape(prefix) for prefix in _TAILWIND_PREFIXES)})-[\w./\[\]%#()'\",:=&>*+!-]+)$")
_HOOK_CLASS_RE = re.compile(r"^(?:active|js-.*|is-.*)$")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_CLASS_RE = re.compile(r"\.((?:\\.|[\w-])+)")
_CSS_UTILITY_RE = re.compile(r"@utility\s+([\w-]+)")
_MIN_UNDEFINED_CLASSES = 5
_UNDEFINED_SHARE = 0.8
_LISTED_CLASSES = 6
_LAYOUT_CLASS_RE = re.compile(r"(?:^|[-_])(?:grid|btn|button|card)s?(?:$|[-_])")
_MIN_UNSTYLED_LAYOUT_CLASSES = 2
_SELECTOR_LIST_RE = re.compile(r"([^{};]+)\{(?=([^{}]*))")
_INCIDENTAL_PROPERTY_RE = re.compile(r"(?:margin|text-decoration|font)(?:-[\w-]+)?|color|box-sizing")
_GENERIC_TAGS = frozenset({"div", "span", "a", "p"})
_COMPOUND_RE = re.compile(r"(?:\[[^\]]*\]|[^\s>+~\[\]])+")
_ATTRIBUTE_RE = re.compile(r"\[\s*([\w-]+)\s*(?:([~|^$*]?=)\s*[\"']?(.*?)[\"']?(?:\s+[iIsS])?\s*)?\]")


def _is_tailwind_utility(token: str) -> bool:
    if ":" in token and not token.startswith(("[", ".")):
        return True
    return bool(_TAILWIND_RE.match(token.lstrip("!-")))


def _element_selectors(css: str) -> list[tuple[str, list[str], list[tuple[str, str, str]]]]:
    selectors = []
    rules = [
        prelude
        for prelude, body in _SELECTOR_LIST_RE.findall(css)
        if not prelude.lstrip().startswith("@")
        and not all(_INCIDENTAL_PROPERTY_RE.fullmatch(declaration.split(":", 1)[0].strip().lower()) for declaration in body.split(";") if ":" in declaration)
    ]
    for selector in (part for prelude in rules for part in prelude.split(",")):
        compounds = _COMPOUND_RE.findall(selector)
        if not compounds or (len(compounds) > 1 and compounds[-1].lower() in _GENERIC_TAGS):
            continue
        bare = _ATTRIBUTE_RE.sub("", compounds[-1])
        if "." in bare or ":" in bare:
            continue
        tag = re.match(r"[A-Za-z][\w-]*|", bare).group().lower()
        ids = re.findall(r"#([\w-]+)", bare)
        attributes = _ATTRIBUTE_RE.findall(compounds[-1])
        if ids or attributes or tag not in ("", "html", "body"):
            selectors.append((tag, ids, attributes))
    return selectors


def _attribute_matches(actual: str | None, operator: str, expected: str) -> bool:
    if actual is None:
        return False
    if operator == "=":
        return actual == expected
    if operator == "~=":
        return expected in actual.split()
    if operator == "|=":
        return actual == expected or actual.startswith(f"{expected}-")
    if operator == "^=":
        return actual.startswith(expected)
    if operator == "$=":
        return actual.endswith(expected)
    return expected in actual


def _selector_matches(selector: tuple[str, list[str], list[tuple[str, str, str]]], tag: str, values: dict[str, str | None]) -> bool:
    name, ids, attributes = selector
    if name and name != tag:
        return False
    if any(values.get("id") != identifier for identifier in ids):
        return False
    present = {key: value or "" for key, value in values.items()}
    return all(_attribute_matches(present.get(key.lower()), operator, expected) for key, operator, expected in attributes)


class _ClassScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.linked_css = False
        self.tailwind_script = False
        self.used: set[str] = set()
        self.style_text: list[str] = []
        self.uninlined: list[tuple[str, dict[str, str | None], set[str]]] = []
        self.author_style_text: list[str] = []
        self._injected_style = False
        self._in_style = False
        self._skipped = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "style":
            self._in_style = True
            self._injected_style = "data-wra-repair" in values or values.get("id") == "wra-theme"
        elif tag == "link":
            if "stylesheet" in (values.get("rel") or "").lower() and not _FONT_HREF_RE.search(values.get("href") or ""):
                self.linked_css = True
        elif tag == "script":
            if _TAILWIND_SRC_RE.search(values.get("src") or ""):
                self.tailwind_script = True
            self._skipped += 1
        elif tag == "svg":
            self._skipped += 1
        if not self._skipped:
            classes = set((values.get("class") or "").split())
            self.used.update(classes)
            if ":" not in (values.get("style") or ""):
                self.uninlined.append((tag, values, classes))

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.style_text.append(data)
            if not self._injected_style:
                self.author_style_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False
        elif tag in ("script", "svg") and self._skipped:
            self._skipped -= 1


def find_undefined_classes(html: str) -> list[str]:
    """Report a page whose classes name rules that no `<style>` block defines.

    A page can carry inline styles or load the Tailwind script and still have
    its layout classes (`container`, `project-card`) point at nothing. The
    classes count as undefined only when they make up nearly all of the
    semantic classes used. They must also outnumber the utility classes the
    page really has, unless several grid, button or card classes sit on
    elements that no defined class, utility, inline style or tag, id or
    attribute selector reaches, so a
    utility-styled page with a few hook classes passes.
    """
    scan = _ClassScan()
    scan.feed(html)
    if scan.linked_css:
        return []
    css = _CSS_COMMENT_RE.sub("", "\n".join(scan.style_text))
    defined = {re.sub(r"\\(.)", r"\1", name) for name in _CSS_CLASS_RE.findall(css)} | set(_CSS_UTILITY_RE.findall(css))
    candidates = {token for token in scan.used if not _HOOK_CLASS_RE.match(token)}
    utilities = {token for token in candidates if scan.tailwind_script and token != "container" and token not in defined and _is_tailwind_utility(token)}
    if scan.tailwind_script and utilities and "container" in candidates:
        utilities.add("container")
    semantic = candidates - utilities
    undefined = sorted(semantic - defined)
    selectors = _element_selectors(_CSS_COMMENT_RE.sub("", "\n".join(scan.author_style_text)))
    unstyled_layout = {
        token
        for tag, values, classes in scan.uninlined
        if not classes & (defined | utilities) and not any(_selector_matches(selector, tag, values) for selector in selectors)
        for token in classes
        if token in undefined and _LAYOUT_CLASS_RE.search(token)
    }
    if len(undefined) < _MIN_UNDEFINED_CLASSES or len(undefined) < _UNDEFINED_SHARE * len(semantic):
        return []
    if len(undefined) <= len(utilities) and len(unstyled_layout) < _MIN_UNSTYLED_LAYOUT_CLASSES:
        return []
    listed = ", ".join(undefined[:_LISTED_CLASSES])
    return [f"{len(undefined)} classes used on the page have no CSS rule ({listed}); write the CSS rules for them in a <style> block"]
