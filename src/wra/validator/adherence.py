import re
from urllib.parse import unquote

from wra.core.models import FrameworkConfig
from wra.designer.schema import DesignSpec
from wra.generator.theme_tokens import _PREFERS_SCHEME_RE, DEFAULT_TOKENS, _color_value, _spec_value, resolved_tokens
from wra.validator.craft import _colors_in, _hue_and_saturation, _without_print_rules
from wra.validator.syntax import _SCRIPT_BLOCK_RE, _STYLE_ATTR_RE, _STYLE_BLOCK_RE, _extract_css_text
from wra.validator.tokens import extract_visible_text
from wra.validator.visual import _references_image

FRAMEWORK_THEME_PREFIX = "framework theme not applied"
DIRECTIVE_PREFIX = "brief directive not met"
ROLE_PREFIX = "design role not followed"

_CLASS_ATTR_RE = re.compile(r'class\s*=\s*"([^"]*)"', re.IGNORECASE)
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_THEME_STYLE_RE = re.compile(r"<style\b[^>]*\bid\s*=\s*[\"']?wra-theme[\"']?[^>]*>.*?</style\s*>", re.IGNORECASE | re.DOTALL)
_TOKEN_USE_RE = re.compile(r"var\(\s*--(?:color|font)-")
_STYLE_ELEMENT_RE = re.compile(r"(<style\b[^>]*>)(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_GENERIC_FAMILIES = frozenset("sans-serif serif monospace system-ui cursive fantasy -apple-system blinkmacsystemfont ui-sans-serif ui-serif ui-monospace".split())
_BASE_ROLES = {
    "--color-bg": (("body", "html"), ("background", "background-color")),
    "--color-text": (("body", "html"), ("color",)),
    "--color-primary": (("a",), ("color",)),
    "--font-heading": (("h1", "h2", "h3"), ("font-family", "font")),
    "--font-body": (("body", "html"), ("font-family", "font")),
}
_ROLE_FIELDS = {"--color-bg": "background", "--color-text": "text", "--color-primary": "primary"}
_BROWSER_DEFAULT_COLORS = frozenset({"#000000", "#0000ee", "#551a8b", "#efefef", "#f0f0f0"})


def _theme_text(html: str) -> str:
    return "\n".join([_extract_css_text(html), *_CLASS_ATTR_RE.findall(html), *_SCRIPT_BLOCK_RE.findall(html)])


def find_unapplied_design_tokens(html: str, design_spec: DesignSpec, frameworks: FrameworkConfig) -> list[str]:
    """Flag a page that loads the designed CSS framework but uses none of the designed colours.

    The injected `wra-theme` block does not count as the page using them; a colour
    literal or a `var(--color-*)` / `var(--font-*)` reference outside it does.
    """
    designed = {color for value in design_spec.design.color_system.model_dump().values() for color in _colors_in(str(value))}
    if not designed:
        return []
    if frameworks.find_css(design_spec.design.framework.css.name) is not None:
        authored = _theme_text(_THEME_STYLE_RE.sub("", html))
        if not (designed & set(_colors_in(authored)) or _TOKEN_USE_RE.search(authored)):
            return [
                f"{FRAMEWORK_THEME_PREFIX}: none of the designed colours ({', '.join(sorted(designed))}) appear in the page's CSS, "
                f"so the {design_spec.design.framework.css.name} defaults are showing instead of the design"
            ]
    usage = token_usage(html, design_spec)
    if any(entry["applied"] for entry in usage.values()):
        return []
    return [f"{FRAMEWORK_THEME_PREFIX}: the page's own CSS overrides every design token ({', '.join(usage)}), so the designed theme is not showing"]


def _family_keys(stack: str) -> list[str]:
    return [re.sub(r"\s+[1-9]00$", "", family.strip().strip("\"'").strip()).lower() for family in stack.split(",") if family.strip()]


def _primary_family(token: str, stack: str) -> str | None:
    """The named family a font token asks for; None for a purely generic or default stack."""
    if stack == DEFAULT_TOKENS[token]:
        return None
    return next((key for key in _family_keys(stack) if key not in _GENERIC_FAMILIES), None)


def _without_scheme_rules(css: str) -> str:
    while match := _PREFERS_SCHEME_RE.search(css):
        depth, end = 1, match.end()
        while end < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        css = css[:match.start()] + css[end:]
    return css


def _author_rules(html: str) -> list[tuple[list[str], list[tuple[str, str]]]]:
    css = "\n".join(body for tag, body in _STYLE_ELEMENT_RE.findall(_THEME_STYLE_RE.sub("", html)) if "data-wra-repair" not in tag.lower())
    rules = []
    for selector, body in _CSS_RULE_RE.findall(_without_scheme_rules(_without_print_rules(_CSS_COMMENT_RE.sub(" ", css)))):
        declarations = [(name.strip().lower(), value.strip()) for name, separator, value in (part.partition(":") for part in body.split(";")) if separator]
        rules.append(([part.strip().lower() for part in selector.split(",")], declarations))
    return rules


def token_usage(html: str, design_spec: DesignSpec) -> dict[str, dict]:
    """Per token: `var()` references, literal uses of its value, and whether it still reaches the page."""
    tokens = resolved_tokens(design_spec)
    authored = _theme_text(_THEME_STYLE_RE.sub("", html))
    rules = _author_rules(html)
    without_tokens = re.sub(r"(?<![\w-])--(?:color|font)-[\w-]+\s*:[^;}\"]*", " ", authored)
    literals = _colors_in(without_tokens)
    haystack = _font_haystack(_THEME_STYLE_RE.sub("", html))
    usage = {}
    for token, value in tokens.items():
        is_color = token.startswith("--color-")
        wanted = set(_colors_in(value)) if is_color else _primary_family(token, value)
        declared = [declared_value for selectors, declarations in rules if {":root", "html", "body"} & set(selectors) for name, declared_value in declarations if name == token]
        if is_color:
            redeclared = bool(declared) and not any(wanted & set(_colors_in(item)) or "var(" in item or not _colors_in(item) for item in declared)
            literal = sum(1 for color in literals if color in wanted)
        else:
            redeclared = bool(declared) and not any("var(" in item or _family_keys(item)[:1] == _family_keys(value)[:1] for item in declared)
            literal = int(wanted is not None and re.sub(r"[^a-z0-9가-힣]", "", wanted) in haystack and not declared)
        references = len(re.findall(rf"var\(\s*{token}(?![\w-])", authored))
        applied = literal > 0 or (references > 0 and not redeclared)
        if not applied and token in _BASE_ROLES and not redeclared:
            selectors_of_role, properties = _BASE_ROLES[token]
            applied = not any(
                set(selectors_of_role) & set(selectors) and any(name in properties and token not in item and item.lower() not in ("inherit", "unset") for name, item in declarations)
                for selectors, declarations in rules
            )
        usage[token] = {"var": references, "literal": literal, "applied": applied}
    return usage


def _opaque_color(value: str | None) -> str | None:
    """A computed `rgb()` colour as hex; None when transparent, translucent or a derived colour space."""
    match = re.fullmatch(r"rgba?\((\d+), (\d+), (\d+)(?:, ([\d.]+))?\)", value or "")
    if match is None or float(match.group(4) or 1) < 1:
        return None
    return "#{:02x}{:02x}{:02x}".format(*(int(match.group(index)) for index in (1, 2, 3)))


def _close(color: str, other: str, tolerance: int) -> bool:
    return all(abs(int(color[index:index + 2], 16) - int(other[index:index + 2], 16)) <= tolerance for index in (1, 3, 5))


def _shade_of(color: str, other: str) -> bool:
    (hue, saturation), (other_hue, other_saturation) = _hue_and_saturation(color), _hue_and_saturation(other)
    return saturation >= 0.25 and other_saturation >= 0.25 and min(abs(hue - other_hue), 360 - abs(hue - other_hue)) <= 12


def find_token_role_deviations(measured: dict, design_spec: DesignSpec, brand_colors: list[str] | None = None) -> list[str]:
    """Body, heading, link and primary button styles the browser computed away from the design."""
    designed = {color for value in design_spec.design.color_system.model_dump().values() for color in _colors_in(str(value))}
    if not measured or not designed:
        return []
    tokens = resolved_tokens(design_spec)
    allowed = designed | {color for entry in brand_colors or [] for color in _colors_in(entry)}
    allowed |= {color for token, value in tokens.items() if token.startswith("--color-") for color in _colors_in(value)}

    def stray(values: list[str], shades: bool) -> str | None:
        colors = [color for color in map(_opaque_color, values) if color]
        if not colors or any(color in _BROWSER_DEFAULT_COLORS or any(_close(color, other, 3 if shades else 16) or (shades and _shade_of(color, other)) for other in allowed) for color in colors):
            return None
        return colors[0]

    findings = []
    for role, key, token, shades in (
        ("body background", "bodyBackground", "--color-bg", False),
        ("body text", "bodyColor", "--color-text", False),
        ("link colour", "linkColors", "--color-primary", True),
        ("primary button", "buttonColors", "--color-primary", True),
    ):
        if not _color_value(_spec_value(design_spec, "color_system", _ROLE_FIELDS[token])):
            continue
        value = measured.get(key) or []
        color = stray(value if isinstance(value, list) else [value], shades)
        if color:
            findings.append(f"{ROLE_PREFIX}: `{role}` computes to {color}, not a designed colour; {token} is {tokens[token]}")

    wanted = {family for token in ("--font-heading", "--font-body") if (family := _primary_family(token, tokens[token]))}
    fallbacks = _GENERIC_FAMILIES | set(_family_keys(DEFAULT_TOKENS["--font-body"]))
    mono_designed = re.search(r"mono|모노", " ".join(map(str, design_spec.design.typography.model_dump().values())), re.IGNORECASE) is not None
    for role, key, token in (("body font", "bodyFont", "--font-body"), ("heading font", "headingFonts", "--font-heading")):
        if _primary_family(token, tokens[token]) is None:
            continue
        value = measured.get(key) or []
        stacks = [_family_keys(stack) for stack in (value if isinstance(value, list) else [value]) if stack]
        if stacks and all(not wanted & set(keys) and keys[0] not in fallbacks and not (mono_designed and "mono" in keys[0]) for keys in stacks):
            findings.append(f"{ROLE_PREFIX}: `{role}` computes to {stacks[0][0]}, not the designed family; {token} is {tokens[token]}")
    return findings


def _font_haystack(html: str) -> str:
    raw = "\n".join([*_STYLE_BLOCK_RE.findall(html), *_STYLE_ATTR_RE.findall(html), *_LINK_TAG_RE.findall(html)])
    return re.sub(r"[^a-z0-9가-힣]", "", unquote(raw).lower())


def find_directive_deviations(html: str, palette: list[str], fonts: list[str], logo: str | None, nav: list[str]) -> list[str]:
    """Brief-level palette, font, logo and navigation directives the page does not carry."""
    findings: list[str] = []

    wanted = {color for entry in palette for color in _colors_in(entry)}
    if wanted:
        present = set(_colors_in(_theme_text(html)))
        missing = sorted(wanted - present)
        if missing:
            findings.append(f"{DIRECTIVE_PREFIX}: palette colours not used in the page CSS: {', '.join(missing)}")

    if fonts:
        haystack = _font_haystack(html)
        missing_fonts = [font for font in dict.fromkeys(fonts) if re.sub(r"[^a-z0-9가-힣]", "", font.lower()) not in haystack]
        if missing_fonts:
            findings.append(f"{DIRECTIVE_PREFIX}: fonts not referenced in the page CSS: {', '.join(missing_fonts)}")

    if logo:
        reference = logo.replace("\\", "/")
        if not _references_image(html, reference) and reference not in html:
            findings.append(f"{DIRECTIVE_PREFIX}: logo {reference} is not referenced by the page")

    if nav:
        visible = extract_visible_text(html).lower()
        missing_nav = [label for label in dict.fromkeys(nav) if label.strip() and label.strip().lower() not in visible]
        if missing_nav:
            findings.append(f"{DIRECTIVE_PREFIX}: navigation labels not on the page: {', '.join(missing_nav)}")

    return findings
