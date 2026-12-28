from pathlib import Path

import pytest

from wra.browser.craft_measure import measure_reduced_motion_hidden
from wra.browser.guard import launch_guarded
from wra.generator.motion_repair import repair_reduced_motion


def _page(css: str, body: str = "<p>Visible text</p>") -> str:
    return f"<!DOCTYPE html><html><head><style>{css}</style></head><body>{body}</body></html>"


@pytest.mark.parametrize("page", [
    _page("p{color:red}"),
    _page("p{transition:none;animation:none}"),
    _page("/* transition: all 1s; @keyframes x {} */p{color:red}"),
    _page("p{color:red}", "<!-- <div style=\"transition:all 1s\"></div> --><script>el.style.cssText='animation: x 1s'</script><p>t</p>"),
    _page("p{transition:transform 1s}@media screen and (prefers-reduced-motion: reduce){p{transition:none}}"),
])
def test_pages_without_motion_or_already_handling_it_are_left_alone(page: str) -> None:
    assert repair_reduced_motion(page) == (page, [])


@pytest.mark.parametrize("page", [
    _page("a{transition:color .2s}"),
    _page("p{animation:spin 2s linear infinite}@keyframes spin{to{transform:rotate(1turn)}}"),
    _page("", '<p style="transition: transform .3s">t</p>'),
    _page("html{color:red}@media (prefers-reduced-motion: no-preference){p{transition:transform 1s}}"),
])
def test_motion_gets_one_reduced_motion_block(page: str) -> None:
    once, repairs = repair_reduced_motion(page)

    assert repairs
    assert once.count('data-wra-repair="reduced-motion"') == 1
    assert once.index("reduced-motion") < once.index("</head>")
    assert repair_reduced_motion(once) == (once, [])


def test_under_reduced_motion_entrance_text_is_visible_and_colour_transitions_stay(tmp_path: Path) -> None:
    pw = pytest.importorskip("playwright.sync_api")
    page_html, _ = repair_reduced_motion(_page(
        "p{opacity:0;animation:fadeIn 3s ease 5s forwards}@keyframes fadeIn{to{opacity:1}}a{transition:color 1s,transform 1s}",
        '<p>Entrance paragraph</p><a href="#x">link</a>',
    ))
    (tmp_path / "index.html").write_text(page_html, encoding="utf-8")

    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            page = browser.new_page()
            page.goto((tmp_path / "index.html").resolve().as_uri())
            page.emulate_media(reduced_motion="no-preference")
            hidden, total = measure_reduced_motion_hidden(page)
            restored = page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
            page.emulate_media(reduced_motion="reduce")
            properties = page.evaluate("getComputedStyle(document.querySelector('a')).transitionProperty")
        finally:
            browser.close()

    assert total > 0 and hidden == 0
    assert restored is False
    assert "color" in properties and "transform" not in properties


@pytest.mark.parametrize("css", [
    ".s{opacity:0;animation:f 6s infinite}@keyframes f{50%{opacity:1}}",
    ".s{animation-name:f;animation-duration:6s;animation-iteration-count:infinite}@keyframes f{50%{visibility:hidden}}",
    "@-webkit-keyframes f{50%{opacity:1}}.s{-webkit-animation:f 6s infinite}",
    ".s{animation:spin 1s infinite, f 6s ease infinite}@keyframes spin{to{rotate:1turn}}@keyframes f{50%{clip-path:inset(100%)}}",
    "@keyframes f{50%{transform:translateX(-100%)}}.s{animation:f 6s infinite}",
    ".s{animation-name:f}.s.on{animation-iteration-count:infinite}@keyframes f{50%{opacity:1}}",
])
def test_an_endless_hiding_animation_is_not_cut_short(css: str) -> None:
    page, repairs = repair_reduced_motion(_page(css))

    assert repairs
    assert "animation-iteration-count:1" not in page and "animation-duration:0.01ms" not in page
    assert "transition-property:color" in page and "scroll-behavior:auto" in page


@pytest.mark.parametrize("css", [
    ".p{animation:float 2s infinite}@keyframes float{50%{transform:translateY(-8px)}}",
    ".p{animation:float 2s infinite}.e{animation:f 1s forwards}@keyframes float{50%{scale:1.1}}@keyframes f{to{opacity:1}}",
])
def test_an_endless_animation_that_hides_nothing_is_still_stopped(css: str) -> None:
    page, _ = repair_reduced_motion(_page(css))

    assert "animation-iteration-count:1!important" in page


@pytest.mark.parametrize("css,body,expected", [
    (".s{opacity:0;animation:f 6s infinite}@keyframes f{from,to{opacity:1}}", '<p class="s">one</p>', ("1", "infinite")),
    ("p{animation:pulse 1s infinite}@keyframes pulse{50%{transform:scale(1.1)}}", "<p>one</p>", ("1", "1")),
])
def test_under_reduced_motion_a_crossfade_keeps_running_and_a_pulse_stops(tmp_path: Path, css: str, body: str, expected: tuple[str, str]) -> None:
    pw = pytest.importorskip("playwright.sync_api")
    page_html, _ = repair_reduced_motion(_page(css, body))
    (tmp_path / "index.html").write_text(page_html, encoding="utf-8")

    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            page = browser.new_page()
            page.emulate_media(reduced_motion="reduce")
            page.goto((tmp_path / "index.html").resolve().as_uri())
            page.wait_for_timeout(200)
            state = page.evaluate("(() => { const s = getComputedStyle(document.querySelector('p')); return [s.opacity, s.animationIterationCount]; })()")
        finally:
            browser.close()

    assert tuple(state) == expected


def test_an_endless_animation_held_in_a_custom_property_is_not_cut_short() -> None:
    page, _ = repair_reduced_motion(_page(":root{--a:f 9s infinite}.s{animation:var(--a)}@keyframes f{50%{opacity:1}}"))

    assert "animation-iteration-count:1" not in page


def test_a_variable_animation_without_an_endless_custom_property_is_stopped() -> None:
    page, _ = repair_reduced_motion(_page(":root{--a:f 9s}.s{animation:var(--a)}@keyframes f{50%{opacity:1}}"))

    assert "animation-iteration-count:1!important" in page
