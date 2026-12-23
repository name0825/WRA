import re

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
_FONT_WEIGHT_RE = re.compile(r"\s+[1-9]00$")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u3131-\u318e]")
_LEADING_PROSE_WORDS = frozenset("a an the use using set keep pair choose primary heading headings headline headlines body title titles font fonts".split())
_HANGUL_FAMILY_RE = re.compile(r"(?:pretendard|suit\b|spoqa han sans|nanum|malgun gothic|apple sd gothic neo|gothic a1|gowun)|.*(?: kr|kr variable)$", re.IGNORECASE)
_BOOTSTRAP_BRIDGE = (
    ("--bs-body-bg", "--color-bg"),
    ("--bs-body-color", "--color-text"),
    ("--bs-primary", "--color-primary"),
    ("--bs-link-color", "--color-primary"),
    ("--bs-secondary-color", "--color-muted"),
    ("--bs-tertiary-bg", "--color-surface"),
)
_THEME_STYLE_RE = re.compile(rf"<style\b[^>]*\bid\s*=\s*[\"']?{THEME_STYLE_ID}[\"']?[^>]*>.*?</style\s*>", re.IGNORECASE | re.DOTALL)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_BLANKED_RE = re.compile(r"<script\b.*?</script\s*>|<!--.*?-->", re.IGNORECASE | re.DOTALL)
_AUTHOR_STYLE_RE = re.compile(r"""<style\b|<link\b(?=[^>]*\brel\s*=\s*["']?stylesheet)(?![^>]*\bhref\s*=\s*["']?(?:https?:)?//)""", re.IGNORECASE)


def _spec_value(design_spec: DesignSpec, group: str, field: str) -> str:
    return str(getattr(getattr(design_spec.design, group), field, "") or "").strip().rstrip(";").strip()


def _usable_color(value: str) -> bool:
    return bool(_COLOR_VALUE_RE.fullmatch(value)) and bool(_colors_in(value))


def _usable_font(value: str) -> bool:
    if not value or len(value) > 120 or re.search(r"[;{}<>]", value):
        return False
    return all(part.strip() and len(part.strip().split()) <= 4 and len(part.strip()) <= 40 for part in value.split(","))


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
        elif _usable_font(value):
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


def _skeleton_css(design_spec: DesignSpec) -> str:
    tokens = resolved_tokens(design_spec)
    declarations = [f"{token}:{value}" for token, value in tokens.items()]
    if _is_bootstrap(design_spec):
        declarations += [f"{bootstrap}:var({token})" for bootstrap, token in _BOOTSTRAP_BRIDGE]
    return (
        ":root{" + ";".join(declarations) + ";}\n"
        "body{background:var(--color-bg);color:var(--color-text);font-family:var(--font-body)}\n"
        "h1,h2,h3,h4,h5,h6{font-family:var(--font-heading)}\n"
        "a{color:var(--color-primary)}"
    )


def ensure_theme_skeleton(html: str, design_spec: DesignSpec) -> tuple[str, list[str]]:
    """Give the page a `<style id="wra-theme">` carrying the resolved design tokens and a base layer.

    It sits ahead of the page's own styles and local stylesheets, after any CDN
    framework sheet, so the framework defaults give way to the design while the
    author's own rules still win. An existing block is rewritten in place.
    """
    block = f'<style id="{THEME_STYLE_ID}" data-wra-repair="skeleton">\n{_skeleton_css(design_spec)}\n</style>'
    existing = list(_THEME_STYLE_RE.finditer(html))
    if existing:
        rebuilt = html
        for match in reversed(existing[1:]):
            rebuilt = rebuilt[:match.start()] + rebuilt[match.end():]
        first = existing[0]
        rebuilt = rebuilt[:first.start()] + block + rebuilt[first.end():]
        return rebuilt, ([] if rebuilt == html else ["refreshed wra-theme tokens"])
    close = _HEAD_CLOSE_RE.search(html)
    if close is not None:
        head = _BLANKED_RE.sub(lambda match: " " * len(match.group(0)), html[:close.start()])
        author = _AUTHOR_STYLE_RE.search(head)
        position = author.start() if author else close.start()
    else:
        opening = _HEAD_OPEN_RE.search(html)
        if opening is None:
            return html, []
        position = opening.end()
    return f"{html[:position]}{block}\n{html[position:]}", ["inserted wra-theme tokens"]
