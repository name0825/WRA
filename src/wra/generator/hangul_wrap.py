import re
from html.parser import HTMLParser

from .fixed_trap_repair import _inject_style

_MARKER = 'data-wra-repair="hangul-wrap"'
_HANGUL = re.compile("[가-힣]")
_TARGETS = frozenset("h1 h2 h3 h4 h5 h6 p li dd".split())
_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_CLOSES_P = frozenset("address article aside blockquote dd details div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main menu nav ol p pre section table ul".split())
_CSS = ":where(html){overflow-wrap:break-word}:where(h1,h2,h3,h4,h5,h6){word-break:keep-all}@media (min-width:360px){:where(p,li,dd){word-break:keep-all}}"


class _HangulTextFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.found = False

    def _close_implied(self, names: tuple[str, ...], boundaries: tuple[str, ...]) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index] in boundaries:
                return
            if self.stack[index] in names:
                del self.stack[index:]
                return

    def handle_starttag(self, tag, attrs):
        if tag in _CLOSES_P:
            self._close_implied(("p",), ("button", "table", "td", "th"))
        if tag == "li":
            self._close_implied(("li",), ("ul", "ol", "menu"))
        elif tag in ("dd", "dt"):
            self._close_implied(("dd", "dt"), ("dl",))
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        self._close_implied((tag,), ())

    def handle_data(self, data):
        if not self.found and _HANGUL.search(data) and self.stack and self.stack[-1] not in ("script", "style"):
            self.found = not _TARGETS.isdisjoint(self.stack)


def _has_hangul_text(html: str) -> bool:
    finder = _HangulTextFinder()
    finder.feed(html)
    finder.close()
    return finder.found


def repair_hangul_wrap(html: str) -> tuple[str, list[str]]:
    """Keep Hangul words intact when headings and body text wrap.

    Browsers default to `word-break: normal`, which may break between any two
    Hangul syllables. A zero-specificity `keep-all` rule breaks at spaces only:
    on headings at every width, on paragraphs and list text from 360px up,
    because on narrower screens it can push a page wider than the viewport.
    `overflow-wrap: break-word` still splits a single word that is wider than
    its container; it is set on the root and inherited, so it does not override
    an `overflow-wrap: anywhere` inherited from an ancestor. Author rules that
    set `word-break` explicitly keep winning because `:where()` adds no
    specificity.
    """
    if _MARKER in html or not _has_hangul_text(html):
        return html, []
    return _inject_style(html, _CSS, "hangul-wrap"), ["added word-break: keep-all to Hangul text"]
