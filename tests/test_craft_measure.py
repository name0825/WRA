from pathlib import Path

import pytest

from wra.browser.craft_audit import audit_issues, measure_craft_audit
from wra.browser.craft_measure import measure_craft
from wra.browser.evaluator import CLIPPED_TEXT_SCRIPT, TEXT_OCCLUSION_SCRIPT
from wra.browser.guard import launch_guarded
from wra.browser.models import BrowserCraftAudit, BrowserCraftMeasurements, BrowserEvaluationResult
from wra.core.models import FeatureModel
from wra.validator.visual import browser_craft_metrics, find_refinable_browser_defects, find_visual_defects

pytest.importorskip("playwright.sync_api")
import playwright.sync_api as pw

PARAGRAPH = "This paragraph carries enough visible words to count as real page content for the measurement. "
REVEAL_BLOCKS = "".join(f'<section class="reveal"><p>{PARAGRAPH * 2}</p></section>' for _ in range(4))

JS_REVEAL_PAGE = f"""<!DOCTYPE html><html><head><style>
body{{margin:0}}section{{padding:2rem}}.reveal{{opacity:0;transform:translateY(30px);transition:opacity .6s,transform .6s}}.reveal.on{{opacity:1;transform:none}}
</style></head><body>{REVEAL_BLOCKS}
<script>const io=new IntersectionObserver(es=>es.forEach(e=>{{if(e.isIntersecting)e.target.classList.add('on')}}));document.querySelectorAll('.reveal').forEach(el=>io.observe(el));</script>
</body></html>"""
VISIBLE_BY_DEFAULT_PAGE = f"""<!DOCTYPE html><html><head><style>
body{{margin:0}}section{{padding:2rem}}.js .reveal{{opacity:0;transition:opacity .6s}}.js .reveal.on{{opacity:1}}
</style></head><body>{REVEAL_BLOCKS}
<script>document.documentElement.classList.add('js');</script>
</body></html>"""
NOSCRIPT_RESCUED_PAGE = f"""<!DOCTYPE html><html><head><style>
body{{margin:0}}section{{padding:2rem}}.reveal{{opacity:0}}
</style><noscript><style>.reveal{{opacity:1!important}}</style></noscript></head><body>{REVEAL_BLOCKS}</body></html>"""
DISPLAY_NONE_PAGE = f"""<!DOCTYPE html><html><head><style>
body{{margin:0}}.panel{{display:none}}.menu{{opacity:0;visibility:hidden;position:fixed;top:0;left:0}}
</style></head><body><p>{PARAGRAPH}</p><div class="panel"><p>{PARAGRAPH * 6}</p></div><div class="menu"><p>{PARAGRAPH * 6}</p></div></body></html>"""
KEYFRAME_REVEAL_PAGE = f"""<!DOCTYPE html><html><head><style>
body{{margin:0}}section{{padding:2rem;opacity:0;animation:fadeUp .3s ease-out forwards}}@keyframes fadeUp{{from{{opacity:0}}to{{opacity:1}}}}
</style></head><body>{REVEAL_BLOCKS.replace(' class="reveal"', '')}</body></html>"""

HERO_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<nav><a href="#a" class="btn">Menu button</a></nav>
<h1>Welcome to the studio</h1><a href="#start" class="btn" style="display:inline-block;padding:12px 24px">Get started</a>
</body></html>"""
LOW_HERO_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div style="height:1200px"></div><h1>Welcome to the studio</h1><a href="#start" class="btn">Get started</a>
</body></html>"""
NAV_ONLY_CTA_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<nav><a href="#start" class="btn">Get started</a></nav><h1>Welcome to the studio</h1><p>Plain paragraph and a <a href="#x">plain link</a>.</p>
</body></html>"""
HERO_IN_HEADER_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<header style="padding-top:150px"><h1>Welcome to the studio</h1><a href="#start" class="btn">Get started</a></header>
</body></html>"""
LOGO_HEADER_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<header><h1 class="logo">Brand</h1><a href="#about">About us</a><a href="#start" class="btn">Contact us</a></header>
</body></html>"""
INLINE_LINK_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<section style="padding-top:150px"><h1>Today at the cafe</h1><p>Read the <a href="#story">full story</a> of the place.</p></section>
</body></html>"""
HEADER_WITHOUT_HEADING_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<header><a href="#start" class="btn">Get started</a></header><div><h1>Welcome to the studio</h1></div>
</body></html>"""
GRADIENT_BUTTON_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div><h1>Welcome to the studio</h1></div>
<a href="#order" style="display:inline-block;padding:10px 20px;background-image:linear-gradient(#f00,#00f)">Order now</a>
</body></html>"""
TEXT_LINK_CTA_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<nav><a href="#a">Home</a></nav>
<section style="padding-top:150px"><h1>Today at the cafe</h1><a href="#menu" class="nav-link">See today's menu</a></section>
</body></html>"""
TEXT_LINK_OTHER_SECTION_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<section><h1>Today at the cafe</h1></section><section><a href="#menu" class="nav-link">See today's menu</a></section>
</body></html>"""
ICON_TOGGLE_PAGE = """<!DOCTYPE html><html><body style="margin:0">
<div><h1>Welcome to the studio</h1><button type="button">&#9776;</button></div>
</body></html>"""
NARROW_BUTTON_PAGE ="""<!DOCTYPE html><html><body style="margin:0">
<button style="width:60px;font-size:16px">Get started now</button><button>Go</button>
</body></html>"""


def _measure(html: str, tmp_path: Path) -> BrowserCraftMeasurements | None:
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            return measure_craft(browser, (tmp_path / "index.html").resolve().as_uri(), tmp_path.resolve(), 10000)
        finally:
            browser.close()


def test_scroll_reveal_text_that_needs_javascript_is_counted_as_hidden(tmp_path: Path) -> None:
    craft = _measure(JS_REVEAL_PAGE, tmp_path)

    assert craft is not None
    assert craft.js_off_hidden_chars >= 0.9 * craft.js_off_text_chars
    assert craft.js_off_hidden_chars > 500
    assert "section.reveal" in craft.js_off_hidden_selectors


@pytest.mark.parametrize("page", [VISIBLE_BY_DEFAULT_PAGE, NOSCRIPT_RESCUED_PAGE, DISPLAY_NONE_PAGE])
def test_content_that_is_visible_without_javascript_is_not_counted_as_hidden(tmp_path: Path, page: str) -> None:
    craft = _measure(page, tmp_path)

    assert craft is not None
    assert craft.js_off_text_chars > 0
    assert craft.js_off_hidden_chars == 0


def test_a_css_keyframe_reveal_is_not_counted_as_hidden(tmp_path: Path) -> None:
    craft = _measure(KEYFRAME_REVEAL_PAGE, tmp_path)

    assert craft is not None
    assert craft.js_off_hidden_chars == 0


def test_a_first_screen_heading_and_button_are_detected(tmp_path: Path) -> None:
    craft = _measure(HERO_PAGE, tmp_path)

    assert craft is not None
    assert craft.first_screen_h1 is True
    assert craft.first_screen_cta is True


def test_a_heading_below_the_first_screen_is_not_detected(tmp_path: Path) -> None:
    craft = _measure(LOW_HERO_PAGE, tmp_path)

    assert craft is not None
    assert craft.first_screen_h1 is False
    assert craft.first_screen_cta is False


def test_a_button_only_in_the_nav_is_not_a_first_screen_cta(tmp_path: Path) -> None:
    craft = _measure(NAV_ONLY_CTA_PAGE, tmp_path)

    assert craft is not None
    assert craft.first_screen_h1 is True
    assert craft.first_screen_cta is False


@pytest.mark.parametrize("page", [HERO_IN_HEADER_PAGE, GRADIENT_BUTTON_PAGE, TEXT_LINK_CTA_PAGE])
def test_a_first_screen_cta_is_found_in_a_hero_header_a_gradient_button_or_a_text_link(tmp_path: Path, page: str) -> None:
    craft = _measure(page, tmp_path)

    assert craft is not None
    assert craft.first_screen_cta is True


@pytest.mark.parametrize("page", [HEADER_WITHOUT_HEADING_PAGE, TEXT_LINK_OTHER_SECTION_PAGE, ICON_TOGGLE_PAGE, LOGO_HEADER_PAGE, INLINE_LINK_PAGE])
def test_a_header_button_a_far_text_link_and_an_icon_toggle_are_not_first_screen_ctas(tmp_path: Path, page: str) -> None:
    craft = _measure(page, tmp_path)

    assert craft is not None
    assert craft.first_screen_cta is False


def test_a_button_label_wrapped_onto_two_lines_is_reported(tmp_path: Path) -> None:
    craft = _measure(NARROW_BUTTON_PAGE, tmp_path)

    assert craft is not None
    assert [label.text for label in craft.wrapped_button_labels] == ["Get started now"]
    assert craft.wrapped_button_labels[0].line_count >= 2


def _result(hidden: int, total: int, enabled: bool = True, craft: bool = True) -> BrowserEvaluationResult:
    measurements = BrowserCraftMeasurements(js_off_text_chars=total, js_off_hidden_chars=hidden, js_off_hidden_selectors=["div.reveal"]) if craft else None
    return BrowserEvaluationResult(enabled=enabled, craft=measurements)


def test_refinable_browser_defects_are_empty_without_a_usable_measurement() -> None:
    assert find_refinable_browser_defects(None) == []
    assert find_refinable_browser_defects(_result(900, 1000, enabled=False)) == []
    assert find_refinable_browser_defects(_result(900, 1000, craft=False)) == []


def test_refinable_browser_defects_ignore_small_or_minor_hidden_content() -> None:
    assert find_refinable_browser_defects(_result(150, 160)) == []
    assert find_refinable_browser_defects(_result(300, 1000)) == []


def test_refinable_browser_defects_report_mostly_hidden_content() -> None:
    findings = find_refinable_browser_defects(_result(600, 1000))

    assert len(findings) == 1
    assert "600 of 1000" in findings[0]
    assert "div.reveal" in findings[0]


def test_browser_craft_metrics_is_empty_without_a_measurement() -> None:
    assert browser_craft_metrics(_result(0, 0, craft=False)) == {}
    assert browser_craft_metrics(_result(600, 1000))["js_off_hidden_ratio"] == 0.6


def test_the_craft_measurement_does_not_reach_the_evaluator_visual_findings() -> None:
    html = "<html><head><style>body{color:#111}</style></head><body><p>text</p></body></html>"

    assert find_visual_defects(html, FeatureModel(), _result(900, 1000)) == find_visual_defects(html, FeatureModel(), _result(0, 0, craft=False))


def test_the_real_framework_catalog_localizes_a_bootstrap_page(tmp_path: Path) -> None:
    from wra.browser.evaluator import _localize_framework_cdns
    from wra.browser.framework_cache import DEFAULT_CACHE_DIR
    from wra.core.config import load_config

    frameworks = load_config().frameworks
    css_url = frameworks.css[0].cdn
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body></body></html>'
    try:
        localized = _localize_framework_cdns(html, frameworks, DEFAULT_CACHE_DIR, tmp_path)
    except Exception as exc:
        pytest.skip(f"framework cache unavailable offline: {exc}")

    assert css_url not in localized
    assert "cdn.jsdelivr" not in localized


def test_the_computed_role_styles_are_collected(tmp_path: Path) -> None:
    measured = _measure('<body style="background:#102030;color:#eeeeee"><h1 style="font-family:Lobster">t</h1><p><a href="#x" style="color:#ff0000">l</a></p></body>', tmp_path)

    assert measured is not None
    assert measured.token_roles["bodyBackground"] == "rgb(16, 32, 48)"
    assert measured.token_roles["linkColors"] == ["rgb(255, 0, 0)"]
    assert measured.token_roles["headingFonts"] == ["Lobster"]


def test_opaque_colours_with_no_blue_are_not_transparent(tmp_path: Path) -> None:
    measured = _measure('<body style="background:#000000;color:#eeeeee"><div style="background:#000000"><a href="#x" style="color:#ffffff">in black</a></div>'
                        '<p><a href="#y" style="color:#ff0000">on page</a></p><a class="primary" href="#z" style="background:#ffcc00">go</a></body>', tmp_path)

    assert measured is not None
    assert measured.token_roles["bodyBackground"] == "rgb(0, 0, 0)"
    assert measured.token_roles["linkColors"] == ["rgb(255, 0, 0)"]
    assert measured.token_roles["buttonColors"] == ["rgb(255, 204, 0)"]


AUDIT_DEFECT_PAGE = """<!DOCTYPE html><html><head><style>
.hidden-under-reduce{opacity:1}@media (prefers-reduced-motion: reduce){.hidden-under-reduce{opacity:0}}
.box{height:40px;width:200px;overflow:hidden;white-space:nowrap;font-size:16px}
</style></head><body style="margin:0;font-family:Arial">
<h1>Title</h1><p class="hidden-under-reduce">This paragraph disappears for people who asked for less motion.</p>
<p>한글 문장</p><div class="box">Short label here ok</div>
<a href="#a" style="font-size:8px">x</a><a href="#a" style="font-size:8px">y</a>
<button type="button" aria-expanded="false" aria-controls="broken">Broken</button><div id="broken" hidden>Never shown</div>
<button type="button" aria-controls="box">Open</button><dialog id="box"><p>Hello</p></dialog>
<script>const b=document.querySelector('[aria-controls=box]');b.addEventListener('click',()=>document.getElementById('box').showModal());</script>
</body></html>"""


def _audit(html: str, tmp_path: Path, target_checks: bool = False):
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            return measure_craft_audit(browser, (tmp_path / "index.html").resolve().as_uri(), tmp_path.resolve(), 5000, CLIPPED_TEXT_SCRIPT, TEXT_OCCLUSION_SCRIPT, target_checks)
        finally:
            browser.close()


def test_the_craft_audit_reports_motion_font_zoom_and_disclosure_problems(tmp_path: Path) -> None:
    audit = _audit(AUDIT_DEFECT_PAGE, tmp_path)

    assert audit.reduced_motion_hidden_chars > 40
    assert audit.cjk_without_fallback == ["p"]
    assert any(item.startswith("div.box") for item in audit.enlarged_clipped)
    checks = {check.kind: check for check in audit.disclosures}
    assert checks["accordion"].opened is False
    assert (checks["dialog"].opened, checks["dialog"].escape_closed, checks["dialog"].focus_returned) == (True, True, True)
    assert audit.small_targets == [] and audit.layout_shift is None
    assert "disclosure_failed" in audit_issues(audit)


def test_the_target_checks_run_only_when_enabled(tmp_path: Path) -> None:
    audit = _audit(AUDIT_DEFECT_PAGE, tmp_path, target_checks=True)

    assert audit.small_targets
    assert audit.same_href_labels == ["x | y"]
    assert audit.h1_line_count == 1


def test_the_craft_audit_is_not_serialized_with_the_measurement() -> None:
    measurements = BrowserCraftMeasurements(audit=BrowserCraftAudit(failed_font_families=["inter"]))

    assert "audit" not in measurements.model_dump()
    assert "inter" not in BrowserEvaluationResult(enabled=True, craft=measurements).model_dump_json()


def test_a_scroll_reveal_that_fires_on_scroll_is_not_a_reduced_motion_problem(tmp_path: Path) -> None:
    page = JS_REVEAL_PAGE.replace("<body>", '<body><div style="height:900px"></div>')

    assert _audit(page, tmp_path).reduced_motion_hidden_chars == 0


def test_a_click_handler_that_never_returns_does_not_hang_the_audit(tmp_path: Path) -> None:
    audit = _audit("<details><summary>More</summary><p>Body</p></details><script>document.querySelector('summary').addEventListener('click',()=>{while(1){}})</script>", tmp_path)

    assert "details" in audit.incomplete


def test_an_escape_handler_that_never_returns_does_not_hang_the_audit(tmp_path: Path) -> None:
    page = ('<button type="button" aria-controls="box" onclick="box.showModal()">Open</button><dialog id="box"><p>Hi</p></dialog>'
            "<script>document.addEventListener('keydown',()=>{while(1){}})</script>")

    assert "dialog" in _audit(page, tmp_path).incomplete


def test_fonts_of_scroll_revealed_text_are_checked_and_a_failed_face_is_reported(tmp_path: Path) -> None:
    page = ("<style>@font-face{font-family:Broken;src:url(missing.woff2)}.reveal{opacity:0}p{font-family:Broken,serif}h1{font-family:Nowhere,serif}</style>"
            '<h1>Title</h1><div class="reveal"><p>Hidden until scrolled</p></div>')
    audit = _audit(page, tmp_path)

    assert audit.failed_font_families == ["broken"]
    assert audit.undeclared_font_families == ["nowhere"]


def test_vertically_clipped_text_at_twice_the_size_is_reported(tmp_path: Path) -> None:
    audit = _audit('<div class="fixed" style="height:60px;overflow:hidden;font-size:16px;line-height:1.5">Two short<br>lines here</div>', tmp_path)

    assert any(item.startswith("div.fixed") and item.endswith("(vertical)") for item in audit.enlarged_clipped)


def test_a_collapsed_grid_accordion_closes_and_an_always_open_one_is_not_a_failure(tmp_path: Path) -> None:
    page = """<style>.wrap{display:grid;grid-template-rows:0fr}.wrap>div{overflow:hidden}.wrap.open{grid-template-rows:1fr}p{margin:0}</style>
<button type="button" id="a" aria-expanded="false" aria-controls="answer">A</button><div class="wrap"><div><p id="answer">Answer</p></div></div>
<button type="button" id="b" aria-expanded="true" aria-controls="fixed">B</button><div id="fixed">Always open</div>
<script>a.addEventListener('click',()=>{const open=a.getAttribute('aria-expanded')!=='true';a.setAttribute('aria-expanded',open);a.nextElementSibling.classList.toggle('open',open)})</script>"""
    checks = {check.selector: check for check in _audit(page, tmp_path).disclosures}

    assert (checks["button#a"].opened, checks["button#a"].closed) == (True, True)
    assert (checks["button#b"].opened, checks["button#b"].closed) == (True, None)


def test_a_dialog_parked_off_screen_is_closed_and_escape_and_focus_problems_are_reported(tmp_path: Path) -> None:
    page = """<style>#box{position:fixed;top:0;right:0;width:300px;height:100%;transform:translateX(100%)}#box.open{transform:none}</style>
<button type="button" aria-controls="box">Open</button><div id="box" role="dialog"><button type="button" class="close">close</button></div>
<script>document.querySelector('[aria-controls]').addEventListener('click',()=>{box.classList.add('open');box.firstElementChild.focus()});box.firstElementChild.addEventListener('click',()=>box.classList.remove('open'))</script>"""
    check = _audit(page, tmp_path).disclosures[0]

    assert (check.opened, check.escape_closed, check.closed, check.focus_returned) == (True, False, True, False)


FAR_BUTTON_PAGE = """<style>body{margin:0}button{margin-top:2000px;background:#eee;border:0}%s</style><button type="button">Far</button>"""


@pytest.mark.parametrize(("style", "lost"), [("", []), ("@media (prefers-reduced-motion: no-preference){button:hover{background:#f00}}", ["button"])])
def test_hover_feedback_below_the_first_screen_is_compared_at_the_same_scroll(tmp_path: Path, style: str, lost: list[str]) -> None:
    assert _audit(FAR_BUTTON_PAGE % style, tmp_path).reduced_motion_lost_hover == lost


def test_feedback_is_paired_by_control_when_one_appears_only_without_reduced_motion(tmp_path: Path) -> None:
    page = """<style>button{background:#eee;border:0}@media (prefers-reduced-motion: reduce){#extra{display:none}}#extra:hover{background:#f00}</style>
<button type="button" id="extra">Extra</button><button type="button" id="plain">Plain</button>"""

    assert _audit(page, tmp_path).reduced_motion_lost_hover == []


def test_push_state_still_works_on_a_probed_page(tmp_path: Path) -> None:
    page = """<button type="button" aria-expanded="false" aria-controls="answer">Q</button><div id="answer" hidden>A</div>
<script>const b=document.querySelector('button');b.addEventListener('click',()=>{history.pushState({},'','?q');if(location.search!=='?q')return;
const open=b.getAttribute('aria-expanded')!=='true';b.setAttribute('aria-expanded',open);answer.hidden=!open})</script>"""
    check = _audit(page, tmp_path).disclosures[0]

    assert (check.opened, check.closed) == (True, True)


def test_labels_that_only_repeat_the_address_are_not_counted(tmp_path: Path) -> None:
    page = ('<p><a href="https://www.github.com/name/">github.com/name</a></p><p><a href="https://www.github.com/name/">GitHub 프로필</a></p>'
            '<p><a href="tel:010-1234-5678">010 1234 5678</a></p><p><a href="tel:010-1234-5678">전화</a></p>')

    assert _audit(page, tmp_path, target_checks=True).same_href_labels == []
