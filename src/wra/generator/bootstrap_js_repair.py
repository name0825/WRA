import re
from html.parser import HTMLParser

from .fixed_trap_repair import mask_raw_text
from .js_repair import _line_starts, _offset

_DATA_API = frozenset({"data-bs-toggle", "data-bs-dismiss", "data-bs-ride", "data-bs-slide"})
_CSS_SUFFIX = "css/bootstrap.min.css"
_BOOTSTRAP_5_RE = re.compile(r"bootstrap[@/]5\.")
_BOOTSTRAP_JS_RE = re.compile(r"bootstrap(?:@[\d.]+)?(?:[/?+]|\.bundle|\.min|\.esm|\.m?js|$)", re.IGNORECASE)
_BOOTSTRAP_IMPORT_RE = re.compile(r"""(?:\bimport\b|\bfrom\b|\.src\s*=)[^;\n]*?["'`][^"'`\n]*bootstrap""", re.IGNORECASE)
_BOOTSTRAP_API_RE = re.compile(r"\bbootstrap\.[A-Z]\w+")
_BOOTSTRAP_EVENT_RE = re.compile(r"\.bs\.[a-z]+")
_DIRECT_TOGGLE_RE = re.compile(
    r"""classList\.(?:toggle|add|replace)\([^)]*["'`](?:show|collapse|d-none|d-block|d-flex)["'`]|\.style\.display\s*="""
)
_TOGGLE_RE = re.compile(rf"{_DIRECT_TOGGLE_RE.pattern}|\.toggle\(\s*\)")


class _Collector(HTMLParser):
    """Collect what decides whether the page needs Bootstrap JS; templates are skipped."""

    def __init__(self) -> None:
        super().__init__()
        self.stylesheets: list[str] = []
        self.sources: list[str] = []
        self.scripts: list[str] = []
        self.handlers: list[str] = []
        self.names: set[str] = set()
        self.targets: set[str] = set()
        self.elements: list[tuple[str, list[str]]] = []
        self.api_script_at: tuple[int, int] | None = None
        self.uses_data_api = False
        self._template_depth = 0
        self._in_script = False
        self._script_at = (1, 0)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "template":
            self._template_depth += 1
        if self._template_depth:
            return
        if tag == "script":
            if "src" in values:
                self.sources.append(values["src"])
            else:
                self._in_script = True
                self._script_at = self.getpos()
        elif tag == "link" and "stylesheet" in values.get("rel", "").lower():
            self.stylesheets.append(values.get("href", ""))
        self.elements.append((values.get("id", ""), values.get("class", "").split()))
        if not _DATA_API & values.keys():
            return
        self.uses_data_api = True
        self.handlers.extend(value for name, value in values.items() if name.startswith("on"))
        target = values.get("data-bs-target") or values.get("href", "")
        self.targets.add(target)
        for name in (target, values.get("id", "")):
            self.names.add(name.lstrip("#."))
        self.names.update(c for c in values.get("class", "").split() if "toggle" in c)

    def handle_endtag(self, tag: str) -> None:
        if tag == "template" and self._template_depth:
            self._template_depth -= 1
        elif tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self.scripts.append(data)
            if self.api_script_at is None and _BOOTSTRAP_API_RE.search(data):
                self.api_script_at = self._script_at


def _toggles_itself(page: _Collector) -> bool:
    """Whether the page's own code already opens a target the data API would also toggle."""
    own = {
        name
        for identifier, classes in page.elements
        if f"#{identifier}" in page.targets or any(f".{c}" in page.targets for c in classes)
        for name in classes
        if name != "show"
    }
    names = [name for name in page.names | own if name] + ["data-bs-toggle"]
    target = re.compile(rf"(?<![\w-])(?:{'|'.join(map(re.escape, names))})(?![\w-])")
    if any(_TOGGLE_RE.search(handler) for handler in page.handlers):
        return True
    return any(
        (_DIRECT_TOGGLE_RE if _BOOTSTRAP_API_RE.search(script) else _TOGGLE_RE).search(script)
        and target.search(script)
        and not _BOOTSTRAP_EVENT_RE.search(script)
        for script in page.scripts
    )


def repair_bootstrap_js(html: str) -> tuple[str, list[str]]:
    """Load the Bootstrap bundle for a page that uses its data API with only the stylesheet.

    The URL is derived from the page's own Bootstrap 5 stylesheet the way the
    browser evaluator's framework cache derives it. A page that already loads
    Bootstrap JS, or toggles the same target itself, is returned unchanged.
    """
    page = _Collector()
    page.feed(html)
    stylesheet = next((url for url in page.stylesheets if url.endswith(f"/{_CSS_SUFFIX}") and _BOOTSTRAP_5_RE.search(url)), None)
    if not stylesheet or not page.uses_data_api or _toggles_itself(page):
        return html, []
    if any(_BOOTSTRAP_JS_RE.search(url) for url in page.sources) or any(_BOOTSTRAP_IMPORT_RE.search(s) for s in page.scripts):
        return html, []
    tag = f'<script src="{stylesheet.removesuffix(_CSS_SUFFIX)}js/bootstrap.bundle.min.js"></script>\n'
    if page.api_script_at:
        at = _offset(_line_starts(html), page.api_script_at)
    else:
        closes = list(re.finditer(r"</body\s*>", mask_raw_text(html), flags=re.IGNORECASE))
        at = closes[-1].start() if closes else len(html)
    return f"{html[:at]}{tag}{html[at:]}", ["loaded the Bootstrap bundle for its data-bs attributes"]
