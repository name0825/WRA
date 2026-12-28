import pytest

from wra.browser.craft_measure import measure_focus_invisible
from wra.browser.guard import launch_guarded
from wra.browser.models import BrowserCraftMeasurements, BrowserEvaluationResult
from wra.generator.focus_repair import repair_invisible_focus
from wra.validator.visual import find_refinable_browser_defects

pytest.importorskip("playwright.sync_api")
import playwright.sync_api as pw


def _page(css: str, body: str = '<a href="#a" class="x">One</a> <button class="y">Two</button>') -> str:
    return f"<!DOCTYPE html><html><head><style>{css}</style></head><body>{body}</body></html>"


def _measure(html: str) -> list[str]:
    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            page = browser.new_page()
            page.set_content(html)
            return measure_focus_invisible(page)
        finally:
            browser.close()


@pytest.mark.parametrize(("css", "expected"), [
    ("", []),
    (".x:focus{outline:none;color:red}", ["a.x"]),
    (".x{outline:none}.x:focus-visible{box-shadow:0 0 0 3px red;transition:box-shadow .3s}", []),
    ("button{outline:none;border:1px solid #ccc}button:focus{border-color:blue}", []),
    (".y{outline:none}", ["button.y"]),
])
def test_measure_focus_invisible(css: str, expected: list[str]) -> None:
    assert _measure(_page(css)) == expected


def test_repair_leaves_working_focus_styles_alone() -> None:
    html = _page(".x:focus-visible{outline:4px solid red}")
    assert repair_invisible_focus(html) == (html, [])


def test_repair_marks_only_controls_whose_author_rule_removes_the_outline() -> None:
    html = _page(".y{outline:none}.x{outline:none}.x:focus-visible{box-shadow:0 0 0 3px red}")
    repaired, repairs = repair_invisible_focus(html)
    assert repairs == ["button.y"]
    assert 'class="y" data-wra-focus' not in html
    assert repaired.count('data-wra-focus="1"') == 1
    assert '<button data-wra-focus="1" class="y">' in repaired
    assert _measure(repaired) == []
    assert repair_invisible_focus(repaired) == (repaired, [])


def test_invisible_focus_reaches_the_refiner() -> None:
    result = BrowserEvaluationResult(enabled=True, craft=BrowserCraftMeasurements(focus_invisible_selectors=["a.x"]))
    assert any(finding.startswith("keyboard focus is invisible on a.x") for finding in find_refinable_browser_defects(result))


def _ring_pixels(html: str, selector: str) -> bool:
    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            page = browser.new_page(viewport={"width": 400, "height": 200})
            page.set_content(html)
            rest = page.screenshot()
            page.keyboard.press("Tab")
            while not page.evaluate("s => document.activeElement.matches(s)", selector):
                page.keyboard.press("Tab")
            return page.screenshot() != rest
        finally:
            browser.close()


@pytest.mark.parametrize("background", ["#fff", "#111"])
def test_repaired_and_healthy_white_text_buttons_show_a_ring(background: str) -> None:
    css = f"body{{background:{background}}}button{{color:#fff;background:#06c;border:0;margin:20px;padding:10px}}.y{{outline:none}}"
    html = _page(css, '<button class="x">One</button> <button class="y">Two</button>')
    repaired, repairs = repair_invisible_focus(html)
    assert repairs == ["button.y"]
    assert _ring_pixels(repaired, ".x")
    assert _ring_pixels(repaired, ".y")


def test_focus_measurement_is_stable_under_smooth_scrolling() -> None:
    links = "".join(f'<p style="height:500px"><a href="#a" id="l{i}">{i}</a></p>' for i in range(6))
    html = _page("html{scroll-behavior:smooth}a:focus{outline:none}", links)
    assert _measure(html) == [f"a#l{i}" for i in range(6)]


@pytest.mark.parametrize("css", [
    "button{all:unset}",
    "button{ou\\74line:none}",
])
def test_repair_does_not_need_the_word_outline(css: str) -> None:
    assert repair_invisible_focus(_page(css))[1] == ["button.y"]


def test_repair_reaches_controls_past_the_twentieth() -> None:
    links = "".join(f'<a href="#a">{i}</a> ' for i in range(30))
    repaired, _ = repair_invisible_focus(_page("a{outline:none}", links))
    assert repaired.count('data-wra-focus="1"') == 30


def test_repair_drops_stale_markers_so_a_new_focus_style_wins() -> None:
    repaired, _ = repair_invisible_focus(_page(".y{outline:none}"))
    restyled = repaired.replace(".y{outline:none}", ".y{outline:none}.y:focus-visible{box-shadow:0 0 0 3px red}")
    cleaned, _ = repair_invisible_focus(restyled)
    assert "data-wra-focus" not in cleaned
