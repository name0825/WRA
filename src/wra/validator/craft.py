import colorsys
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from wra.core.models import FeatureModel
from wra.validator.tokens import all_source_text

_MAX_PER_RULE = 5
_DETAIL_LIMIT = 120
_HEX_SPRAWL_LIMIT = 12
_BLUR_LIMIT_PX = 8.0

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
_COMPOUND_TOKEN_RE = re.compile(r"[.#]?[\w-]+")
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


class _CraftParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.css_chunks: list[str] = []
        self.inline_styles: list[str] = []
        self.text_nodes: list[str] = []
        self.element_texts: list[tuple[str, str]] = []
        self.imgs: list[dict[str, str | None]] = []
        self.viewports: list[str] = []
        self.clickables: list[str] = []
        self.name_tags: dict[str, set[str]] = {}
        self._skip: str | None = None
        self._stack: list[tuple[str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        style = attr.get("style")
        if style:
            self.inline_styles.append(style)
        for name in [f".{name}" for name in (attr.get("class") or "").split()] + ([f"#{attr['id']}"] if attr.get("id") else []):
            self.name_tags.setdefault(name, set()).add(tag)
        if tag in ("script", "style"):
            self._skip = tag
        elif tag == "img":
            self.imgs.append(attr)
        elif tag == "meta" and (attr.get("name") or "").lower() == "viewport":
            self.viewports.append(attr.get("content") or "")
        if tag in _CLICKABLE_TAGS and attr.get("onclick") is not None:
            self.clickables.append(f"<{tag}> with onclick")
        elif tag not in _NATIVE_CONTROLS and (attr.get("role") or "").lower() == "button" and "tabindex" not in attr:
            self.clickables.append(f'<{tag} role="button"> without tabindex')
        if tag in _TEXT_TAGS:
            self._stack.append((tag, []))

    def handle_endtag(self, tag: str) -> None:
        if tag == self._skip:
            self._skip = None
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
            return
        self.text_nodes.append(data)
        for _, parts in self._stack:
            parts.append(data)

    def close(self) -> None:
        super().close()
        while self._stack:
            self._finalize(*self._stack.pop())

    def _finalize(self, tag: str, parts: list[str]) -> None:
        self.element_texts.append((tag, " ".join("".join(parts).split())))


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


def _img_is_sized_by_css(attr: dict[str, str | None], rules: list[tuple[str, str]]) -> bool:
    classes = {f".{name}" for name in (attr.get("class") or "").split()}
    element_id = attr.get("id")
    own = {f"#{element_id}"} if element_id else set()
    bodies = [attr.get("style") or ""]
    for selector, body in rules:
        for part in selector.split(","):
            compound = re.split(r"[\s>+~]+", part.strip())[-1]
            compound = re.sub(r"::?[\w-]+(?:\([^)]*\))?|\[[^\]]*\]", "", compound)
            tokens = _COMPOUND_TOKEN_RE.findall(compound)
            if tokens and (tokens[0] == "img" or classes & set(tokens) or own & set(tokens)):
                bodies.append(body)
                break
    for body in bodies:
        for prop, value in _split_declarations(body):
            lowered = value.lower().strip()
            if prop == "height" and not lowered.startswith("auto"):
                return True
            if prop == "position" and lowered.startswith(("absolute", "fixed")):
                return True
    return False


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


def _compounds(part: str) -> list[set[str]]:
    return [
        set(_SIMPLE_SELECTOR_RE.findall(_STATE_PSEUDO_RE.sub("", compound))) - {"html", "body", ":root"}
        for compound in _COMBINATOR_RE.split(part.strip())
    ]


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


def find_craft_issues(html: str, features: FeatureModel | None = None) -> list[CraftIssue]:
    parser = _CraftParser()
    parser.feed(html)
    parser.close()

    source_text = all_source_text(features) if features is not None else ""
    source_lower = source_text.lower()
    palette = _source_palette(features)

    css_text = _CSS_COMMENT_RE.sub("", "\n".join(parser.css_chunks))
    rules = _innermost_rules(css_text) + [("", style) for style in parser.inline_styles]
    declarations = [(selector, prop, value) for selector, body in rules for prop, value in _split_declarations(body)]
    has_aspect_ratio = any(prop == "aspect-ratio" for _, prop, _ in declarations)

    issues: list[CraftIssue] = []
    seen: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}

    def add(rule: str, category: str, detail: str) -> None:
        detail = _shorten(detail)
        if (rule, detail) in seen or counts.get(rule, 0) >= _MAX_PER_RULE:
            return
        seen.add((rule, detail))
        counts[rule] = counts.get(rule, 0) + 1
        issues.append(CraftIssue(rule, category, detail))

    for _, prop, value in declarations:
        lowered = value.lower()
        if prop in ("transition", "transition-property") and lowered.startswith("all"):
            add("transition-all", "quality", f"{prop}: {value}")
        if prop in ("filter", "backdrop-filter", "-webkit-backdrop-filter"):
            for number, unit in _BLUR_RE.findall(value):
                if float(number) * (16 if unit.lower() == "rem" else 1) > _BLUR_LIMIT_PX:
                    add("heavy-blur", "ai_tell", f"{prop}: {value}")
                    break
        for literal in _hex_literals(value):
            if literal in _TAILWIND_VIOLETS and literal not in palette:
                add("tailwind-violet", "ai_tell", literal)
        for gradient in _gradients(value):
            colors = [(color, *_hue_and_saturation(color)) for color in _colors_in(gradient)]
            purples = [c for c, hue, sat in colors if 260 <= hue <= 300 and sat >= 0.3]
            blues = [c for c, hue, sat in colors if 190 <= hue <= 250 and sat >= 0.3]
            if purples and blues and not all(c in palette for c in purples):
                add("purple-blue-gradient", "ai_tell", gradient)

    screen_rules = _innermost_rules(_without_print_rules(css_text)) + [("", style) for style in parser.inline_styles]
    for detail in _unreplaced_outlines(screen_rules, parser.name_tags):
        add("outline-removed", "quality", detail)

    for content in parser.viewports:
        lowered = content.lower()
        scalable = _USER_SCALABLE_RE.search(lowered)
        max_scale = _MAX_SCALE_RE.search(lowered)
        if (scalable and scalable.group(1) in ("no", "0")) or (max_scale and _to_float(max_scale.group(1)) <= 1):
            add("zoom-disabled", "quality", f"viewport: {content}")

    for attr in parser.imgs:
        style = (attr.get("style") or "").lower()
        if (
            (attr.get("width") is None or attr.get("height") is None)
            and "aspect-ratio" not in style
            and not has_aspect_ratio
            and not _img_is_sized_by_css(attr, rules)
        ):
            add("img-no-dimensions", "quality", f"<img src=\"{(attr.get('src') or '')[:80]}\">")

    for detail in parser.clickables:
        add("clickable-non-control", "quality", detail)

    for detail in find_heading_level_skips(html):
        add("heading-level-skip", "quality", detail)

    for tag, text in parser.element_texts:
        for emoji in _EMOJI_RE.findall(text):
            if emoji not in source_text:
                add("emoji-icon", "quality", f"{emoji} in <{tag}>: {text}")
        if tag in ("a", "button") and text.endswith(("→", "->")) and text not in source_text:
            add("arrow-suffix", "ai_tell", f"<{tag}> {text}")

    for node in parser.text_nodes:
        for match in _PLACEHOLDER_RE.finditer(node):
            hit = match.group(0)
            if hit.lower() == "acme" and hit != "Acme":
                continue
            if hit.lower() not in source_lower:
                add("placeholder-copy", "ai_tell", hit)
        stripped = " ".join(node.split())
        if stripped and node.count("·") + node.count(" • ") >= 2 and stripped not in source_text:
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


REFINABLE_CRAFT_RULES = ("transition-all", "outline-removed", "zoom-disabled", "heading-level-skip")
_REFINABLE_CRAFT_FIXES = {
    "transition-all": "list only the properties that change instead of `all` (e.g. `transition: color .2s, background-color .2s, transform .2s`)",
    "outline-removed": "this rule removes the focus outline and no focus style for the same control replaces it; add a visible `:focus-visible` outline (e.g. `outline: 2px solid` in the accent color, `outline-offset: 2px`) for links, buttons, and form fields",
    "zoom-disabled": "remove `user-scalable=no` and any `maximum-scale` from the viewport meta so readers can zoom",
    "heading-level-skip": "rename the heading tag and carry over any tag-selector styles",
}


def find_refinable_craft_defects(html: str, features: FeatureModel | None = None) -> list[str]:
    return [
        f"{issue.detail}: {_REFINABLE_CRAFT_FIXES[issue.rule]}"
        for issue in find_craft_issues(html, features)
        if issue.rule in REFINABLE_CRAFT_RULES
    ]
