import re
from html.parser import HTMLParser

from .fixed_trap_repair import _inject_style

_MARKER = 'data-wra-repair="reduced-motion"'
_CSS_COMMENT_OR_STRING = re.compile(r"""/\*.*?(?:\*/|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?""", re.DOTALL)
_MOTION = re.compile(r"@(?:-webkit-)?keyframes\b|(?<![\w-])(?:-webkit-)?(?:animation|transition)(?:-[a-z]+)*\s*:(?!\s*none\b)", re.IGNORECASE)
_REDUCE_RULE = re.compile(r"@media[^{};]*\(\s*prefers-reduced-motion\s*(?::\s*reduce\s*)?\)", re.IGNORECASE)
_KEYFRAMES = re.compile(r"@(?:-(?:webkit|moz|o)-)?keyframes\s+([\w-]+)\s*\{", re.IGNORECASE)
_HIDING = re.compile(
    r"(?<![\w-])(?:opacity|visibility|display|(?:-webkit-)?clip-path)\s*:"
    r"|(?<![\w-])(?:(?:-webkit-)?transform|translate)\s*:[^;{}]*?(?<![\d.])[1-9]\d{2,}(?:\.\d+)?(?:%|v[wh])",
    re.IGNORECASE,
)
_ANIMATION = re.compile(r"(?<![\w-])(?:-(?:webkit|moz|o)-)?animation(-name|-iteration-count)?\s*:([^;{}]*)", re.IGNORECASE)
_LIST_COMMA = re.compile(r",(?![^()]*\))")
_ENDLESS_PROPERTY = re.compile(r"(?<![\w-])--[\w-]+\s*:[^;{}]*\binfinite\b")
_END_ANIMATIONS ="animation-duration:0.01ms!important;animation-delay:0s!important;animation-iteration-count:1!important;"


class _CssCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[str] = []
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        self.in_style = tag == "style"
        self.chunks += [f"{{{value}}}" for name, value in attrs if name == "style" and value]

    def handle_endtag(self, tag):
        self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.chunks.append(data)


def _page_css(html: str) -> str:
    collector = _CssCollector()
    collector.feed(html)
    collector.close()
    return _CSS_COMMENT_OR_STRING.sub(" ", "\n".join(collector.chunks))


def _hiding_keyframes(css: str) -> tuple[set[str], set[str]]:
    """All keyframe names, and those whose frames can hide what they animate."""
    names, hiding = set(), set()
    for match in _KEYFRAMES.finditer(css):
        depth, end = 1, match.end()
        while end < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        names.add(match.group(1))
        if _HIDING.search(css, match.end(), end):
            hiding.add(match.group(1))
    return names, hiding


def _loops_hiding_content(css: str) -> bool:
    names, hiding = _hiding_keyframes(css)
    if not hiding:
        return False
    endless_variable = _ENDLESS_PROPERTY.search(css) is not None
    for block in re.split(r"[{}]", css):
        declarations = _ANIMATION.findall(block)
        used = set()
        for kind, value in declarations:
            if kind.lower() == "-iteration-count":
                continue
            for item in _LIST_COMMA.split(value):
                found = names & set(re.findall(r"[\w-]+", item))
                used |= found
                if endless_variable and "var(" in item:
                    return True
                if not kind and re.search(r"\binfinite\b", item) and (found & hiding or "var(" in item):
                    return True
        if any(kind.lower() == "-iteration-count" and re.search(r"\binfinite\b|var\(", value) for kind, value in declarations):
            if not used or used & hiding:
                return True
    return False


def repair_reduced_motion(html: str) -> tuple[str, list[str]]:
    """Calm the page's motion for visitors who ask for reduced motion.

    Animations still run once, near-instantly, so fill modes leave entrance
    content in its final state. Colour and opacity transitions are kept. When
    an endless animation drives visibility, as in a crossfade, animations are
    left running because ending them could hide content for good.
    """
    if _MARKER in html:
        return html, []
    css = _page_css(html)
    if not _MOTION.search(css) or _REDUCE_RULE.search(css):
        return html, []
    animations = "" if _loops_hiding_content(css) else _END_ANIMATIONS
    style = (
        "@media (prefers-reduced-motion: reduce){*,*::before,*::after{scroll-behavior:auto!important;"
        f"{animations}transition-property:color,background-color,border-color,outline-color,opacity!important}}}}"
    )
    return _inject_style(html, style, "reduced-motion"), ["added a prefers-reduced-motion rule"]
