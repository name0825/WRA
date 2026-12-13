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
