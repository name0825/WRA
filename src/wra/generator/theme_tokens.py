import re

from wra.browser.contrast import contrast_ratio
from wra.designer.schema import DesignSpec
from wra.validator.craft import _colors_in

THEME_STYLE_ID = "wra-theme"

_FIELDS = (
    ("--color-bg", "color_system", "background"),
    ("--color-surface", "color_system", "surface"),
    ("--color-text", "color_system", "text"),
    ("--color-muted", "color_system", "muted_text"),
    ("--color-primary", "color_system", "primary"),
    ("--color-accent", "color_system", "accent"),
    ("--font-heading", "typography", "heading"),
    ("--font-body", "typography", "body"),
)

_FONT_STACK = '"Noto Sans KR", system-ui, -apple-system, "Segoe UI", "Malgun Gothic", sans-serif'

DEFAULT_TOKENS = {
    "--color-bg": "#ffffff",
    "--color-surface": "#f4f6f8",
    "--color-text": "#1f2430",
    "--color-muted": "#566070",
    "--color-primary": "#1f4fd8",
    "--color-accent": "#0b7a75",
    "--font-heading": _FONT_STACK,
    "--font-body": _FONT_STACK,
}

_COLOR_VALUE_RE = re.compile(r"#[0-9a-f]{3,8}|(?:rgb|hsl)a?\([^()]*\)", re.IGNORECASE)
_GENERIC_FAMILY_RE = re.compile(r"\b(?:sans-serif|serif|monospace|system-ui|cursive|fantasy)\b", re.IGNORECASE)
_COLOR_LITERAL_RE = re.compile(r"#[0-9a-f]{3,8}(?!\w)|(?:rgb|hsl)a?\([^()]*\)", re.IGNORECASE)
_FONT_PROSE_RE = re.compile(r"[\u2014\u2013;:(]|\s-\s|\.(?=\s|$)|\b(?:with|for|and|as|in|on|at)\b", re.IGNORECASE)
_FONT_WEIGHT_RE = re.compile(r"(?:\s+[1-9]00)+$")
_QUOTED_WEIGHT_RE = re.compile(r"""(?<=[^\s"'])(?:\s+[1-9]00)+(?=\s*["'])""")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u3131-\u318e]")
_LEADING_PROSE_WORDS = frozenset("a an the use using set keep pair choose primary heading headings headline headlines body title titles font fonts".split())
_HANGUL_FAMILY_RE = re.compile(r"(?:pretendard|suit\b|spoqa han sans|nanum|malgun gothic|apple sd gothic neo|gothic a1|gowun)|.*(?: kr|kr variable)$", re.IGNORECASE)
_CSS_IDENTIFIER = r"(?:--|-?(?:[A-Za-z_]|[^\x00-\x7f]))(?:[A-Za-z0-9_-]|[^\x00-\x7f])*"
_CSS_FAMILY_RE = re.compile(rf"""\"[^"\\\n]*\"|'[^'\\\n]*'|var\(\s*--[\w-]+\s*\)|{_CSS_IDENTIFIER}(?:\s+{_CSS_IDENTIFIER})*""")
_FONT_DETAIL_RE = re.compile(r"\d\s*(?:px|r?em|pt|%)|\d\.\d|^(?:본문|제목|행간|자간|줄\s*간격|굵기|두께|크기|글꼴|폰트)(?:은|는|용)?(?!\S)", re.IGNORECASE)
_BOOTSTRAP_BRIDGE = (
    ("--bs-body-bg", "--color-bg"),
    ("--bs-body-color", "--color-text"),
    ("--bs-primary", "--color-primary"),
    ("--bs-link-color", "--color-primary"),
    ("--bs-secondary-color", "--color-muted"),
    ("--bs-tertiary-bg", "--color-surface"),
)
_THEME_ID_RE = re.compile(rf"\bid\s*=\s*[\"']?{THEME_STYLE_ID}[\"']?", re.IGNORECASE)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_BLANKED_RE = re.compile(r"<script\b.*?</script\s*>|<!--.*?-->", re.IGNORECASE | re.DOTALL)
_COLOR_SCHEME_RE = re.compile(r"(?<![\w-])color-scheme\s*:", re.IGNORECASE)
_META_SCHEME_RE = re.compile(r"""<meta\b[^>]*\bname\s*=\s*["']?color-scheme\b""", re.IGNORECASE)
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_THEME_TOKEN_RE = re.compile(r"\[data-(?:[\w-]*-)?(?:theme|mode|color-scheme)\]|\.(?:(?:theme|mode)-)?(?:light|dark)(?:-(?:theme|mode))?(?![\w-])", re.IGNORECASE)
_ROOT_COMPOUND_RE = re.compile(r"(?:html|body|:root)(?![\w-])", re.IGNORECASE)
_PREFERS_SCHEME_RE = re.compile(r"@media[^{};]*prefers-color-scheme[^{};]*\{", re.IGNORECASE)
_COLOR_BG_RE = re.compile(r"(?<![\w-])--color-bg\s*:")
_BACKGROUND_RE = re.compile(r"(?<![\w-])background(?:-color)?\s*:", re.IGNORECASE)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_NOSCRIPT_RE = re.compile(r"<noscript\b.*?</noscript\s*>", re.IGNORECASE | re.DOTALL)
_SCRIPT_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
_SCRIPT_SCHEME_RE = re.compile(r"""\.style\.colorScheme\s*=(?!=)|setProperty\(\s*["']color-scheme["']""")
_ROOT_INLINE_SCHEME_RE = re.compile(r"""<(?:html|body)\b[^>]*\bstyle\s*=\s*["'][^>]*?(?<![\w-])color-scheme\s*:""", re.IGNORECASE)
_AUTHOR_STYLE_RE = re.compile(r"""<style\b|<link\b(?=[^>]*\brel\s*=\s*["']?stylesheet)(?![^>]*\bhref\s*=\s*["']?(?:https?:)?//)""", re.IGNORECASE)
_STYLE_ELEMENT_RE = re.compile(r"<!--.*?-->|<script\b.*?</script\s*>|(?P<open><style\b[^>]*>)(?P<css>.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
_CSS_OPAQUE_RE = re.compile(r"""/\*.*?(?:\*/|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|\\.|(?<=url\()(?!\s*["'])[^)]*""", re.IGNORECASE | re.DOTALL)
_SELF_REFERENCE_RE = re.compile(r"\s*(--[^\s:]+)\s*:\s*(?i:var)\(\s*\1\s*(?=[,)])(.*?)\)\s*(?:!\s*(?i:important)\s*)?", re.DOTALL)


def _spec_value(design_spec: DesignSpec, group: str, field: str) -> str:
    return str(getattr(getattr(design_spec.design, group), field, "") or "").strip().rstrip(";").strip()


def _usable_color(value: str) -> bool:
    return bool(_COLOR_VALUE_RE.fullmatch(value)) and bool(_colors_in(value))


def _usable_font(value: str) -> bool:
    if not value or len(value) > 120 or re.search(r"[;{}<>]", value):
        return False
    return all(_CSS_FAMILY_RE.fullmatch(part.strip()) and len(part.strip().split()) <= 4 and len(part.strip()) <= 40 and not _FONT_DETAIL_RE.search(part.strip().strip("\"'")) for part in value.split(","))


def _extractable_color(literal: str) -> bool:
    arguments = literal.partition("(")[2][:-1].replace("deg", "")
    return _usable_color(literal) and re.fullmatch(r"[\d\s.,%/+-]*", arguments) is not None


def _color_value(value: str) -> str:
    if _usable_color(value):
        return value
    leading = _COLOR_LITERAL_RE.match(value)
    if leading:
        return leading.group(0) if _extractable_color(leading.group(0)) else ""
    literals = {literal for literal in _COLOR_LITERAL_RE.findall(value) if _extractable_color(literal)}
    return literals.pop() if len(literals) == 1 else ""


def _is_font_name(name: str) -> bool:
    words = name.split()
    return (
        0 < len(words) <= 4
        and len(name) <= 40
        and not re.search(r"[;{}<>\"\\]", name)
        and not _FONT_DETAIL_RE.search(name)
        and words[0].lower() not in _LEADING_PROSE_WORDS
        and all(word[0].isupper() or word[0].isdigit() or _HANGUL_RE.match(word[0]) for word in words)
    )


def _prose_font(value: str) -> str:
    families = []
    for segment in _FONT_PROSE_RE.split(value, 1)[0].split(","):
        named = " ".join(segment.split()).strip("\"'").strip()
        bare = _FONT_WEIGHT_RE.sub("", named)
        if _GENERIC_FAMILY_RE.fullmatch(bare):
            families.append(bare)
        elif _is_font_name(bare):
            families.append(f'"{bare}"')
        else:
            break
        if bare != named:
            break
    names = [family for family in families if family.startswith('"')]
    if not names:
        return ""
    if not any(_GENERIC_FAMILY_RE.fullmatch(family) for family in families):
        first = names[0].strip('"')
        if "Mono" in first or "Code" in first:
            families.append("monospace")
        elif ("Serif" in first or "Myeongjo" in first or "Batang" in first) and "Sans" not in first:
            families.append("serif")
        else:
            families.append("sans-serif")
    return ", ".join(families)


def _family_name(family: str) -> str:
    return _FONT_WEIGHT_RE.sub("", family.strip().strip("\"'").strip())


def _family_key(family: str) -> str:
    return _family_name(family).lower()


def _with_hangul_fallback(stack: str, body_stack: str) -> str:
    families = [family.strip() for family in stack.split(",")]
    keys = [_family_key(family) for family in families]
    if "monospace" not in keys or any(_HANGUL_FAMILY_RE.match(key) for key in keys):
        return stack
    hangul = next((name for name in map(_family_name, body_stack.split(",")) if _HANGUL_FAMILY_RE.match(name) and _is_font_name(name)), "")
    if not hangul:
        return stack
    additions = []
    for family in ("Consolas", "Menlo", f'"{hangul}"', '"Apple SD Gothic Neo"', '"Malgun Gothic"'):
        if _family_key(family) not in keys:
            keys.append(_family_key(family))
            additions.append(family)
    position = keys.index("monospace")
    return ", ".join(families[:position] + additions + families[position:])


def resolved_tokens(design_spec: DesignSpec) -> dict[str, str]:
    """Each token from the design spec when it is a usable colour or font list, else the neutral default."""
    tokens = {}
    for token, group, field in _FIELDS:
        value = _spec_value(design_spec, group, field)
        if token.startswith("--color-"):
            tokens[token] = _color_value(value) or DEFAULT_TOKENS[token]
        elif _usable_font(value := _QUOTED_WEIGHT_RE.sub("", value)):
            tokens[token] = value if _GENERIC_FAMILY_RE.search(value) else f"{value}, sans-serif"
        else:
            tokens[token] = _prose_font(value) or DEFAULT_TOKENS[token]
    for token in ("--font-heading", "--font-body"):
        tokens[token] = _with_hangul_fallback(tokens[token], tokens["--font-body"])
    return tokens


def root_block(design_spec: DesignSpec) -> str:
    declarations = []
    for token, group, field in _FIELDS:
        value = _spec_value(design_spec, group, field)
        if value:
            declarations.append(f"{token}:{value}")
    if not declarations:
        return ""
    return ":root{" + ";".join(declarations) + ";}"


def injected_root_block(design_spec: DesignSpec) -> str:
    return ":root{" + ";".join(f"{token}:{value}" for token, value in resolved_tokens(design_spec).items()) + ";}"


def _is_bootstrap(design_spec: DesignSpec) -> bool:
    return "bootstrap" in design_spec.design.framework.css.name.lower()


def _is_dark(color: str) -> bool:
    literals = _colors_in(color)
    if not literals:
        return False
    rgb = tuple(int(literals[0][index:index + 2], 16) for index in (1, 3, 5))
    return contrast_ratio(rgb, (0, 0, 0)) * 0.05 - 0.05 < 0.179


def _toggles_theme(selector: str, body: str) -> bool:
    """A theme class or attribute on the root or scoping the page, changing its background."""
    sets_token = _COLOR_BG_RE.search(body) is not None
    if not sets_token and not _BACKGROUND_RE.search(body):
        return False
    for part in re.sub(r"\[\s*([\w-]+)[^\]]*\]", r"[\1]", selector).split(","):
        compounds = [compound for compound in re.split(r"[\s>+~]+", part.strip()) if compound]
        for index, compound in enumerate(compounds):
            token = _THEME_TOKEN_RE.search(compound)
            if token and (_ROOT_COMPOUND_RE.match(compound) or index < len(compounds) - 1 or (sets_token and token.group(0) == compound)):
                return True
    return False


def _scheme_media_changes_background(sheet: str) -> bool:
    for media in _PREFERS_SCHEME_RE.finditer(sheet):
        depth, end = 1, media.end()
        while end < len(sheet) and depth:
            depth += {"{": 1, "}": -1}.get(sheet[end], 0)
            end += 1
        for selector, body in _CSS_RULE_RE.findall(sheet[media.end():end]):
            on_root = any(_ROOT_COMPOUND_RE.match(part.strip()) for part in selector.split(","))
            if _COLOR_BG_RE.search(body) or (on_root and _BACKGROUND_RE.search(body)):
                return True
    return False


def _is_theme_block(element: re.Match) -> bool:
    return element.group("open") is not None and _THEME_ID_RE.search(element.group("open")) is not None


def without_theme_block(html: str) -> str:
    """The page without its live `wra-theme` block and its HTML comments."""
    return _STYLE_ELEMENT_RE.sub(lambda element: "" if _is_theme_block(element) or element.group(0).startswith("<!--") else element.group(0), html)


def _declares_color_scheme(html: str) -> bool:
    page = without_theme_block(html)
    css = [element.group("css") for element in _STYLE_ELEMENT_RE.finditer(page) if element.group("css") is not None]
    for sheet in (_CSS_OPAQUE_RE.sub(" ", sheet) for sheet in css):
        if _COLOR_SCHEME_RE.search(sheet):
            return True
        if _scheme_media_changes_background(sheet) or any(_toggles_theme(selector, body) for selector, body in _CSS_RULE_RE.findall(sheet)):
            return True
    scripts = _SCRIPT_RE.findall(_COMMENT_RE.sub(" ", page))
    if any(_SCRIPT_SCHEME_RE.search(script) for script in scripts):
        return True
    markup = _BLANKED_RE.sub(" ", page)
    return _ROOT_INLINE_SCHEME_RE.search(markup) is not None or _META_SCHEME_RE.search(markup) is not None


def _skeleton_css(design_spec: DesignSpec, author_scheme: bool) -> str:
    tokens = resolved_tokens(design_spec)
    declarations = [f"{token}:{value}" for token, value in tokens.items()]
    if not author_scheme and _is_dark(tokens["--color-bg"]):
        declarations.append("color-scheme:dark")
    if _is_bootstrap(design_spec):
        declarations += [f"{bootstrap}:var({token})" for bootstrap, token in _BOOTSTRAP_BRIDGE]
    return (
        ":root{" + ";".join(declarations) + ";}\n"
        "body{background:var(--color-bg);color:var(--color-text);font-family:var(--font-body)}\n"
        "h1,h2,h3,h4,h5,h6{font-family:var(--font-heading)}\n"
        "a{color:var(--color-primary)}"
    )


def _closes_at_end(fallback: str) -> bool:
    depth = 0
    for char in fallback:
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth < 0:
            return False
    return depth == 0


def _self_references(css: str) -> list[tuple[int, int, str]]:
    """Spans of `--x: var(--x)` declarations outside `@theme`, with the property name."""
    masked = _CSS_OPAQUE_RE.sub(lambda match: (" " if match.group(0).startswith("/*") else "_") * len(match.group(0)), css)
    spans = []
    theme_blocks: list[bool] = []
    start = parens = 0
    for index, char in enumerate(masked + "}"):
        if char == "(":
            parens += 1
        elif char == ")":
            parens = max(parens - 1, 0)
        if char not in "{};" or (char == ";" and parens):
            continue
        segment = masked[start:index]
        if char == "{":
            theme_blocks.append(segment.strip().lower().startswith("@theme") or any(theme_blocks[-1:]))
        else:
            match = _SELF_REFERENCE_RE.fullmatch(segment)
            if match and theme_blocks and not theme_blocks[-1] and _closes_at_end(match.group(2)):
                end = index + 1 if char == ";" and index < len(css) else start + len(segment.rstrip())
                spans.append((start + match.start(1), end, match.group(1)))
            if char == "}" and theme_blocks:
                theme_blocks.pop()
        start, parens = index + 1, 0
    return spans


def drop_self_referencing_tokens(html: str) -> tuple[str, list[str]]:
    """Delete author declarations such as `--x: var(--x)`, which are cycles.

    A cycle makes the property invalid, hiding the injected token. `@theme`
    blocks are left alone: Tailwind builds utilities from them.
    """
    removals = []
    for element in _STYLE_ELEMENT_RE.finditer(html):
        if element.group("css") is None or "data-wra-repair" in element.group("open").lower():
            continue
        offset = element.start("css")
        removals += [(offset + start, offset + end, name) for start, end, name in _self_references(element.group("css"))]
    for start, end, _ in reversed(removals):
        html = html[:start] + html[end:]
    return html, [f"removed self-referencing {name}" for _, _, name in removals]


def ensure_theme_skeleton(html: str, design_spec: DesignSpec) -> tuple[str, list[str]]:
    """Give the page a `<style id="wra-theme">` carrying the resolved design tokens and a base layer.

    It sits ahead of the page's own styles and local stylesheets, after any CDN
    framework sheet, so the framework defaults give way to the design while the
    author's own rules still win. An existing block is rewritten in place.
    """
    block = f'<style id="{THEME_STYLE_ID}" data-wra-repair="skeleton">\n{_skeleton_css(design_spec, _declares_color_scheme(html))}\n</style>'
    existing = [element for element in _STYLE_ELEMENT_RE.finditer(html) if _is_theme_block(element)]
    if existing:
        rebuilt = html
        for match in reversed(existing[1:]):
            rebuilt = rebuilt[:match.start()] + rebuilt[match.end():]
        first = existing[0]
        rebuilt = rebuilt[:first.start()] + block + rebuilt[first.end():]
        return rebuilt, ([] if rebuilt == html else ["refreshed wra-theme tokens"])
    markup = _STYLE_ELEMENT_RE.sub(lambda element: (element.group("open") or "").ljust(len(element.group(0))), html)
    markup = _NOSCRIPT_RE.sub(lambda match: " " * len(match.group(0)), markup)
    close = _HEAD_CLOSE_RE.search(markup)
    if close is not None:
        author = _AUTHOR_STYLE_RE.search(markup[:close.start()])
        position = author.start() if author else close.start()
    else:
        opening = _HEAD_OPEN_RE.search(markup)
        if opening is None:
            return html, []
        position = opening.end()
    return f"{html[:position]}{block}\n{html[position:]}", ["inserted wra-theme tokens"]
