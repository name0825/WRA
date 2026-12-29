import colorsys
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser

from wra.core.defects import MAX_FINDING_CHARS
from wra.core.models import FeatureModel
from wra.designer.schema import DesignSpec
from wra.validator.tokens import all_source_text

_MAX_PER_RULE = 5
_DETAIL_LIMIT = 120
_HEX_SPRAWL_LIMIT = 12
_BLUR_LIMIT_PX = 8.0
_META_TEXT_LIMIT = 80

_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{4}|[0-9a-fA-F]{3})(?![0-9a-zA-Z_-])")
_RGB_RE = re.compile(r"rgba?\(\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})")
_BLUR_RE = re.compile(r"blur\(\s*(\d+(?:\.\d+)?|\.\d+)(px|rem)\s*\)", re.IGNORECASE)
_GRADIENT_START_RE = re.compile(r"(?:linear|radial)-gradient\(", re.IGNORECASE)
_OUTLINE_OFF_RE = re.compile(r"^(?:none|0(?:px)?)(?:\s|!|$)")
_NONE_RE = re.compile(r"^none(?:\s|!|$)")
_PARENS_RE = re.compile(r"\([^()]*\)")
_SHADOW_LENGTH_RE = re.compile(r"(?<![\w#.-])(-?(?:\d*\.)?\d+)(?:px|rem|em)?(?![\w%.])")
_PRINT_BLOCK_RE = re.compile(r"@media\s+(?:only\s+)?print\s*(?:and[^{,]*)?\{", re.IGNORECASE)
_SCROLL_TARGET_TAGS = frozenset({"main", "section", "h1", "h2", "h3", "h4", "h5", "h6"})
_MAIN_ROLE_RE = re.compile(r"""\[role\s*=\s*["']?main["']?\]""")
_SELECTOR_GROUP_RE = re.compile(r":(?:is|where)\(((?:[^()]|\([^()]*\))*)\)")
_SIMPLE_SELECTOR_RE = re.compile(r"\[[^\]]*\]|::?[\w-]+(?:\([^)]*\))?|[.#]?(?:\\.|[\w-])+")
_STATE_PSEUDO_RE = re.compile(r":(?:focus-visible|focus-within|focus|hover|active)(?![\w-])")
_FOCUS_PSEUDO_RE = re.compile(r":focus(?:-visible|-within)?(?![\w-])")
_COMBINATOR_RE = re.compile(r"\s*[>+~]\s*(?![^\[]*\])|\s+(?![^\[]*\])")
_UNFOCUSABLE_RE = re.compile(r"""\[tabindex\s*=\s*["']?-1""")
_INDICATOR_PROP_RE = re.compile(
    r"box-shadow|outline(?:-style|-width)?|border(?:-(?:top|right|bottom|left|inline|block)(?:-(?:start|end))?)?(?:-(?:color|width|style))?"
    r"|background(?:-color|-image)?|text-decoration(?:-line)?|transform|opacity|top|left|clip|clip-path"
)
_HSL_RE = re.compile(
    r"hsla?\(\s*(\d+(?:\.\d+)?|\.\d+)(?:deg)?\s*[, ]\s*(\d+(?:\.\d+)?|\.\d+)%\s*[, ]\s*(\d+(?:\.\d+)?|\.\d+)%"
)
_URL_RE = re.compile(r"url\([^)]*\)", re.IGNORECASE)
_SIBLING_NOISE_RE = re.compile(r"\[[^\]]*\]|\([^()]*\)")
_META_CLASS_RE = re.compile(r"(?<![a-z])(?:meta|eyebrow|kicker|byline|caption|tagline|subtitle|overline)(?![a-z])", re.IGNORECASE)
_HANGUL_MIDDOT_RE = re.compile("(?<=[가-힣])·(?=[가-힣])")
_TAILWIND_RE = re.compile(r"""<script[^>]+src\s*=\s*["'][^"']*tailwindcss|<link[^>]+href\s*=\s*["'][^"']*tailwindcss|text/tailwindcss""", re.IGNORECASE)
_BOOTSTRAP_RE = re.compile(r"""<link[^>]+href\s*=\s*["'][^"']*bootstrap(?:\.min)?\.css""", re.IGNORECASE)
_TAILWIND_SIZED_RE = re.compile(r"(?:[\w-]+:)*(?:(?:h|size|aspect)-(?!auto$).+|absolute|fixed)")
_BOOTSTRAP_SIZED_RE = re.compile(r"h-(?:25|50|75|100)|position-(?:absolute|fixed)")
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U0001F000-\U0001F2FF⭐"
    "☀☁☔☕☎☑♈-♓♿⚓⚠⚡⚪⚫⚽⚾"
    "⛄⛅⛎⛔⛪⛲⛳⛵⛺⛽"
    "✂✅✈✉✊✋✏✨❤❌❎❓-❕❗➕-➗➰➿]"
)
_PLACEHOLDER_RE = re.compile(r"lorem ipsum|john doe|jane doe|\bAcme\b|your company", re.IGNORECASE)
_MAX_SCALE_RE = re.compile(r"maximum-scale\s*=\s*([\d.]+)")
_USER_SCALABLE_RE = re.compile(r"user-scalable\s*=\s*(\w+)")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)

_TAILWIND_VIOLETS = frozenset({
    "#6366f1", "#4f46e5", "#4338ca", "#818cf8", "#8b5cf6",
    "#7c3aed", "#6d28d9", "#a78bfa", "#a855f7", "#9333ea",
})
_TEXT_TAGS = frozenset({"a", "button", "h1", "h2", "h3", "h4", "h5", "h6"})
_CLICKABLE_TAGS = frozenset({"div", "span", "li"})
_NATIVE_CONTROLS = frozenset({"a", "button", "input", "summary"})
_META_TAGS = frozenset({"header", "footer", "small"})
_KEY_HANDLERS = ("onkeydown", "onkeypress", "onkeyup")
_KEY_EVENT_RE = re.compile(r"keydown|keyup|keypress")
_NO_KEY_HANDLER = "with onclick but no key handler"
_ARROWS = ("→", "->")
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_VOID_TAGS = frozenset("area base br col embed hr img input link meta source track wbr".split())
_HIDDEN_STYLE_RE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.IGNORECASE)
_HIDDEN_DISPLAY_RE = re.compile(r"(?:^|;)\s*display\s*:\s*none", re.IGNORECASE)
_SINGLE_SELECTOR_RE = re.compile(r"[.#][\w-]+")
_STYLE_BLOCK_RE = re.compile(r"<style([^>]*)>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
_CLOSES_P = frozenset("address article aside blockquote dd details div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main menu nav ol p pre section table ul".split())


@dataclass(frozen=True)
class CraftIssue:
    rule: str
    category: str
    detail: str
    location: str = ""
    measured: str = ""


@dataclass
class _Element:
    tag: str
    tokens: set[str]
    in_text: bool
    labelled: bool
    meta: bool
    body: bool
    named: bool


class _CraftParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.css_chunks: list[str] = []
        self.inline_styles: list[str] = []
        self.text_nodes: list[tuple[str, bool, bool]] = []
        self.element_texts: list[tuple[str, str, str, bool]] = []
        self.imgs: list[tuple[dict[str, str | None], list[set[str]]]] = []
        self.viewports: list[str] = []
        self.clickables: list[tuple[_Element, str, str | None]] = []
        self._elements: list[_Element] = []
        self.script_handles_keys = False
        self.name_tags: dict[str, set[str]] = {}
        self._skip: str | None = None
        self._stack: list[tuple[str, list[str], list[str], bool]] = []

    def _close_implied(self, name: str, boundaries: tuple[str, ...]) -> None:
        for index in range(len(self._elements) - 1, -1, -1):
            if self._elements[index].tag in boundaries:
                return
            if self._elements[index].tag == name:
                del self._elements[index:]
                return

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag in _CLOSES_P:
            self._close_implied("p", ("button", "table", "td", "th"))
        if tag == "li":
            self._close_implied("li", ("ul", "ol", "menu"))
        parent = self._elements[-1] if self._elements else None
        classes = (attr.get("class") or "").split()
        label = bool((attr.get("aria-label") or "").strip())
        element = _Element(
            tag=tag,
            tokens={tag, *(f".{name}" for name in classes)} | ({f"#{attr['id']}"} if attr.get("id") else set()),
            in_text=tag in _TEXT_TAGS or bool(parent and parent.in_text),
            labelled=(label and tag not in ("a", "button")) or bool(tag not in _TEXT_TAGS and parent and parent.in_text and parent.labelled),
            meta=tag in _META_TAGS or any(_META_CLASS_RE.search(name) for name in classes) or bool(parent and parent.meta),
            body=tag in ("p", "li") or bool(parent and parent.body),
            named=label or any((attr.get(name) or "").strip() for name in ("aria-labelledby", "title")),
        )
        if tag == "img" and (attr.get("alt") or "").strip():
            for opened in self._elements:
                opened.named = True
        style = attr.get("style")
        if style:
            self.inline_styles.append(style)
        for name in [f".{name}" for name in (attr.get("class") or "").split()] + ([f"#{attr['id']}"] if attr.get("id") else []):
            self.name_tags.setdefault(name, set()).add(tag)
        if tag in ("script", "style"):
            self._skip = tag
        elif tag == "img":
            self.imgs.append((attr, [*(opened.tokens for opened in self._elements), element.tokens]))
        elif tag == "meta" and (attr.get("name") or "").lower() == "viewport":
            self.viewports.append(attr.get("content") or "")
        role = (attr.get("role") or "").lower()
        clickable = attr.get("onclick") is not None
        if tag not in _NATIVE_CONTROLS and role == "button":
            tabindex = (attr.get("tabindex") or "").strip()
            problem = None
            if "tabindex" not in attr:
                problem = f'<{tag} role="button"> without tabindex'
            elif tabindex.startswith("-"):
                problem = f'<{tag} role="button"> not focusable (tabindex={tabindex})'
            elif clickable and not any(attr.get(name) is not None for name in _KEY_HANDLERS):
                problem = f'<{tag} role="button"> {_NO_KEY_HANDLER}'
            self.clickables.append((element, f'<{tag} role="button"> without an accessible name', problem))
        elif tag in _CLICKABLE_TAGS and clickable:
            self.clickables.append((element, "", f"<{tag}> with onclick"))
        if tag not in _VOID_TAGS:
            self._elements.append(element)
        if tag in _TEXT_TAGS:
            self._stack.append((tag, [], [], element.named))

    def handle_endtag(self, tag: str) -> None:
        if tag == self._skip:
            self._skip = None
        for index in range(len(self._elements) - 1, -1, -1):
            if self._elements[index].tag == tag:
                del self._elements[index:]
                break
        if tag not in _TEXT_TAGS:
            return
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                while len(self._stack) > index:
                    self._finalize(*self._stack.pop())
                return

    def handle_data(self, data: str) -> None:
        if self._skip == "style":
            self.css_chunks.append(data)
            return
        if self._skip:
            if self._skip == "script" and _KEY_EVENT_RE.search(data):
                self.script_handles_keys = True
            return
        element = self._elements[-1] if self._elements else None
        self.text_nodes.append((data, bool(element and element.meta), bool(element and element.body)))
        if data.strip():
            for opened in self._elements:
                opened.named = True
        for _, parts, labelled, _ in self._stack:
            parts.append(data)
            if element and element.labelled:
                labelled.append(data)

    def close(self) -> None:
        super().close()
        while self._stack:
            self._finalize(*self._stack.pop())

    def _finalize(self, tag: str, parts: list[str], labelled: list[str], named: bool) -> None:
        self.element_texts.append((tag, " ".join("".join(parts).split()), "".join(labelled), named))


def _hidden_selectors(html: str) -> set[str]:
    css = _CSS_COMMENT_RE.sub("", "\n".join(match[2] for match in _STYLE_BLOCK_RE.finditer(html) if "media=" not in match[1].lower()))
    while media := re.search(r"@media[^{]*\{", css):
        depth, end = 1, media.end()
        while end < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        css = css[:media.start()] + css[end:]
    return {
        part.strip()
        for selector, body in _innermost_rules(css)
        if _HIDDEN_DISPLAY_RE.search(body)
        for part in selector.split(",")
        if _SINGLE_SELECTOR_RE.fullmatch(part.strip())
    }


class _HeadingParser(HTMLParser):
    def __init__(self, hidden_selectors: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.headings: list[tuple[int, str]] = []
        self._hidden_selectors = hidden_selectors
        self._stack: list[tuple[str, bool]] = []
        self._open: tuple[int, list[str], int] | None = None

    def _close_implied(self, names: tuple[str, ...], boundaries: tuple[str, ...]) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] in boundaries:
                return
            if self._stack[index][0] in names:
                self._truncate(index)
                return

    def _truncate(self, depth: int) -> None:
        del self._stack[depth:]
        if self._open and depth < self._open[2]:
            self._finish()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _CLOSES_P:
            self._close_implied(("p",), ("button", "table", "td", "th"))
        if tag == "li":
            self._close_implied(("li",), ("ul", "ol", "menu"))
        if tag in _VOID_TAGS:
            return
        attr = dict(attrs)
        selectors = {f".{name}" for name in (attr.get("class") or "").split()} | {f"#{attr.get('id')}"}
        hidden = (
            (bool(self._stack) and self._stack[-1][1])
            or tag in ("script", "style", "template", "noscript")
            or "hidden" in attr
            or (attr.get("aria-hidden") or "").lower() == "true"
            or bool(_HIDDEN_STYLE_RE.search(attr.get("style") or ""))
            or not self._hidden_selectors.isdisjoint(selectors)
        )
        self._stack.append((tag, hidden))
        role = (attr.get("role") or "").strip().lower()
        if tag not in _HEADING_TAGS and role != "heading":
            return
        self._finish()
        if hidden or role in ("presentation", "none"):
            return
        level = (attr.get("aria-level") or "").strip()
        default = int(tag[1]) if tag in _HEADING_TAGS else 2
        self._open = (int(level) if level.isdecimal() and int(level) else default, [], len(self._stack))

    def handle_endtag(self, tag: str) -> None:
        if tag in _HEADING_TAGS:
            self._finish()
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                self._truncate(index)
                return

    def handle_data(self, data: str) -> None:
        if self._open and not (self._stack and self._stack[-1][1]):
            self._open[1].append(data)

    def close(self) -> None:
        super().close()
        self._finish()

    def _finish(self) -> None:
        if self._open:
            level, parts, _ = self._open
            self.headings.append((level, " ".join("".join(parts).split())))
            self._open = None


def find_heading_level_skips(html: str) -> list[str]:
    parser = _HeadingParser(_hidden_selectors(html))
    parser.feed(html)
    parser.close()
    return [
        f"<h{level}> '{text[:20]}' follows <h{previous}> '{previous_text[:20]}': use sequential levels, keep the visual style"
        for (previous, previous_text), (level, text) in zip(parser.headings, parser.headings[1:])
        if level - previous > 1
    ]


def _split_declarations(body: str) -> list[tuple[str, str]]:
    declarations: list[tuple[str, str]] = []
    depth = 0
    start = 0
    pieces: list[str] = []
    for index, char in enumerate(body):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == ";" and depth == 0:
            pieces.append(body[start:index])
            start = index + 1
    pieces.append(body[start:])
    for piece in pieces:
        prop, sep, value = piece.partition(":")
        if sep and prop.strip():
            declarations.append((prop.strip().lower(), value.strip()))
    return declarations


def _innermost_rules(css: str) -> list[tuple[str, str]]:
    """Return (selector, body) for every block that contains no nested block."""
    rules: list[tuple[str, str]] = []
    stack: list[list] = []
    start = 0
    for index, char in enumerate(css):
        if char == "{":
            if stack:
                stack[-1][2] = True
            selector = css[start:index].rsplit(";", 1)[-1].strip()
            stack.append([selector, index + 1, False])
            start = index + 1
        elif char == "}":
            if stack:
                selector, body_start, has_child = stack.pop()
                if not has_child:
                    rules.append((selector, css[body_start:index]))
            start = index + 1
    return rules


def _normalize_hex(literal: str) -> str:
    digits = literal[1:].lower()
    if len(digits) in (3, 4):
        digits = "".join(c * 2 for c in digits[:3])
    return "#" + digits[:6]


def _hex_literals(text: str) -> list[str]:
    return [_normalize_hex(match) for match in _HEX_RE.findall(_URL_RE.sub("", text))]


def _source_palette(features: FeatureModel | None) -> set[str]:
    if features is None or features.source_assets is None:
        return set()
    palette: set[str] = set()
    for entry in features.source_assets.styles.palette:
        palette.update(_colors_in(entry))
    return palette


def _colors_in(text: str) -> list[str]:
    colors = _hex_literals(text)
    for r, g, b in _RGB_RE.findall(text):
        colors.append("#{:02x}{:02x}{:02x}".format(min(int(r), 255), min(int(g), 255), min(int(b), 255)))
    for h, s, l in _HSL_RE.findall(text):
        try:
            r, g, b = colorsys.hls_to_rgb((float(h) % 360) / 360, min(float(l), 100) / 100, min(float(s), 100) / 100)
        except ValueError:
            continue
        colors.append("#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255)))
    return colors


@lru_cache(maxsize=None)
def _selector_needs(part: str) -> tuple[frozenset[str], tuple[frozenset[str], ...]] | None:
    """What the matched element and its ancestors must carry, or None if `part` cannot apply."""
    if "::" in part or _STATE_PSEUDO_RE.search(part):
        return None
    needed = [frozenset(token for token in compound if not token.startswith((":", "["))) for compound in _compounds(part)]
    if not needed[-1]:
        return None
    if any(combinator in _SIBLING_NOISE_RE.sub("", part) for combinator in "+~"):
        return needed[-1], ()
    return needed[-1], tuple(compound for compound in needed[:-1] if compound)


def _selector_matches(part: str, chain: list[set[str]]) -> bool:
    """Whether a selector can apply to the last element of `chain` (outermost first)."""
    needs = _selector_needs(part)
    if needs is None or not needs[0] <= chain[-1]:
        return False
    ancestors = iter(chain[:-1])
    return all(any(compound <= ancestor for ancestor in ancestors) for compound in needs[1])


def _img_is_sized_by_css(attr: dict[str, str | None], chain: list[set[str]], rules: list[tuple[str, str]]) -> bool:
    bodies = [attr.get("style") or ""]
    bodies += [body for selector, body in rules if any(_selector_matches(part, chain) for part in _selector_parts(selector) if part)]
    for body in bodies:
        for prop, value in _split_declarations(body):
            lowered = value.lower().strip()
            if (prop == "height" and not lowered.startswith("auto")) or (prop == "aspect-ratio" and lowered.split("!")[0].strip() != "auto"):
                return True
            if prop == "position" and lowered.startswith(("absolute", "fixed")):
                return True
    return False


def _img_is_sized_by_framework(chain: list[set[str]], tailwind: bool, bootstrap: bool) -> bool:
    classes = [token[1:] for token in chain[-1] if token.startswith(".")]
    if tailwind and any(_TAILWIND_SIZED_RE.fullmatch(name) for name in classes):
        return True
    return bootstrap and (
        any(_BOOTSTRAP_SIZED_RE.fullmatch(name) for name in classes) or any(".ratio" in ancestor for ancestor in chain[:-1])
    )


def _hue_and_saturation(hex_color: str) -> tuple[float, float]:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    hue, _, saturation = colorsys.rgb_to_hls(r, g, b)
    return hue * 360, saturation


def _gradients(value: str) -> list[str]:
    found: list[str] = []
    for match in _GRADIENT_START_RE.finditer(value):
        depth = 1
        end = match.end()
        while end < len(value) and depth:
            if value[end] == "(":
                depth += 1
            elif value[end] == ")":
                depth -= 1
            end += 1
        found.append(value[match.start():end])
    return found


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _DETAIL_LIMIT else text[:_DETAIL_LIMIT - 3] + "..."


def _to_float(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return float("inf")


def _selector_parts(selector: str) -> list[str]:
    """Split a selector list, expanding `:is()` and `:where()` groups."""
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(selector + ","):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(selector[start:index].strip())
            start = index + 1
    expanded: list[str] = []
    for part in parts:
        group = _SELECTOR_GROUP_RE.search(part)
        if group is None:
            expanded.append(part)
            continue
        for option in group[1].split(","):
            expanded += _selector_parts(part[:group.start()] + option.strip() + part[group.end():])
    return expanded


@lru_cache(maxsize=None)
def _compounds(part: str) -> tuple[frozenset[str], ...]:
    return tuple(
        frozenset(_SIMPLE_SELECTOR_RE.findall(_STATE_PSEUDO_RE.sub("", compound))) - {"html", "body", ":root"}
        for compound in _COMBINATOR_RE.split(part.strip())
    )


def _covers(focus: list[set[str]], within: bool, removed: list[set[str]]) -> bool:
    if within:
        return any(focus[-1] <= compound for compound in removed)
    ancestors = iter(removed[:-1])
    return focus[-1] <= removed[-1] and all(any(needed <= compound for compound in ancestors) for needed in focus[:-1])


def _is_zero_shadow(value: str) -> bool:
    while _PARENS_RE.search(value):
        value = _PARENS_RE.sub("", value)
    lengths = [_SHADOW_LENGTH_RE.findall(layer) for layer in value.split(",")]
    return all(found and not any(float(number) for number in found) for found in lengths)


def _without_print_rules(css: str) -> str:
    while match := _PRINT_BLOCK_RE.search(css):
        depth = 1
        end = match.end()
        while end < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        css = css[:match.start()] + css[end:]
    return css


def _indicators(declarations: list[tuple[str, str]]) -> list[tuple[str, str]]:
    shown: list[tuple[str, str]] = []
    for prop, value in declarations:
        lowered = value.lower()
        if _INDICATOR_PROP_RE.fullmatch(prop) and "transparent" not in lowered:
            off = _NONE_RE if prop == "box-shadow" else _OUTLINE_OFF_RE
            if not off.match(lowered) and not (prop == "box-shadow" and _is_zero_shadow(lowered)):
                shown.append((prop, lowered))
    return shown


def _specificity(part: str) -> tuple[int, int, int]:
    tokens = [token for compound in _COMBINATOR_RE.split(part) for token in _SIMPLE_SELECTOR_RE.findall(compound)]
    ids = sum(token.startswith("#") for token in tokens)
    classes = sum(token.startswith((".", "[")) or (token.startswith(":") and not token.startswith("::")) for token in tokens)
    return ids, classes, len(tokens) - ids - classes


def _unreplaced_outlines(rules: list[tuple[str, str]], name_tags: dict[str, set[str]]) -> list[str]:
    """Outline removals that no focus rule covering the same control makes up for.

    A replacement drawn only with `outline` has to win the cascade against the
    removal; other indicators are not undone by `outline: none`.
    """
    replacements: list[tuple[list[set[str]], bool, tuple | None]] = []
    removals: list[tuple[str, str, tuple]] = []
    for order, (selector, body) in enumerate(rules):
        declarations = _split_declarations(body)
        removed = [
            (prop, value)
            for prop, value in declarations
            if prop in ("outline", "outline-width", "outline-style") and _OUTLINE_OFF_RE.match(value.lower())
        ]
        shown = _indicators(declarations)
        for part in _selector_parts(selector):
            if ":not(:focus" in part or "::-" in part or _UNFOCUSABLE_RE.search(part):
                continue
            compounds = _COMBINATOR_RE.split(part)
            focused = next((index for index, compound in enumerate(compounds) if _FOCUS_PSEUDO_RE.search(compound)), None)
            if shown and focused is not None:
                outline_rank = None
                if all(prop.startswith("outline") for prop, _ in shown):
                    outline_rank = (any("!important" in value for _, value in shown), _specificity(part), order)
                replacements.append((_compounds(" ".join(compounds[:focused + 1])), ":focus-within" in compounds[focused], outline_rank))
            if removed and not _is_scroll_target(_compounds(part)[-1]):
                prop, value = removed[0]
                rank = ("!important" in value.lower(), _specificity(part) if part else (1, 0, 0), order)
                removals.append((part, f"{prop}: {value}", rank))
    def replaced(removed: list[set[str]], rank: tuple) -> bool:
        return any(
            (outline_rank is None or within or outline_rank > rank) and _covers(focus, within, removed)
            for focus, within, outline_rank in replacements
        )

    unreplaced = []
    for part, declaration, rank in removals:
        compounds = _compounds(part)
        if replaced(compounds, rank):
            continue
        used_on = [name_tags[name] for name in compounds[-1] if name in name_tags]
        tags = set.intersection(*used_on) if used_on else set()
        if tags and all(replaced([*compounds[:-1], compounds[-1] | {tag}], rank) for tag in tags):
            continue
        unreplaced.append(f"{part or 'style attribute'} {{ {declaration} }}")
    return unreplaced


def _is_scroll_target(compound: set[str]) -> bool:
    return bool(compound & _SCROLL_TARGET_TAGS) or any(_MAIN_ROLE_RE.fullmatch(token) for token in compound)


def find_craft_issues(
    html: str,
    features: FeatureModel | None = None,
    design_spec: DesignSpec | None = None,
    user_palette: Mapping[str, str] | Iterable[str] | None = None,
) -> list[CraftIssue]:
    parser = _CraftParser()
    parser.feed(html)
    parser.close()

    source_text = all_source_text(features) if features is not None else ""
    source_lower = source_text.lower()
    palette = _source_palette(features)
    chosen = list(design_spec.design.color_system.model_dump().values()) if design_spec is not None else []
    if isinstance(user_palette, str):
        user_palette = [user_palette]
    elif isinstance(user_palette, Mapping):
        user_palette = user_palette.values()
    allowed = palette.union(*(_colors_in(entry) for entry in [*chosen, *(user_palette or ())] if isinstance(entry, str)))
    tailwind = bool(_TAILWIND_RE.search(html))
    bootstrap = bool(_BOOTSTRAP_RE.search(html))

    css_text = _CSS_COMMENT_RE.sub("", "\n".join(parser.css_chunks))
    rules = _innermost_rules(css_text) + [("", style) for style in parser.inline_styles]
    declarations = [(selector, prop, value) for selector, body in rules for prop, value in _split_declarations(body)]

    issues: list[CraftIssue] = []
    seen: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}

    def add(rule: str, category: str, detail: str, location: str = "", measured: str = "") -> None:
        detail = _shorten(detail)
        if (rule, detail) in seen or counts.get(rule, 0) >= _MAX_PER_RULE:
            return
        seen.add((rule, detail))
        counts[rule] = counts.get(rule, 0) + 1
        issues.append(CraftIssue(rule, category, detail, _shorten(location), _shorten(measured)))

    for selector, prop, value in declarations:
        lowered = value.lower()
        if prop in ("transition", "transition-property") and lowered.startswith("all"):
            add("transition-all", "quality", f"{prop}: {value}", selector or "style attribute", f"{prop}: {value}")
        if prop in ("filter", "backdrop-filter", "-webkit-backdrop-filter"):
            for number, unit in _BLUR_RE.findall(value):
                if float(number) * (16 if unit.lower() == "rem" else 1) > _BLUR_LIMIT_PX:
                    add("heavy-blur", "ai_tell", f"{prop}: {value}")
                    break
        for literal in _hex_literals(value):
            if literal in _TAILWIND_VIOLETS and literal not in allowed:
                add("tailwind-violet", "ai_tell", literal)
        for gradient in _gradients(value):
            colors = [(color, *_hue_and_saturation(color)) for color in _colors_in(gradient)]
            purples = [c for c, hue, sat in colors if 260 <= hue <= 300 and sat >= 0.3]
            blues = [c for c, hue, sat in colors if 190 <= hue <= 250 and sat >= 0.3]
            if purples and blues and not all(c in allowed for c in purples):
                add("purple-blue-gradient", "ai_tell", gradient)

    screen_rules = _innermost_rules(_without_print_rules(css_text)) + [("", style) for style in parser.inline_styles]
    for detail in _unreplaced_outlines(screen_rules, parser.name_tags):
        location, _, declaration = detail.rpartition(" { ")
        add("outline-removed", "quality", detail, location, f"{declaration.removesuffix(' }')} with no replacement focus style")

    for content in parser.viewports:
        lowered = content.lower()
        scalable = _USER_SCALABLE_RE.search(lowered)
        max_scale = _MAX_SCALE_RE.search(lowered)
        if (scalable and scalable.group(1) in ("no", "0")) or (max_scale and _to_float(max_scale.group(1)) <= 1):
            add("zoom-disabled", "quality", f"viewport: {content}", "meta[name=viewport]", f"content is {content}")

    for attr, chain in parser.imgs:
        if (
            (attr.get("width") is None or attr.get("height") is None)
            and not _img_is_sized_by_css(attr, chain, screen_rules)
            and not _img_is_sized_by_framework(chain, tailwind, bootstrap)
        ):
            add("img-no-dimensions", "quality", f"<img src=\"{(attr.get('src') or '')[:80]}\">")

    for element, unnamed, problem in parser.clickables:
        if parser.script_handles_keys and problem and problem.endswith(_NO_KEY_HANDLER):
            problem = None
        detail = problem or (None if element.named else unnamed)
        if detail:
            add("clickable-non-control", "quality", detail)

    for detail in find_heading_level_skips(html):
        heading, _, rest = detail.partition(" follows ")
        add("heading-level-skip", "quality", detail, heading.replace("<", "").replace(">", ""), f"follows {rest.partition(': use ')[0]}")

    observed = _ObservationParser()
    observed.feed(html)
    observed.close()
    for name, count, selector in _undeclared_css_vars(observed):
        add("undeclared-css-var", "quality", name, name, f"used {count} time(s) without a fallback (first in {selector}) and declared nowhere")

    for tag, text, labelled, named in parser.element_texts:
        glyph_only = not _EMOJI_RE.sub("", text).replace("\ufe0f", "").strip()
        for emoji in [] if glyph_only and named and tag in ("a", "button") else _EMOJI_RE.findall(text):
            if emoji not in source_text and emoji not in labelled:
                add("emoji-icon", "quality", f"{emoji} in <{tag}>: {text}")
        if tag in ("a", "button") and text.endswith(_ARROWS) and not (named and text in _ARROWS) and text not in source_text and not labelled.rstrip().endswith(_ARROWS):
            add("arrow-suffix", "ai_tell", f"<{tag}> {text}")

    for node, meta, body in parser.text_nodes:
        for match in _PLACEHOLDER_RE.finditer(node):
            hit = match.group(0)
            if hit.lower() == "acme" and hit != "Acme":
                continue
            if hit.lower() not in source_lower:
                add("placeholder-copy", "ai_tell", hit)
        stripped = " ".join(node.split())
        separators = _HANGUL_MIDDOT_RE.sub("", node)
        if (
            separators.count("·") + separators.count(" • ") >= 2
            and (meta or (not body and len(stripped) <= _META_TEXT_LIMIT))
            and stripped not in source_text
        ):
            add("middot-meta", "ai_tell", stripped)

    sprawl = {
        literal
        for selector, prop, value in declarations
        if ":root" not in selector
        for literal in _hex_literals(value)
    } - palette
    if len(sprawl) > _HEX_SPRAWL_LIMIT:
        add("hex-sprawl", "ai_tell", f"{len(sprawl)} distinct hex colors outside :root")

    return issues


REFINABLE_CRAFT_RULES = ("transition-all", "outline-removed", "zoom-disabled", "heading-level-skip", "undeclared-css-var")
_REFINABLE_CRAFT_FIXES = {
    "transition-all": "list only the properties that change instead of `all` (e.g. `transition: color .2s, background-color .2s, transform .2s`)",
    "outline-removed": "this rule removes the focus outline and no focus style for the same control replaces it; add a visible `:focus-visible` outline (e.g. `outline: 2px solid` in the accent color, `outline-offset: 2px`) for links, buttons, and form fields",
    "zoom-disabled": "remove `user-scalable=no` and any `maximum-scale` from the viewport meta so readers can zoom",
    "heading-level-skip": "rename the heading tag and carry over any tag-selector styles",
    "undeclared-css-var": "declare it in a `:root` rule, or replace it with a declared variable or a literal value",
}
_REFINABLE_CRAFT_DONE = {
    "transition-all": "no transition there covers every property",
    "outline-removed": "tabbing to that control shows a visible focus indicator",
    "zoom-disabled": "the viewport meta allows pinch zoom",
    "heading-level-skip": "no heading is more than one level below the heading before it",
    "undeclared-css-var": "every use of it resolves to a declared value or has a fallback",
}
def _refinable_finding(issue: CraftIssue) -> str:
    location = issue.location.replace("`", "'")
    head = f"[{issue.rule}] at `{location}`: "
    done = f". Done when {_REFINABLE_CRAFT_DONE[issue.rule]}."
    measured = issue.measured.replace("`", "'")[:max(0, MAX_FINDING_CHARS - len(head) - len(done))]
    return f"{head}{measured}{done} Fix: {_REFINABLE_CRAFT_FIXES[issue.rule]}."


def find_refinable_craft_defects(html: str, features: FeatureModel | None = None) -> list[str]:
    return [
        _refinable_finding(issue)
        for issue in find_craft_issues(html, features)
        if issue.rule in REFINABLE_CRAFT_RULES
    ]


OBSERVATION_CRAFT_RULES = (
    "reduced-motion-missing", "non-composited-transition", "100vh-used", "extreme-z-index", "inline-alert",
    "infinite-attention-motion", "eyebrow-overuse", "em-dash-generated", "nested-cards", "side-border-card",
)
_EYEBROW_LIMIT = 3
_EXTREME_Z_INDEX = 9999
_VAR_FALLBACK_RE = re.compile(r"(?i:var)\(\s*--[\w-]+\s*,(?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)")
_VAR_USE_RE = re.compile(r"(?i:var)\(\s*(--[\w-]+)\s*\)")
_CUSTOM_DECLARATION_RE = re.compile(r"(?:(?:^|[{;\s])|@property\s+)(--[\w-]+)\s*[:{]")
_CUSTOM_LITERAL_RE = re.compile(r"--[\w-]+")
_DYNAMIC_SET_PROPERTY_RE = re.compile(r"""setProperty(?:\?\.)?\((?!\s*(?:(["'])[^"'\n]*\1|`[^`$]*`)\s*,)""")
_SHEET_COMMENT_RE = re.compile(r"/\*.*?(?:\*/|\Z)", re.DOTALL)
_IMPORT_RE = re.compile(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]+)""", re.IGNORECASE)
_KNOWN_SHEET_RE = re.compile(r"""^(?:https?:)?//(?:fonts\.googleapis\.com|fonts\.gstatic\.com|fonts\.bunny\.net)/|pretendard|bootstrap|^tailwindcss""", re.IGNORECASE)
_TAILWIND_DECLARATION_RE = re.compile(r"\[(--[\w-]+):")
_TAILWIND_SHORTHAND_RE = re.compile(r"-(?:\((?:[\w-]+:)?(--[\w-]+)\)|\[(?:[\w-]+:)?(--[\w-]+)\])")
_SCRIPT_NOISE_RE = re.compile(r"""//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`""", re.DOTALL)
_TAILWIND_VAR_RE = re.compile(
    r"--(?:tw-|spacing$|font-(?:sans|serif|mono|weight-)|text-(?:xs|sm|base|lg|\d?xl)|radius-|shadow-|breakpoint-|container-|tracking-|leading-"
    r"|ease-|animate-|blur-|drop-shadow-|inset-shadow-|aspect-|default-|perspective-"
    r"|color-(?:(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d+|black$|white$))"
)
_MOVING_PROPS = frozenset({"all", "transform", "translate", "scale", "rotate", "width", "height", "max-height", "top", "left", "right", "bottom", "margin"})
_LAYOUT_PROP_RE = re.compile(r"(?:min-|max-)?(?:width|height)|top|left|(?:margin|padding)(?:-[a-z-]+)?")
_VH_RE = re.compile(r"(?<![\d.])100vh\b")
_DYNAMIC_VH_RE = re.compile(r"\d(?:dvh|svh)\b")
_ALERT_RE = re.compile(r"(?<![\w.$])(?<!function )(?:window\.)?alert\s*\(")
_ATTENTION_RE = re.compile(r"pulse|float|shimmer|glow|bounce|blink|wiggle|breath|ping", re.IGNORECASE)
_TAILWIND_ATTENTION_RE = re.compile(r"(?:[\w-]+:)*animate-(?:pulse|bounce|ping)")
_EYEBROW_CLASS_RE = re.compile(r"(?<![a-z])(?:eyebrow|kicker|overline)(?![a-z])", re.IGNORECASE)
_CARD_CLASS_RE = re.compile(r"(?:.*[-_])?card", re.IGNORECASE)
_CARD_TAGS = frozenset({"div", "article", "section", "li", "a"})
_BOXED_TAGS = frozenset({"div", "article"})
_SIDE_BORDER_RE = re.compile(r"(?<![\d.])(?:[2-9]|\d{2,})px\b")


@dataclass(eq=False)
class _Node:
    tag: str
    attr: dict[str, str | None]
    classes: list[str]
    chain: list[set[str]]
    parent: "_Node | None"
    children: list["_Node"]
    text: list[str]


class _ObservationParser(HTMLParser):
    """Collects elements, and authored CSS and scripts apart from the blocks WRA injects."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[_Node] = []
        self.all_css: list[str] = []
        self.authored_css: list[str] = []
        self.all_scripts: list[str] = []
        self.authored_scripts: list[str] = []
        self.text_nodes: list[str] = []
        self.tailwind_scripts = False
        self._open: list[_Node] = []
        self._raw: tuple[str, bool] | None = None

    def _close_implied(self, name: str, boundaries: tuple[str, ...]) -> None:
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index].tag in boundaries:
                return
            if self._open[index].tag == name:
                del self._open[index:]
                return

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag in _CLOSES_P:
            self._close_implied("p", ("button", "table", "td", "th"))
        if tag == "li":
            self._close_implied("li", ("ul", "ol", "menu"))
        injected = "data-wra-repair" in attr or attr.get("id") == "wra-theme" or any(node.tag == "noscript" for node in self._open)
        if tag == "style":
            self._raw = (tag, not injected)
            self.all_css.append("")
            if not injected:
                self.authored_css.append("")
            return
        if tag == "script":
            self.tailwind_scripts = self.tailwind_scripts or "tailwindcss" in (attr.get("src") or "")
            kind = (attr.get("type") or "").lower()
            self._raw = (tag, not injected) if not kind or "javascript" in kind or kind == "module" else ("data", False)
            return
        parent = self._open[-1] if self._open else None
        classes = (attr.get("class") or "").split()
        tokens = {tag, *(f".{name}" for name in classes)} | ({f"#{attr['id']}"} if attr.get("id") else set())
        node = _Node(tag, attr, classes, [*(parent.chain if parent else []), tokens], parent, [], [])
        self.nodes.append(node)
        if parent:
            parent.children.append(node)
        if tag not in _VOID_TAGS:
            self._open.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script"):
            self._raw = None
            return
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                return

    def handle_data(self, data: str) -> None:
        if self._raw:
            kind, authored = self._raw
            if kind == "style":
                self.all_css[-1] += data
                if authored:
                    self.authored_css[-1] += data
            elif kind == "script":
                self.all_scripts.append(data)
                if authored:
                    self.authored_scripts.append(data)
            return
        self.text_nodes.append(data)
        for node in self._open:
            node.text.append(data)


def _clean_sheet(css: str) -> str:
    """Drop comments and close open blocks, as a browser does at the end of a sheet."""
    css = _SHEET_COMMENT_RE.sub("", css)
    return css + "}" * max(0, css.count("{") - css.count("}"))


def _css_rules(sheets: list[str]) -> list[tuple[str, str]]:
    return [rule for css in sheets for rule in _innermost_rules(_without_print_rules(_clean_sheet(css)))]


def _selector_at(css: str, position: int) -> str:
    stack: list[str] = []
    start = 0
    for match in re.finditer(r"[{};]", css[:position]):
        if match[0] == "{":
            stack.append(css[start:match.start()].strip())
        elif match[0] == "}" and stack:
            stack.pop()
        start = match.end()
    return stack[-1] if stack else "style attribute"


def _undeclared_css_vars(parser: _ObservationParser) -> list[tuple[str, int, str]]:
    """(name, uses, first selector) for each custom property used without a fallback and declared nowhere."""
    hrefs = [
        node.attr.get("href") or ""
        for node in parser.nodes
        if node.tag == "link" and ("stylesheet" in (node.attr.get("rel") or "").lower() or ((node.attr.get("rel") or "").lower() == "preload" and (node.attr.get("as") or "").lower() == "style"))
    ]
    sheets = [_clean_sheet(css) for css in parser.all_css]
    hrefs += [href for css in sheets for href in _IMPORT_RE.findall(css)]
    handlers = [value for node in parser.nodes for name, value in node.attr.items() if name.startswith("on") and value]
    scripts = parser.all_scripts + handlers
    if any(not _KNOWN_SHEET_RE.search(href) for href in hrefs) or any(_DYNAMIC_SET_PROPERTY_RE.search(code) or "--${" in code for code in scripts):
        return []
    tailwind = parser.tailwind_scripts or any("tailwindcss" in href for href in hrefs) or any("@theme" in css for css in sheets)
    bootstrap = any("bootstrap" in href.lower() for href in hrefs)
    inline = [node.attr["style"] for node in parser.nodes if node.attr.get("style")]
    classes = [name for node in parser.nodes for name in node.classes] if tailwind else []

    declared = {name for css in sheets + inline for name in _CUSTOM_DECLARATION_RE.findall(css)}
    declared |= {name for code in scripts for name in _CUSTOM_LITERAL_RE.findall(code)}
    declared |= {name for token in classes for name in _TAILWIND_DECLARATION_RE.findall(token)}

    found: dict[str, list] = {}

    def use(name: str, locate: Callable[[], str]) -> None:
        if name in declared or (tailwind and _TAILWIND_VAR_RE.match(name)) or (bootstrap and name.startswith("--bs-")):
            return
        if name not in found:
            found[name] = [0, locate() if len(found) < _MAX_PER_RULE else ""]
        found[name][0] += 1

    sources = [(_clean_sheet(sheet), None) for sheet in parser.authored_css] + [(style, None) for style in inline] + [(token, token) for token in classes]
    for css, token in sources:
        visible = _VAR_FALLBACK_RE.sub(lambda match: " " * len(match[0]), css)
        for match in _VAR_USE_RE.finditer(visible):
            use(match[1], lambda: token or _selector_at(css, match.start()))
    for token in classes:
        for groups in _TAILWIND_SHORTHAND_RE.findall(token):
            use(groups[0] or groups[1], lambda: token)
    return [(name, count, selector) for name, (count, selector) in found.items()]


def _layers(value: str) -> list[list[str]]:
    while _PARENS_RE.search(value):
        value = _PARENS_RE.sub("", value)
    return [layer.lower().split() for layer in value.split(",")]


def _is_card(node: _Node, style: dict[str, str], tailwind: bool) -> bool:
    if node.tag not in _CARD_TAGS:
        return False
    if any(_CARD_CLASS_RE.fullmatch(name) for name in node.classes):
        return True
    edge = any(prop in style and not _NONE_RE.match(style[prop]) and not style[prop].startswith("0") for prop in ("border", "box-shadow"))
    if node.tag not in _BOXED_TAGS | {"section"}:
        return False
    if "border-radius" in style and edge and any(prop.startswith("padding") for prop in style):
        return True
    return (
        tailwind
        and any(re.fullmatch(r"rounded(?:-\w+)?", name) for name in node.classes)
        and any(re.fullmatch(r"border(?:-2)?|shadow(?:-(?:sm|md|lg|xl|2xl))?", name) for name in node.classes)
        and any(re.fullmatch(r"p-\d+", name) for name in node.classes)
    )


def _has_side_border(node: _Node, style: dict[str, str], tailwind: bool) -> bool:
    if node.tag not in _BOXED_TAGS | {"li"} or any("timeline" in name for name in node.classes):
        return False
    for side, other in (("left", "right"), ("right", "left")):
        value = style.get(f"border-{side}", "")
        width = style.get(f"border-{side}-width", "")
        if (_SIDE_BORDER_RE.search(value) and "transparent" not in value) or _SIDE_BORDER_RE.search(width):
            boxed = "border-radius" in style or "box-shadow" in style or any(prop.startswith("background") for prop in style)
            if boxed and any(prop.startswith("padding") for prop in style) and f"border-{other}" not in style:
                return True
    return (
        tailwind
        and any(re.fullmatch(r"border-[lr]-(?:2|4|8)", name) for name in node.classes)
        and any(name.startswith(("rounded", "bg-", "shadow")) for name in node.classes)
        and any(re.fullmatch(r"(?:p|px|py)-\d+", name) for name in node.classes)
    )


def find_craft_observations(html: str, features: FeatureModel | None = None) -> list[CraftIssue]:
    """Log-only candidate rules; nothing here gates or feeds the refiner."""
    parser = _ObservationParser()
    parser.feed(html)
    parser.close()
    source_text = all_source_text(features) if features is not None else ""
    tailwind = bool(_TAILWIND_RE.search(html))

    issues: list[CraftIssue] = []
    seen: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}

    def add(rule: str, detail: str) -> None:
        detail = _shorten(detail)
        if (rule, detail) in seen or counts.get(rule, 0) >= _MAX_PER_RULE:
            return
        seen.add((rule, detail))
        counts[rule] = counts.get(rule, 0) + 1
        issues.append(CraftIssue(rule, "observe", detail))

    inline = [node.attr["style"] for node in parser.nodes if node.attr.get("style")]
    rules = _css_rules(parser.authored_css) + [("", style) for style in inline]

    moving: list[str] = []
    for selector, body in rules:
        declarations = _split_declarations(body)
        props = dict(declarations)
        for prop, value in declarations:
            lowered = value.lower()
            label = f"{selector or 'style attribute'} {{ {prop}: {value} }}"
            if prop in ("animation", "animation-name") and not _NONE_RE.match(lowered):
                moving.append(label)
            if prop == "scroll-behavior" and lowered.startswith("smooth"):
                moving.append(label)
            if prop in ("transition", "transition-property"):
                words = {word for layer in _layers(lowered) for word in layer}
                if words & _MOVING_PROPS:
                    moving.append(label)
                if "skip" not in selector and any(_LAYOUT_PROP_RE.fullmatch(word) for word in words):
                    add("non-composited-transition", label)
            if _VH_RE.search(lowered) and not any(other == prop and _DYNAMIC_VH_RE.search(backup) for other, backup in declarations):
                add("100vh-used", label)
            if prop == "z-index" and (number := re.match(r"\d+", lowered)) and int(number[0]) >= _EXTREME_Z_INDEX:
                add("extreme-z-index", label)
            if prop == "animation":
                for layer in _layers(lowered):
                    if "cursor" not in selector and "infinite" in layer and any(_ATTENTION_RE.search(word) for word in layer):
                        add("infinite-attention-motion", label)
        if props.get("animation-iteration-count", "").startswith("infinite") and _ATTENTION_RE.search(props.get("animation-name", "")):
            add("infinite-attention-motion", f"{selector} {{ animation-name: {props['animation-name']} }}")

    if tailwind:
        for node in parser.nodes:
            for name in node.classes:
                if _TAILWIND_ATTENTION_RE.fullmatch(name):
                    moving.append(f"<{node.tag}> class {name}")
                    add("infinite-attention-motion", f"<{node.tag}> class {name}")
    if moving and "prefers-reduced-motion" not in html and "motion-reduce:" not in html and "motion-safe:" not in html:
        add("reduced-motion-missing", moving[0])

    handlers = [value for node in parser.nodes for name, value in node.attr.items() if name.startswith("on") and value]
    blanked = [_SCRIPT_NOISE_RE.sub(lambda match: " " * len(match[0]), code) for code in parser.authored_scripts]
    for code, visible in zip(parser.authored_scripts + handlers, blanked + handlers):
        for match in _ALERT_RE.finditer(visible):
            add("inline-alert", code[match.start():match.start() + 60])

    source_words = " ".join(source_text.split())
    for text in parser.text_nodes:
        stripped = " ".join(text.split())
        if "—" in stripped and stripped.strip("— ") and stripped not in source_words:
            add("em-dash-generated", stripped)

    matched: dict[_Node, dict[str, str]] = {}
    by_token: dict[str, list[tuple[int, str]]] = {}
    declarations_of: list[list[tuple[str, str]]] = []
    for order, (selector, body) in enumerate(rules):
        declarations_of.append(_split_declarations(body))
        for part in _selector_parts(selector) if selector else []:
            if part and (needs := _selector_needs(part)):
                by_token.setdefault(min(needs[0]), []).append((order, part))
    for node in parser.nodes:
        style: dict[str, str] = {}
        candidates = [entry for token in node.chain[-1] for entry in by_token.get(token, ())]
        for order in sorted({order for order, part in candidates if _selector_matches(part, node.chain)}):
            style.update((prop, value.lower()) for prop, value in declarations_of[order])
        style.update((prop, value.lower()) for prop, value in _split_declarations(node.attr.get("style") or ""))
        matched[node] = style

    eyebrows: list[str] = []
    for node in parser.nodes:
        for previous, heading in zip(node.children, node.children[1:]):
            text = " ".join("".join(previous.text).split())
            if heading.tag not in _HEADING_TAGS or previous.tag in _HEADING_TAGS or not 0 < len(text) <= 40:
                continue
            if (
                any(_EYEBROW_CLASS_RE.search(name) for name in previous.classes)
                or matched[previous].get("text-transform", "").startswith("uppercase")
                or (tailwind and "uppercase" in previous.classes)
            ):
                eyebrows.append(text)
    if len(eyebrows) >= _EYEBROW_LIMIT:
        add("eyebrow-overuse", f"{len(eyebrows)} eyebrow labels: {', '.join(eyebrows)}")

    cards = {node for node in parser.nodes if _is_card(node, matched[node], tailwind)}
    for node in parser.nodes:
        name = f"<{node.tag} class=\"{' '.join(node.classes)}\">"
        if node in cards:
            ancestor = node.parent
            while ancestor and ancestor not in cards:
                ancestor = ancestor.parent
            if ancestor:
                add("nested-cards", f"{name} inside <{ancestor.tag} class=\"{' '.join(ancestor.classes)}\">")
        if _has_side_border(node, matched[node], tailwind):
            add("side-border-card", name)

    return issues
