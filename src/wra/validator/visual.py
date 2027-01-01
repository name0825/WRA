import logging
import re
from html.parser import HTMLParser
from urllib.parse import unquote

from wra.browser.models import BrowserEvaluationResult, ClippedTable, MobileMenuProbe
from wra.core.models import FeatureModel
from wra.validator.syntax import find_css_truncation

logger = logging.getLogger(__name__)

UNSTYLED_PREFIX = "Unstyled:"
IMAGES_DROPPED_PREFIX = "Images dropped:"
IMAGES_MISSING_PREFIX = "Images missing:"
LOW_CONTRAST_PREFIX = "Low contrast:"
HOVER_CONTRAST_PREFIX = "Hover contrast:"
BROKEN_IMAGE_PREFIX = "Broken image:"
EXPOSED_MARKUP_PREFIX = "Exposed markup:"
OVERFLOW_PREFIX = "Horizontal overflow:"
CLIPPED_TABLE_PREFIX = "Clipped table:"
CLIPPED_TEXT_PREFIX = "Clipped text:"
SCROLLABLE_TABLE_PREFIX = "Scrollable table:"
HIDDEN_COLUMN_PREFIX = "Hidden table column:"
_SMALL_TABLE_MAX_COLUMNS = 4
_HIDDEN_COLUMN_FIX = "A table this small must show every column without sideways scrolling: on narrow screens remove the table's fixed `min-width` and any `white-space:nowrap`, and reduce the cell padding. If it still does not fit, stack each row into a block (`thead` visually hidden, `tr` and `td` as `display:block`) and label each value with its column name, e.g. `td::before{content:attr(data-label)}`."
STUCK_REVEAL_PREFIX = "Invisible content:"
RENDER_COLLAPSE_PREFIX = "Render collapse:"
SPLIT_WORD_PREFIX = "Split word:"
VERTICAL_GAP_PREFIX = "Vertical gap:"
VERTICAL_GAP_MIN_VIEWPORT_RATIO = 0.6
OVERSIZED_HEADER_LOGO_PREFIX = "Oversized header image:"
EDGE_HUGGING_TEXT_PREFIX = "Text at viewport edge:"
HEADER_OVERLAP_PREFIX = "Header overlap:"
OCCLUDED_TEXT_PREFIX = "Occluded text:"
JS_DISABLED_CONTENT_PREFIX = "Hidden without JavaScript:"
MOBILE_MENU_PREFIX = "Mobile menu:"
_NO_TOGGLE_PROBLEM = "the navigation links are hidden at {width}px and the page has no menu button"
_NO_TOGGLE_FIX = "Add a toggle button that shows/hides the nav (keep aria-expanded in sync and make it work with Enter), or keep the links visible on mobile."
_NAV_MISSING_FINDING = "{prefix} the page has {sections} sections but no navigation links or menu button. Add a `<header>` with a `<nav>` that links to the page's main sections by their existing ids, visible on desktop, and on mobile either visible or behind a toggle button that keeps aria-expanded in sync and works with Enter."
_JS_OFF_HIDDEN_MIN_CHARS = 200
_JS_OFF_HIDDEN_MIN_RATIO = 0.4
WIDE_TEXT_WIDTH_PREFIX = "Narrow text column:"
OVERWIDE_CONTENT_PREFIX = "Overwide content column:"
_WIDE_TEXT_VIEWPORT_WIDTH = 1920
_WIDE_TEXT_WIDTH_RATIO = 0.5
_SEVERE_CONTRAST_RATIO = 3.0
_FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")
_ICON_NAME_TOKENS = {"icon", "icons", "ico", "favicon", "sprite", "sprites"}
# Desktop viewports only: a normally laid-out page's first screen uses most
# of the viewport width; a collapsed multi-column layout that pushes
# everything but a narrow sidebar below the fold falls well short of it.
_MIN_DESKTOP_WIDTH = 1200
_FIRST_SCREEN_RIGHT_RATIO_THRESHOLD = 0.55
_EXCLUDED_TEXT_TAGS = {"script", "style", "code", "pre", "textarea", "kbd", "samp", "template", "noscript"}
# A leaked closing/self-closing tag, an attribute assignment leaked as text
# (`class="`), or a CSS declaration followed by a stray closing quote -- all
# shapes an LLM's markup can leak into the text it renders.
_LEAKED_TAG_CLOSE_RE = re.compile(r'"\s*/?>')
_LEAKED_ATTR_ASSIGN_RE = re.compile(r'\b(?:class|style|href|src|alt|id)\s*=\s*"')
_LEAKED_CSS_DECL_RE = re.compile(r'[a-zA-Z-]{2,20}\s*:\s*[#0-9a-zA-Z.%\- ]{1,30}"')


class _StyleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.has_stylesheet_link = False
        self.has_style_content = False
        self.inline_declarations = 0
        self.inline_styled_elements = 0
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        declarations = sum(1 for part in (attr_dict.get("style") or "").split(";") if ":" in part and all(side.strip() for side in part.split(":", 1)))
        self.inline_declarations += declarations
        if declarations:
            self.inline_styled_elements += 1
        if tag == "link":
            rel = (attr_dict.get("rel") or "").lower().split()
            if "stylesheet" in rel and not any(host in (attr_dict.get("href") or "") for host in _FONT_HOSTS):
                self.has_stylesheet_link = True
        elif tag == "style":
            self._in_style = "data-wra-repair" not in attr_dict

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style and re.sub(r"/\*.*?(?:\*/|$)", "", data, flags=re.DOTALL).strip():
            self.has_style_content = True


MIN_INLINE_DECLARATIONS = 3
MIN_INLINE_STYLED_ELEMENTS = 2


def _is_unstyled(html: str, browser_result: BrowserEvaluationResult | None) -> bool:
    parser = _StyleParser()
    parser.feed(html)
    has_inline_styling = parser.inline_declarations >= MIN_INLINE_DECLARATIONS and parser.inline_styled_elements >= MIN_INLINE_STYLED_ELEMENTS
    if browser_result is not None and browser_result.enabled and browser_result.viewports:
        counts = [
            viewport.stylesheet_rule_count
            for viewport in browser_result.viewports
            if viewport.stylesheet_rule_count is not None
        ]
        if counts:
            return all(count == 0 for count in counts) and not has_inline_styling
    return not (parser.has_style_content or parser.has_stylesheet_link or has_inline_styling)


def _source_image_basenames(features: FeatureModel) -> list[str]:
    basenames = []
    for image in features.media.images:
        src = image.src
        if not src or src.startswith("data:"):
            continue
        basenames.append(src.rsplit("/", 1)[-1])
    return basenames


def _references_image(html: str, name: str) -> bool:
    haystacks = {html, unquote(html)}
    for candidate in {name, unquote(name)}:
        pattern = rf"(?<![A-Za-z0-9_.\-]){re.escape(candidate)}(?![A-Za-z0-9_\-]|\.[A-Za-z0-9])"
        if any(re.search(pattern, haystack) for haystack in haystacks):
            return True
    return False


def _is_content_image(src: str) -> bool:
    tokens = set(re.split(r"[^a-z]+", src.rsplit("/", 1)[-1].lower()))
    if "logo" in tokens or tokens & _ICON_NAME_TOKENS:
        return False
    return True


def find_missing_content_images(html: str, features: FeatureModel) -> list[str]:
    """Report provided content images the page does not use.

    The logo and decorative icons (recognised by name, since the image model
    records no size) are excluded. `find_visual_defects` only notices when every
    image is gone, which a single kept logo hides; this counts the content
    images on their own.
    """
    content = list(
        dict.fromkeys(
            image.src.rsplit("/", 1)[-1]
            for image in features.media.images
            if image.src and not image.src.startswith("data:") and _is_content_image(image.src)
        )
    )
    missing = [name for name in content if not _references_image(html, name)]
    if not missing:
        return []
    return [f"{IMAGES_MISSING_PREFIX} {len(missing)} of {len(content)} provided content image(s) are not used in the generated HTML: {', '.join(missing)}"]


def find_contrast_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report rendered text whose measured WCAG contrast makes it hard to read.

    Reported only when at least one distinct text falls below 3.0:1 (hard to
    read at any size); a mild WCAG AA miss above that is noise. The same text
    failing at several viewports counts once.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    failures = {}
    for viewport in browser_result.viewports:
        for failure in viewport.contrast_failures:
            if failure.ratio >= _SEVERE_CONTRAST_RATIO:
                continue
            key = (failure.foreground, failure.background, failure.text)
            if key not in failures or failure.ratio < failures[key].ratio:
                failures[key] = failure
    worst = sorted(failures.values(), key=lambda failure: failure.ratio)
    if not worst:
        return []
    examples = "; ".join(f'"{failure.text}" {failure.ratio:.2f}:1 ({failure.foreground} on {failure.background})' for failure in worst[:3])
    return [f"{LOW_CONTRAST_PREFIX} {len(worst)} rendered text element(s) fall below the WCAG contrast minimum, e.g. {examples}"]


def find_hover_contrast_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report link and button text below the WCAG AA minimum while hovered (refiner only, never scored)."""
    if browser_result is None or not browser_result.enabled:
        return []
    worst = sorted(((viewport, failure) for viewport in browser_result.viewports for failure in viewport.hover_contrast_failures), key=lambda pair: pair[1].ratio)
    if not worst:
        return []
    examples = "; ".join(f'"{failure.text}" {failure.ratio:.2f}:1 ({failure.foreground} on {failure.background}, {viewport.name} {viewport.width}px)' for viewport, failure in worst[:3])
    return [f"{HOVER_CONTRAST_PREFIX} {len(worst)} link/button text element(s) fall below the WCAG AA minimum (4.5:1, large text 3:1) while hovered, e.g. {examples}; set the `:hover` text and background colours together so they stay readable"]


class _BrokenImgParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.broken: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img":
            return
        malformed_name = any('"' in name or "'" in name for name, _ in attrs)
        attr_dict = dict(attrs)
        src = attr_dict.get("src")
        missing_src = src is None or not src.strip()
        has_fallback = bool((attr_dict.get("srcset") or "").strip() or (attr_dict.get("data-src") or "").strip())
        if malformed_name or (missing_src and not has_fallback):
            raw = (self.get_starttag_text() or "<img>").strip()
            self.broken.append(raw)


def find_broken_image_markup(html: str) -> list[str]:
    """Report `<img>` tags with no usable source: a missing `src`, or a malformed attribute name.

    An unterminated `src` value (`src/assets/x.png" alt="...`) makes the HTML
    parser split the rest of the tag into bogus attributes -- markup a plain
    read misses but the browser renders as a broken image.
    """
    parser = _BrokenImgParser()
    parser.feed(html)
    return parser.broken


def find_broken_images(html: str, browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Combine statically malformed `<img>` markup with images that failed to load in the browser."""
    broken: dict[str, None] = dict.fromkeys(find_broken_image_markup(html))
    if browser_result is not None and browser_result.enabled:
        for viewport in browser_result.viewports:
            for src in viewport.broken_images:
                broken.setdefault(src, None)

    broken_list = list(broken)
    if not broken_list:
        return []
    examples = ", ".join(f'"{item}"' for item in broken_list[:3])
    return [f"{BROKEN_IMAGE_PREFIX} {len(broken_list)} broken image(s) detected, e.g. {examples}"]


def find_overflow_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report viewports whose page is wider than the viewport itself.

    Reported per viewport once the page is more than 1px wider than the
    viewport (sub-pixel rounding is noise). Names up to 3 offending elements
    per viewport so the regenerating model knows what to fix, not just that
    something overflows.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    lines = []
    for viewport in browser_result.viewports:
        overflow_px = viewport.scroll_width - viewport.viewport_width
        if overflow_px <= 1:
            continue
        line = f"{viewport.name} {viewport.width}px: page is {viewport.scroll_width}px wide (+{overflow_px}px)"
        offenders = ", ".join(element.selector for element in viewport.overflow_elements[:3])
        if offenders:
            line += f", caused by {offenders}"
        lines.append(line)
    narrow = browser_result.narrow_scroll_width
    if narrow is not None and narrow - 320 > 1:
        line = f"narrow phone 320px: page is {narrow}px wide (+{narrow - 320}px)"
        offenders = ", ".join(element.selector for element in browser_result.narrow_overflow_elements[:3])
        if offenders:
            line += f", caused by {offenders}"
        lines.append(line)
    if not lines:
        return []
    return [f"{OVERFLOW_PREFIX} " + "; ".join(lines)]


def find_narrow_overflow_floor_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """The 320px page is wider than the viewport by more than 8px."""
    if browser_result is None or not browser_result.enabled:
        return []
    narrow = browser_result.narrow_scroll_width
    if narrow is None or narrow - 320 <= 8:
        return []
    line = f"{OVERFLOW_PREFIX} narrow phone 320px: page is {narrow}px wide (+{narrow - 320}px)"
    offenders = ", ".join(element.selector for element in browser_result.narrow_overflow_elements[:3])
    return [f"{line}, caused by {offenders}" if offenders else line]


def find_clipped_table_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    lines = []
    for viewport in browser_result.viewports:
        for table in [entry for entry in viewport.clipped_tables if entry.overflow_x in ("hidden", "clip")][:3]:
            lines.append(f"{viewport.name} {viewport.width}px: {table.selector} is {table.table_width}px wide but {table.container} (overflow-x: {table.overflow_x}) shows {table.container_width}px, so columns past the edge are unreachable")
    if not lines:
        return []
    return [f"{CLIPPED_TABLE_PREFIX} " + "; ".join(lines) + "; let long unbreakable tokens (emails/URLs) in table cells break with `overflow-wrap:anywhere` (and `min-width:0`), or, only for a table of five or more columns, make the wrapper `overflow-x:auto`"]


def _has_hidden_small_table_column(table: ClippedTable) -> bool:
    return bool(table.hidden_columns) and 0 < table.columns <= _SMALL_TABLE_MAX_COLUMNS


def find_hidden_column_floor_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    lines = []
    for viewport in browser_result.viewports:
        for table in [entry for entry in viewport.clipped_tables if _has_hidden_small_table_column(entry)][:3]:
            names = ", ".join(f"'{name}'" for name in table.hidden_columns)
            lines.append(f"{viewport.name} {viewport.width}px: {table.selector} ({table.columns} columns, {table.table_width}px wide) shows only {table.container_width}px inside {table.container}, so {names} are cut off")
    if not lines:
        return []
    return [f"{HIDDEN_COLUMN_PREFIX} " + "; ".join(lines) + f". {_HIDDEN_COLUMN_FIX}"]


def find_clipped_text_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    lines = []
    for viewport in browser_result.viewports:
        for element in viewport.clipped_text_elements[:3]:
            lines.append(f"{viewport.name} {viewport.width}px: {element.container} ({element.container_width}px wide, overflow hidden) cuts off {element.clipped_px}px of text '{element.text}'")
    if not lines:
        return []
    return [f"{CLIPPED_TEXT_PREFIX} " + "; ".join(lines) + "; let long URLs and words wrap with `overflow-wrap:anywhere`, give grid/flex children `min-width:0`, do not nest the card grid inside itself, and drop `overflow:hidden` from the card unless it only rounds an image"]


def find_stuck_reveal_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    stuck = [viewport for viewport in browser_result.viewports if viewport.forced_visible > 0]
    if not stuck:
        return []
    worst = max(viewport.forced_visible for viewport in stuck)
    per_viewport = "; ".join(f"{viewport.name} {viewport.width}px: {viewport.forced_visible}" for viewport in stuck)
    return [f"{STUCK_REVEAL_PREFIX} {worst} element(s) stay at opacity 0 in a normal browser after scrolling ({per_viewport}); the screenshot only shows them because the evaluator forced them visible. Make the scroll-reveal script add or remove the class the CSS actually keys on, or make the content visible by default"]


class _ExposedMarkupParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hits: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _EXCLUDED_TEXT_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _EXCLUDED_TEXT_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        text = data.strip()
        if not text:
            return
        if _LEAKED_TAG_CLOSE_RE.search(text) or _LEAKED_ATTR_ASSIGN_RE.search(text) or _LEAKED_CSS_DECL_RE.search(text):
            self.hits.append(text)


def find_exposed_markup(html: str) -> list[str]:
    """Report visible text that leaked a markup or CSS fragment instead of rendering as a tag/style.

    A generation glitch that drops a `<` or misplaces a quote turns markup
    into plain text the browser renders verbatim -- invisible to a
    page-structure read since the tag it should have been never appears.
    """
    parser = _ExposedMarkupParser()
    parser.feed(html)
    if not parser.hits:
        return []
    seen: list[str] = []
    for hit in parser.hits:
        if hit not in seen:
            seen.append(hit)
    examples = "; ".join(f'"{hit[:60]}"' for hit in seen[:3])
    return [f"{EXPOSED_MARKUP_PREFIX} {len(seen)} text node(s) show a raw HTML fragment as visible text (a localized leak, not a styling failure), e.g. {examples}"]


def find_render_collapse_defects(html: str, browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report a rendered page whose layout visibly collapsed: truncated CSS, a pushed-below-the-fold column, or squeezed text.

    Deterministic because the LLM evaluator judges the code it reads, not the
    screen it is shown, and a rotation whose rendering collapsed can still
    score well on markup and CSS alone.
    """
    findings = [f"{RENDER_COLLAPSE_PREFIX} {message}" for message in find_css_truncation(html)]
    if browser_result is None or not browser_result.enabled:
        return findings
    for viewport in browser_result.viewports:
        if viewport.width >= _MIN_DESKTOP_WIDTH and viewport.first_screen_max_right is not None and viewport.viewport_width:
            ratio = viewport.first_screen_max_right / viewport.viewport_width
            if ratio < _FIRST_SCREEN_RIGHT_RATIO_THRESHOLD:
                findings.append(
                    f"{RENDER_COLLAPSE_PREFIX} {viewport.name} {viewport.width}px: first-screen content reaches only "
                    f"{ratio:.0%} of the viewport width, the rest of the first screen appears empty"
                )
        wrapped = viewport.wrapped_text_elements
        stacked = [element for element in wrapped if element.line_count >= 3 and element.char_count / element.line_count <= 1.5]
        if stacked or len(wrapped) >= 2:
            examples = "; ".join(
                f'"{element.text}" ({element.line_count} lines for {element.char_count} chars)'
                for element in (stacked + [element for element in wrapped if element not in stacked])[:3]
            )
            findings.append(
                f"{RENDER_COLLAPSE_PREFIX} {viewport.name} {viewport.width}px: {len(wrapped)} "
                f"text element(s) wrap one or a few characters per line, e.g. {examples}"
            )
    if findings:
        logger.warning("Render collapse detected: %s", findings)
    return findings


def find_split_word_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report short labels (links, buttons, headings, nav items) whose single word breaks across lines.

    Evidence only, not folded into any cap: the label is still readable, but a
    word cut mid-way ("소/개") signals a container too narrow for its label.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    findings = []
    for viewport in browser_result.viewports:
        elements = viewport.split_word_elements
        if not elements:
            continue
        examples = "; ".join(f'{element.selector} "{element.text}" breaks as "{element.split}"' for element in elements[:4])
        findings.append(
            f"{SPLIT_WORD_PREFIX} {viewport.name} {viewport.width}px: {len(elements)} short label(s) break a single word across lines, e.g. {examples}. "
            "Give the label room (white-space: nowrap, word-break: keep-all, smaller gap/padding/font-size, or fewer items per row)"
        )
    return findings


def find_vertical_gap_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report a viewport with a blank vertical band at least 60% as tall as the viewport.

    Evidence only: a section or hero whose content failed to render still
    leaves the surrounding layout intact, so this is not folded into the
    render-collapse cap -- the LLM evaluator weighs it alongside what it sees.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    findings = []
    for viewport in browser_result.viewports:
        if not viewport.height:
            continue
        bands = sorted(
            (band for band in viewport.vertical_gap_bands if band.height >= viewport.height * VERTICAL_GAP_MIN_VIEWPORT_RATIO),
            key=lambda band: band.height,
            reverse=True,
        )[:3]
        if not bands:
            continue
        examples = "; ".join(f"{band.height}px starting at {band.top}px" for band in bands)
        findings.append(f"{VERTICAL_GAP_PREFIX} {viewport.name} {viewport.width}px: empty vertical band(s) at least 60% of the {viewport.height}px viewport height, e.g. {examples}")
    return findings


def find_oversized_header_logo_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report a header/nav logo image rendered far larger than a logo, e.g. covering the hero.

    Evidence only, not folded into any cap: a mis-sized logo is a concrete,
    fixable layout mistake distinct from the broader render-collapse signals.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    findings = []
    for viewport in browser_result.viewports:
        elements = viewport.header_logo_elements
        if not elements:
            continue
        examples = "; ".join(f"{element.selector} {element.width}x{element.height}px" for element in elements[:3])
        findings.append(f"{OVERSIZED_HEADER_LOGO_PREFIX} {viewport.name} {viewport.width}px: header/nav image(s) exceed a bounded logo size, e.g. {examples}")
    return findings


def find_edge_hugging_text_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report text runs whose rendered line box touches the viewport edge with no side padding.

    Evidence only, not folded into any cap: measured from actual glyph line boxes rather
    than element bounds, so a full-width block with centered text does not false-positive.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    findings = []
    for viewport in browser_result.viewports:
        elements = viewport.edge_hugging_text_elements
        if not elements:
            continue
        examples = "; ".join(f"{element.selector} in {element.section} @{element.left}-{element.right} '{element.text}'" for element in elements[:3])
        findings.append(f"{EDGE_HUGGING_TEXT_PREFIX} {viewport.name} {viewport.width}px: {len(elements)} text run(s) touch the viewport edge with no side padding, e.g. {examples}")
    return findings


def find_header_overlap_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report header/nav elements whose rendered boxes overlap each other.

    Evidence only, not folded into any cap: a logo or nav item rendered over another
    header element usually signals a positioning mistake rather than an intentional design.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    findings = []
    for viewport in browser_result.viewports:
        pairs = viewport.header_overlap_pairs
        if not pairs:
            continue
        examples = "; ".join(f"{pair.a} over {pair.b} ({pair.ratio:.0%})" for pair in pairs[:3])
        findings.append(f"{HEADER_OVERLAP_PREFIX} {viewport.name} {viewport.width}px: header items overlap each other, e.g. {examples}")
    return findings


def find_occluded_text_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report text elements whose rendered glyphs are covered by another element.

    Evidence only, not folded into any cap: fixed/sticky occluders count only at scroll 0,
    other occluders at any scroll position; either usually signals a positioning mistake.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    findings = []
    for viewport in browser_result.viewports:
        elements = viewport.occluded_text_elements
        if not elements:
            continue
        examples = "; ".join(f"{element.selector} under {element.occluder} '{element.text}'" for element in elements[:3])
        findings.append(f"{OCCLUDED_TEXT_PREFIX} {viewport.name} {viewport.width}px: text is covered by another element (a fixed/sticky occluder only at scroll 0), e.g. {examples}")
    return findings


def find_wide_text_width_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    """Report a narrow layout column at a 1920px-wide viewport.

    The measured value is the median width of the tall sections' layout columns (the boxes
    around their text and media), or the widest one when there are fewer than 3 sections.
    Only responsive_design is capped on it, in the evaluator.
    """
    if browser_result is None or not browser_result.enabled:
        return []
    median = browser_result.wide_text_width_median
    if median is None or median >= _WIDE_TEXT_WIDTH_RATIO * _WIDE_TEXT_VIEWPORT_WIDTH:
        return []
    limiters = browser_result.wide_text_width_limiters
    limited_by = f" The binding rule(s): {'; '.join(limiters)}. Change those exact selectors (remove the ch/rem max-width or widen the track/container), not only the outer container." if limiters else ""
    return [f"{WIDE_TEXT_WIDTH_PREFIX} at a {_WIDE_TEXT_VIEWPORT_WIDTH}px-wide viewport the section content column is {median}px ({median / _WIDE_TEXT_VIEWPORT_WIDTH:.0%} of the viewport, below {_WIDE_TEXT_WIDTH_RATIO:.0%}), so on wide screens the page sits in a narrow column.{limited_by} Widen section containers to ~min(1280-1440px, 100% - 2*gutter); keep a ch measure only on long running-prose paragraphs, never on containers, grids, card rows or heroes."]


def find_overwide_content_defects(browser_result: BrowserEvaluationResult | None) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    count = browser_result.wide_text_width_overwide
    if not count:
        return []
    limiters = browser_result.wide_text_width_overwide_limiters
    limited_by = f" The binding rule(s): {'; '.join(limiters)}." if limiters else ""
    return [f"{OVERWIDE_CONTENT_PREFIX} at a {_WIDE_TEXT_VIEWPORT_WIDTH}px-wide viewport {count} section content column(s) exceed the 1760px container cap.{limited_by} Remove that override so the shared container (at most 1440px, or 1760px for a wide information-dense container) sizes the element; keep full-bleed only for backgrounds."]


def find_refinable_browser_defects(browser_result: BrowserEvaluationResult | None, *, report_missing_nav: bool = True) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    findings: list[str] = []
    menu = browser_result.mobile_menu
    if menu is not None:
        if menu.nav_missing:
            if report_missing_nav:
                findings.append(_NAV_MISSING_FINDING.format(prefix=MOBILE_MENU_PREFIX, sections=menu.sections))
            problem = None
        elif menu.toggle is None:
            findings.append(f"{MOBILE_MENU_PREFIX} {_NO_TOGGLE_PROBLEM.format(width=menu.width)}. {_NO_TOGGLE_FIX}")
            problem = None
        elif not menu.opened:
            problem = f"tapping `{menu.toggle}` does not show the navigation links at {menu.width}px ({menu.reason})"
        elif menu.closed is False:
            findings.append(_stuck_menu_finding(menu))
            problem = None
        elif menu.keyboard_opened is False:
            problem = f"`{menu.toggle}` does not open the navigation with the Enter key ({menu.reason})"
        else:
            problem = None
        if problem is not None:
            findings.append(_toggle_finding(problem))
        findings.extend(_menu_use_defects(menu))
        if menu.aria_mismatch is True:
            findings.append(f"{MOBILE_MENU_PREFIX} aria-expanded of `{menu.toggle}` does not match whether the navigation links are shown at {menu.width}px. Set aria-expanded to \"true\" exactly while the links are visible and \"false\" while they are hidden, on load and after every tap.")
    craft = browser_result.craft
    if craft is not None:
        hidden, total = craft.js_off_hidden_chars, craft.js_off_text_chars
        if hidden >= _JS_OFF_HIDDEN_MIN_CHARS and hidden / max(total, 1) >= _JS_OFF_HIDDEN_MIN_RATIO:
            examples = ", ".join(craft.js_off_hidden_selectors)
            findings.append(f"{JS_DISABLED_CONTENT_PREFIX} with JavaScript disabled {hidden} of {total} visible-text characters stay at opacity 0/hidden (e.g. {examples}); make content visible by default, reveal with a `.js` class or `@media (scripting:enabled)`/`<noscript>` fallback")
        if craft.focus_invisible_selectors:
            findings.append(f"keyboard focus is invisible on {', '.join(craft.focus_invisible_selectors)}; add a `:focus-visible` outline (e.g. `outline: 2px solid` in the accent color, `outline-offset: 2px`)")
    findings.extend(find_hidden_column_floor_defects(browser_result))
    findings.extend(find_hover_contrast_defects(browser_result))
    lines = []
    for viewport in browser_result.viewports:
        for table in [entry for entry in viewport.clipped_tables if entry.overflow_x in ("auto", "scroll") and not _has_hidden_small_table_column(entry)][:3]:
            lines.append(f"{viewport.name} {viewport.width}px: {table.selector} ({table.table_width}px) scrolls sideways inside {table.container} ({table.container_width}px)")
    if lines:
        findings.append(f"{SCROLLABLE_TABLE_PREFIX} " + "; ".join(lines) + "; if the cells hold long emails/URLs add `overflow-wrap:anywhere` so the table fits without scrolling")
    return findings


def _toggle_finding(problem: str) -> str:
    return f"{MOBILE_MENU_PREFIX} {problem}. Make the toggle show/hide the nav (position the menu relative to the header, toggle display/visibility, keep aria-expanded in sync), and make it work with Enter."


def _stuck_menu_finding(menu: MobileMenuProbe) -> str:
    return _toggle_finding(f"tapping `{menu.toggle}` again does not hide the navigation links at {menu.width}px ({menu.reason})")


def _menu_use_defects(menu: MobileMenuProbe) -> list[str]:
    findings = []
    if menu.open_on_load:
        findings.append(f"{MOBILE_MENU_PREFIX} the menu is already open when the page loads at {menu.width}px. Start it closed (hidden class/display:none below the breakpoint of `{menu.toggle}`) with aria-expanded=\"false\", and let the first tap open it.")
    if menu.toggle_invisible:
        findings.append(f"{MOBILE_MENU_PREFIX} the menu button `{menu.toggle}` cannot be seen at {menu.width}px, its icon has the same colour as its background. Give the icon a colour that contrasts with the header.")
    if menu.closed_focus_links:
        findings.append(f"{MOBILE_MENU_PREFIX} with the menu closed at {menu.width}px, {menu.closed_focus_links} of its links still take keyboard (Tab) focus while off-screen or invisible. Hide the closed menu with `visibility:hidden`, `display:none` or `inert`, not only with an offset, transform or opacity, and undo that when it opens.")
    if menu.covered_links:
        findings.append(f"{MOBILE_MENU_PREFIX} the menu that `{menu.toggle}` opens is drawn under the page content at {menu.width}px: {menu.covered_links} of its links, e.g. '{menu.covered_link_text}', are covered and cannot be tapped. Raise the menu's stacking context above the hero: give the menu or its header `position:relative` and a higher `z-index` than the hero's.")
    if menu.tab_skips_menu:
        findings.append(f"{MOBILE_MENU_PREFIX} at {menu.width}px, after opening with Enter, Tab skips the menu links and moves on to the page because they come before `{menu.toggle}` in the HTML. Put the button before the menu in the markup (keep the look with flex `order`) or move focus to the first link on open.")
    if menu.covered_heading is not None:
        findings.append(f"{MOBILE_MENU_PREFIX} after tapping a menu link at {menu.width}px the menu stays open and covers the target heading '{menu.covered_heading}'. Close the menu (and set aria-expanded to false) when one of its in-page links is clicked.")
    if menu.toggle_unnamed:
        findings.append(f"{MOBILE_MENU_PREFIX} the menu button `{menu.toggle}` has no accessible name at {menu.width}px. Add an `aria-label` (e.g. \"메뉴\" or \"Menu\") to the button, or visually hidden text inside it.")
    if menu.duplicate_links:
        findings.append(f"{MOBILE_MENU_PREFIX} at {menu.width}px the menu button `{menu.toggle}` reveals {menu.duplicate_links} links that are already on screen in the header/nav while the menu is closed. Hide the always-visible copy below the breakpoint where the button appears, so each link shows only once.")
    if menu.header_covered_heading is not None:
        findings.append(f"{MOBILE_MENU_PREFIX} after tapping a menu link at {menu.width}px the pinned header covers the target heading '{menu.header_covered_heading}'. Add `scroll-padding-top` on `html` (or `scroll-margin-top` on the targets) at least as tall as the header.")
    return findings


def find_menu_floor_defects(browser_result: BrowserEvaluationResult | None, *, report_missing_nav: bool = True) -> list[str]:
    if browser_result is None or not browser_result.enabled or browser_result.mobile_menu is None:
        return []
    if browser_result.mobile_menu.nav_missing and not report_missing_nav:
        return []
    menu = browser_result.mobile_menu
    stuck = [_stuck_menu_finding(menu)] if menu.opened and menu.closed is False else []
    return find_unopenable_menu(browser_result) + stuck + _menu_use_defects(menu)


def find_unopenable_menu(browser_result: BrowserEvaluationResult | None) -> list[str]:
    if browser_result is None or not browser_result.enabled:
        return []
    menu = browser_result.mobile_menu
    if menu is None or menu.opened or menu.keyboard_opened is not False:
        return []
    if menu.nav_missing:
        return [_NAV_MISSING_FINDING.format(prefix=MOBILE_MENU_PREFIX, sections=menu.sections)]
    if menu.toggle is None:
        return [f"{MOBILE_MENU_PREFIX} {_NO_TOGGLE_PROBLEM.format(width=menu.width)}. {_NO_TOGGLE_FIX}"]
    return [f"{MOBILE_MENU_PREFIX} tapping `{menu.toggle}` does not show the navigation links at {menu.width}px ({menu.reason})"]


def browser_craft_metrics(browser_result: BrowserEvaluationResult | None) -> dict:
    if browser_result is None or not browser_result.enabled or browser_result.craft is None:
        return {}
    craft = browser_result.craft
    return {
        "first_screen_h1": craft.first_screen_h1,
        "first_screen_cta": craft.first_screen_cta,
        "js_off_text_chars": craft.js_off_text_chars,
        "js_off_hidden_ratio": round(craft.js_off_hidden_chars / craft.js_off_text_chars, 3) if craft.js_off_text_chars else 0.0,
        "wrapped_button_labels": [label.text for label in craft.wrapped_button_labels],
    }


def find_visual_defects(
    html: str,
    features: FeatureModel,
    browser_result: BrowserEvaluationResult | None = None,
) -> list[str]:
    """Report visual defects an evaluator LLM tends to miss: no CSS, no source images, low contrast.

    A CSS-less page or a page whose source images were all dropped is a defect
    that plain page-structure reasoning can miss but a deterministic check cannot.
    """
    findings: list[str] = []
    unstyled = _is_unstyled(html, browser_result)
    if unstyled:
        findings.append(f"{UNSTYLED_PREFIX} the page has no applied CSS (no styled <style> content, no working stylesheet link)")

    basenames = _source_image_basenames(features)
    if basenames and not any(_references_image(html, name) for name in basenames):
        findings.append(f"{IMAGES_DROPPED_PREFIX} none of the {len(basenames)} source image(s) are referenced in the generated HTML")
    elif basenames:
        findings.extend(find_missing_content_images(html, features))

    findings.extend(find_contrast_defects(browser_result))
    findings.extend(find_broken_images(html, browser_result))
    findings.extend(find_exposed_markup(html))
    findings.extend(find_overflow_defects(browser_result))
    findings.extend(find_clipped_table_defects(browser_result))
    findings.extend(find_clipped_text_defects(browser_result))
    findings.extend(find_stuck_reveal_defects(browser_result))
    findings.extend(find_render_collapse_defects(html, browser_result))
    findings.extend(find_split_word_defects(browser_result))
    findings.extend(find_vertical_gap_defects(browser_result))
    findings.extend(find_oversized_header_logo_defects(browser_result))
    findings.extend(find_edge_hugging_text_defects(browser_result))
    findings.extend(find_header_overlap_defects(browser_result))
    findings.extend(find_occluded_text_defects(browser_result))
    findings.extend(find_wide_text_width_defects(browser_result))
    if not unstyled:
        findings.extend(find_overwide_content_defects(browser_result))

    if findings:
        logger.warning("Visual defects detected: %s", findings)
    return findings
