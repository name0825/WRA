from pathlib import Path

import pytest

from wra.browser.evaluator import BrowserEvaluator
from wra.browser.guard import launch_guarded
from wra.browser.menu_probe import probe_mobile_menu
from wra.browser.models import BrowserConfig, BrowserEvaluationResult, BrowserViewport, MobileMenuProbe
from wra.core.defects import defect_key
from wra.validator.visual import MOBILE_MENU_PREFIX, find_menu_floor_defects, find_overflow_defects, find_refinable_browser_defects, find_unopenable_menu

pytest.importorskip("playwright.sync_api")
import playwright.sync_api as pw

MOBILE = {"width": 390, "height": 844}
LINKS = '<li><a href="#a">About us</a></li><li><a href="#b">Services</a></li><li><a href="#c">Contact</a></li>'
BASE_CSS = "body{margin:0}header{display:flex;justify-content:space-between;align-items:center;padding:12px}.toggle{display:block;width:44px;height:44px}ul{list-style:none;margin:0;padding:0}"


def _page(css: str, body: str, script: str = "") -> str:
    return f"<!DOCTYPE html><html><head><style>{BASE_CSS}{css}</style></head><body>{body}<script>{script}</script></body></html>"


WORKING_PAGE = _page(
    ".nav-links{display:none}.nav-links.open{display:block}",
    f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header><main><p>Body</p></main>',
    "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o))});",
)
NO_HANDLER_PAGE = _page(
    ".nav-links{display:none}",
    f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header>',
)
OFFSCREEN_PAGE = _page(
    ".nav-links{position:absolute;top:100%;left:0;right:0;visibility:hidden}.nav-links.open{visibility:visible}",
    f'<header style="height:60px"><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header><div style="height:2000px"></div>',
    "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o))});",
)
ARIA_ONLY_PAGE = _page(
    ".nav-links{display:none}",
    f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header>',
    "const b=document.querySelector('.nav-toggle');b.addEventListener('click',()=>b.setAttribute('aria-expanded',String(b.getAttribute('aria-expanded')!=='true')));",
)
ALWAYS_VISIBLE_PAGE = _page(
    "nav ul{display:flex;gap:8px}",
    f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul>{LINKS}</ul></nav></header>',
)
NO_NAV_PAGE = _page("", "<header><h1>Brand</h1></header><main><p>Body with a <a href='#x'>plain link</a>.</p></main>")


def _probe(html: str, tmp_path: Path) -> MobileMenuProbe | None:
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    with pw.sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            return probe_mobile_menu(browser, (tmp_path / "index.html").resolve().as_uri(), tmp_path.resolve(), 10000, MOBILE)
        finally:
            browser.close()


def test_a_working_class_toggle_menu_passes(tmp_path: Path) -> None:
    probe = _probe(WORKING_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened, probe.aria_mismatch) == (True, True, True, False)
    assert probe.reason is None
    assert "nav-toggle" in probe.toggle
    assert find_refinable_browser_defects(BrowserEvaluationResult(enabled=True, mobile_menu=probe)) == []


def test_a_toggle_without_a_handler_never_opens_the_menu(tmp_path: Path) -> None:
    probe = _probe(NO_HANDLER_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is False
    assert probe.reason == "links stay hidden"


def test_a_menu_that_opens_below_the_viewport_is_reported_with_its_position(tmp_path: Path) -> None:
    probe = _probe(OFFSCREEN_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is False
    assert "outside the viewport" in probe.reason
    assert "y=" in probe.reason


def test_aria_expanded_flipping_without_showing_links_is_a_mismatch(tmp_path: Path) -> None:
    probe = _probe(ARIA_ONLY_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is False
    assert probe.aria_mismatch is True


@pytest.mark.parametrize("page", [ALWAYS_VISIBLE_PAGE, NO_NAV_PAGE])
def test_pages_without_a_collapsible_nav_are_not_probed(tmp_path: Path, page: str) -> None:
    assert _probe(page, tmp_path) is None


def _result(menu: MobileMenuProbe | None) -> BrowserEvaluationResult:
    return BrowserEvaluationResult(enabled=True, mobile_menu=menu)


def test_a_mobile_menu_defect_is_reported_only_for_a_failed_probe() -> None:
    passed = MobileMenuProbe(toggle="button.nav-toggle", width=390, opened=True, closed=True, keyboard_opened=True, aria_mismatch=False)

    assert find_refinable_browser_defects(_result(None)) == []
    assert find_refinable_browser_defects(_result(passed)) == []
    assert find_refinable_browser_defects(BrowserEvaluationResult(enabled=False, mobile_menu=passed.model_copy(update={"opened": False}))) == []


def test_a_menu_that_does_not_open_yields_one_defect_with_a_fix_hint() -> None:
    failed = MobileMenuProbe(toggle="button.nav-toggle", width=390, opened=False, reason="links open outside the viewport (top y=844)")

    findings = find_refinable_browser_defects(_result(failed))

    assert len(findings) == 1
    assert findings[0].startswith(MOBILE_MENU_PREFIX)
    assert "`button.nav-toggle`" in findings[0]
    assert "390px" in findings[0]
    assert "y=844" in findings[0]
    assert "aria-expanded" in findings[0]


def test_a_menu_that_stays_open_or_ignores_the_keyboard_is_a_defect() -> None:
    stuck = MobileMenuProbe(toggle="button.nav-toggle", width=390, opened=True, closed=False, reason="links stay visible after tapping the toggle again")
    keyboard = MobileMenuProbe(toggle="button.nav-toggle", width=390, opened=True, closed=True, keyboard_opened=False, reason="toggle not focusable")

    assert "again does not hide" in find_refinable_browser_defects(_result(stuck))[0]
    assert "Enter" in find_refinable_browser_defects(_result(keyboard))[0]
    assert "toggle not focusable" in find_refinable_browser_defects(_result(keyboard))[0]


def test_old_serialized_results_load_without_a_mobile_menu() -> None:
    restored = BrowserEvaluationResult.model_validate_json(BrowserEvaluationResult(enabled=True).model_dump_json())
    legacy = BrowserEvaluationResult.model_validate({"enabled": True, "viewports": []})
    failed = MobileMenuProbe(toggle="button", width=390, opened=False, reason="links stay hidden")

    assert restored.mobile_menu is None and legacy.mobile_menu is None
    assert BrowserEvaluationResult.model_validate_json(_result(failed).model_dump_json()).mobile_menu == failed


TOGGLE_JS = "const b=document.querySelector('.nav-toggle'),m=document.querySelector('header nav');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o))});"
HEADER = f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul>{LINKS}</ul></nav></header>'
TOC = "".join(f'<li><a href="#s{i}">Section {i}</a></li>' for i in range(8))
OPEN_CSS = "header nav{display:none}header nav.open{display:block}"
OVERLAY_CSS = "header nav{display:none;position:fixed;top:0;left:0;right:0;bottom:0;background:#fff;z-index:10}header nav.open{display:block}"
BODY_TOC_PAGE = _page(OPEN_CSS, HEADER + f'<main><div style="height:1500px"></div><nav class="toc"><ul>{TOC}</ul></nav></main>', TOGGLE_JS)
OVERLAY_WITH_CLOSE_PAGE = _page(
    OVERLAY_CSS,
    HEADER.replace("<ul>", '<button class="menu-close" aria-label="Close menu" onclick="document.querySelector(\'header nav\').classList.remove(\'open\')">x</button><ul>'),
    TOGGLE_JS,
)
OVERLAY_WITHOUT_CLOSE_PAGE = _page(OVERLAY_CSS, HEADER, TOGGLE_JS)
SLOW_TRANSITION_PAGE = _page("header nav{visibility:hidden;opacity:0;transition:opacity .8s,visibility .8s}header nav.open{visibility:visible;opacity:1}", HEADER, TOGGLE_JS)


def test_a_table_of_contents_nav_in_the_page_body_does_not_fail_a_working_menu(tmp_path: Path) -> None:
    probe = _probe(BODY_TOC_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, True)


def test_an_overlay_menu_with_its_own_close_control_passes(tmp_path: Path) -> None:
    probe = _probe(OVERLAY_WITH_CLOSE_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, True)


def test_an_overlay_menu_that_covers_the_toggle_without_a_close_control_fails(tmp_path: Path) -> None:
    probe = _probe(OVERLAY_WITHOUT_CLOSE_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is True
    assert probe.closed is False
    assert "no close control" in probe.reason


def test_a_slow_visibility_transition_is_waited_for(tmp_path: Path) -> None:
    probe = _probe(SLOW_TRANSITION_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, True)


ONCE_JS = TOGGLE_JS.replace("});", "},{once:true});", 1)
NO_REOPEN_PAGE = _page(
    OVERLAY_CSS,
    HEADER.replace("<ul>", '<button class="menu-close" aria-label="Close menu" onclick="document.querySelector(\'header nav\').classList.remove(\'open\')">x</button><ul>'),
    ONCE_JS,
)
NO_HEADER_PAGE = _page(
    "nav{display:none}nav.open{display:block}",
    f'<main><div class="bar"><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul>{LINKS}</ul></nav></div><p>Body</p></main>',
    "const b=document.querySelector('.nav-toggle'),m=document.querySelector('nav');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o))});",
)


def test_a_toggle_that_cannot_reopen_a_menu_closed_by_its_close_control_says_so(tmp_path: Path) -> None:
    probe = _probe(NO_REOPEN_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, False)
    assert probe.reason == "the toggle does not reopen the menu after closing it"


def test_a_nav_inside_main_is_used_when_the_page_has_no_header(tmp_path: Path) -> None:
    probe = _probe(NO_HEADER_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, True)


LOGO_ONLY_PAGE = _page(
    ".nav-links{display:none}",
    f'<header><a class="nav-logo" href="#top">Brand</a><nav><ul class="nav-links">{LINKS}</ul></nav></header><main><p>Body</p></main>',
)
ICON_JS = "const b=document.querySelector('header button'),m=document.querySelector('.nav-links');b.addEventListener('click',()=>m.classList.toggle('open'));"
LOGO_AND_ICON_PAGE = _page(
    ".nav-links{display:none}.nav-links.open{display:block}",
    f'<header><a class="nav-logo" href="#top">Brand</a><button class="p-2">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header><main><p>Body</p></main>',
    ICON_JS,
)
def _cta_page(link: str) -> str:
    return _page(
        ".nav-links{display:none}.nav-links.open{display:block}",
        f'<header>{link}<button class="md:hidden p-2">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header><main><p>Body</p></main>',
        ICON_JS,
    )
ANCHOR_TOGGLE_PAGE = _page(
    ".nav-links{display:none}.nav-links.open{display:block}",
    f'<header><a class="nav-toggle" href="#menu">&#9776;</a><nav><ul class="nav-links">{LINKS}</ul></nav></header><main><p>Body</p></main>',
    "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links');b.addEventListener('click',e=>{e.preventDefault();m.classList.toggle('open')});",
)


def test_a_logo_link_beside_hidden_nav_links_is_not_taken_for_the_toggle(tmp_path: Path) -> None:
    assert _probe(LOGO_ONLY_PAGE, tmp_path) is None


def test_an_icon_button_is_the_toggle_beside_a_logo_link(tmp_path: Path) -> None:
    probe = _probe(LOGO_AND_ICON_PAGE, tmp_path)

    assert probe is not None
    assert "button" in probe.toggle
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, True)


@pytest.mark.parametrize("link", ['<a class="nav-cta" href="#contact">Contact</a>', '<a class="nav-btn" href="#contact">Contact</a>', '<a role="button" class="nav-cta" href="#contact">Contact</a>'])
def test_an_icon_button_is_the_toggle_beside_a_cta_link(tmp_path: Path, link: str) -> None:
    probe = _probe(_cta_page(link), tmp_path)

    assert probe is not None
    assert "button" in probe.toggle
    assert (probe.opened, probe.closed, probe.keyboard_opened) == (True, True, True)


def _nav_page(css: str, header_extra: str = "", before_nav: str = "") -> str:
    return _page(css, f'{before_nav}<header><a class="logo" href="#top">Brand</a>{header_extra}<nav><ul class="nav-links">{LINKS}</ul></nav></header><main><p>Body</p></main>')


HIDDEN_NAV_PAGE = _nav_page("@media(max-width:767px){nav{display:none}}")
BELOW_FOLD_NAV_PAGE = _page("", f'<div style="height:1200px"></div><header><nav><ul class="nav-links">{LINKS}</ul></nav></header>')
WRAPPED_NAV_PAGE = _nav_page("header{flex-wrap:wrap}nav ul{display:flex;flex-wrap:wrap;gap:8px}")
CONTROL_NAV_PAGE = _nav_page("@media(max-width:767px){nav{display:none}}", '<button class="cta">Contact us</button>')
NEVER_SHOWN_NAV_PAGE = _nav_page("nav{display:none}")


def test_a_nav_hidden_on_mobile_without_any_menu_button_is_reported(tmp_path: Path) -> None:
    probe = _probe(HIDDEN_NAV_PAGE, tmp_path)

    assert probe is not None
    assert probe.toggle is None
    assert (probe.opened, probe.keyboard_opened, probe.width) == (False, False, 390)
    assert "no menu button" in probe.reason
    findings = find_refinable_browser_defects(_result(probe))
    assert len(findings) == 1
    assert findings[0].startswith(MOBILE_MENU_PREFIX)
    assert "no menu button" in findings[0]
    assert "toggle button" in findings[0]
    assert find_unopenable_menu(_result(probe)) == findings


@pytest.mark.parametrize("page", [BELOW_FOLD_NAV_PAGE, WRAPPED_NAV_PAGE, CONTROL_NAV_PAGE, NEVER_SHOWN_NAV_PAGE], ids=["below-fold", "wrapped", "header-button", "never-shown"])
def test_a_nav_that_is_shown_or_may_have_an_undetected_toggle_or_is_never_shown_is_not_reported(tmp_path: Path, page: str) -> None:
    assert _probe(page, tmp_path) is None


HIDE_NAV_CSS = "@media(max-width:767px){nav{display:none}}"
FIXED_CSS = ".fixed{position:fixed}.top-4{top:16px}.right-4{right:16px}"
FIXED_BUTTON_OUTSIDE_HEADER_PAGE = _nav_page(HIDE_NAV_CSS + FIXED_CSS, before_nav='<button aria-label="menu" aria-expanded="false" aria-controls="m" class="fixed top-4 right-4">&#9776;</button>')
DIV_ONCLICK_PAGE = _nav_page(HIDE_NAV_CSS, '<div onclick="document.title=1">&#9776;</div>')
LINKS_IN_HEADER_DIV_PAGE = _nav_page(HIDE_NAV_CSS, f'<div class="mobile-links"><ul>{LINKS}</ul></div>')
BOTTOM_BAR_PAGE = _page(HIDE_NAV_CSS, f'<header><a class="logo" href="#top">Brand</a><nav><ul>{LINKS}</ul></nav></header><main><p>Body</p></main><div class="bar"><a href="#a">About us</a><a href="#b">Services</a><a href="#c">Contact</a></div>')
SECOND_NAV_IN_MAIN_PAGE = _page("@media(max-width:767px){header nav{display:none}}", f'<header><a class="logo" href="#top">Brand</a><nav><ul>{LINKS}</ul></nav></header><main><nav class="mobile"><ul>{LINKS}</ul></nav></main>')
CHECKBOX_LABEL_PAGE = _nav_page(HIDE_NAV_CSS + ".top-4{margin:0}", before_nav='<input type="checkbox" id="m" style="display:none"><label for="m" class="top-4">Open</label>')
BRAND_IN_NAV_PAGE = _page("@media(max-width:767px){.links{display:none}}", f'<header><a href="#top">Brand</a><div class="links"><ul>{LINKS}</ul></div></header><main><p>Body</p></main>')


@pytest.mark.parametrize(
    "page",
    [FIXED_BUTTON_OUTSIDE_HEADER_PAGE, DIV_ONCLICK_PAGE, LINKS_IN_HEADER_DIV_PAGE, BOTTOM_BAR_PAGE, SECOND_NAV_IN_MAIN_PAGE, CHECKBOX_LABEL_PAGE],
    ids=["fixed-button-outside-header", "div-onclick", "links-in-header-div", "bottom-bar", "second-nav-in-main", "checkbox-label"],
)
def test_a_page_that_may_have_a_menu_control_or_shows_the_same_links_elsewhere_is_not_reported(tmp_path: Path, page: str) -> None:
    assert _probe(page, tmp_path) is None


def test_a_brand_link_inside_the_hidden_nav_does_not_hide_a_missing_menu(tmp_path: Path) -> None:
    probe = _probe(BRAND_IN_NAV_PAGE, tmp_path)

    assert probe is not None
    assert probe.toggle is None


def test_one_body_link_to_a_nav_target_does_not_hide_a_missing_menu(tmp_path: Path) -> None:
    page = _page(HIDE_NAV_CSS, f'<header><a class="logo" href="#top">Brand</a><nav><ul>{LINKS}</ul></nav></header><main><a href="#a">About us</a></main>')
    probe = _probe(page, tmp_path)

    assert probe is not None
    assert probe.toggle is None


def test_a_menu_probe_without_a_toggle_round_trips() -> None:
    probe = MobileMenuProbe(width=390, opened=False, keyboard_opened=False, reason="the navigation links are hidden and the page has no menu button")

    assert BrowserEvaluationResult.model_validate_json(_result(probe).model_dump_json()).mobile_menu == probe


def test_an_anchor_hamburger_is_still_the_toggle(tmp_path: Path) -> None:
    probe = _probe(ANCHOR_TOGGLE_PAGE, tmp_path)

    assert probe is not None
    assert "nav-toggle" in probe.toggle
    assert probe.opened is True


def _sections(count: int = 5, height: int = 700, style: str = "") -> str:
    return "".join(f'<section id="s{i}" style="{style}"><h2>Section {i}</h2><p>Text</p><div style="height:{height}px"></div></section>' for i in range(count))


def _long_page(before: str = "", after: str = "", count: int = 5, height: int = 700, style: str = "", css: str = "") -> str:
    return _page(css, f'<a class="skip" href="#main">Skip to content</a>{before}<main id="main"><h1>Brand</h1><a href="#s1">Start</a>{_sections(count, height, style)}</main>{after}')


SECTION_LINKS = "".join(f'<a href="#s{i}">Link {i}</a>' for i in range(3))
NAV_MISSING_PAGE = _long_page()


def test_a_long_page_with_sections_but_no_navigation_is_reported(tmp_path: Path) -> None:
    probe = _probe(NAV_MISSING_PAGE, tmp_path)

    assert probe is not None
    assert probe.nav_missing is True
    assert probe.sections == 5
    assert probe.toggle is None and probe.width == 390 and probe.opened is False and probe.keyboard_opened is False
    refinable = find_refinable_browser_defects(_result(probe))
    unopenable = find_unopenable_menu(_result(probe))
    assert refinable == unopenable
    assert len(refinable) == 1
    assert refinable[0].startswith(MOBILE_MENU_PREFIX)
    assert "5 sections" in refinable[0]
    assert "<nav>" in refinable[0] and "aria-expanded" in refinable[0] and "Enter" in refinable[0]


def test_reveal_hidden_sections_still_count_as_sections(tmp_path: Path) -> None:
    probe = _probe(_long_page(style="opacity:0"), tmp_path)

    assert probe is not None and probe.nav_missing is True and probe.sections == 5


@pytest.mark.parametrize(
    "page",
    [
        _long_page(height=100),
        _long_page(count=2, height=1800),
        _long_page(before=f"<div>{SECTION_LINKS}</div>"),
        _long_page(after=f"<footer>{SECTION_LINKS}</footer>"),
        _long_page(before='<div><a href="projects.html">Projects</a></div>'),
        _long_page(before='<header><button aria-label="Menu" aria-expanded="false">&#9776;</button></header>'),
    ],
    ids=["short", "few-sections", "links-in-div", "footer-links", "page-link", "menu-button"],
)
def test_a_page_with_some_way_to_navigate_is_not_reported_as_missing_navigation(tmp_path: Path, page: str) -> None:
    probe = _probe(page, tmp_path)

    assert probe is None or probe.nav_missing is False


@pytest.mark.parametrize(
    "extra",
    ['<button class="back-to-top" style="position:fixed;bottom:8px;right:8px">Up</button>', '<button aria-label="Toggle theme" style="position:fixed;bottom:8px;right:8px">Dark</button>', '<button onclick="scrollTo(0,0)" style="position:fixed;bottom:8px">맨 위로</button>'],
    ids=["back-to-top", "theme", "korean-top"],
)
def test_a_back_to_top_or_theme_button_does_not_hide_a_missing_navigation(tmp_path: Path, extra: str) -> None:
    probe = _probe(_long_page(after=extra), tmp_path)

    assert probe is not None and probe.nav_missing is True


def test_a_missing_navigation_probe_round_trips_and_old_json_loads() -> None:
    probe = MobileMenuProbe(width=390, opened=False, keyboard_opened=False, nav_missing=True, sections=5, reason="the page has no navigation links and no menu button")
    legacy = MobileMenuProbe.model_validate({"width": 390, "opened": False})

    assert BrowserEvaluationResult.model_validate_json(_result(probe).model_dump_json()).mobile_menu == probe
    assert legacy.nav_missing is False and legacy.sections is None


def _aside_sections() -> str:
    return "".join(f'<section id="g{i}"><h2>Group {i}</h2><h2>Group {i} more</h2><div style="height:700px"></div></section>' for i in range(4))


def test_four_links_to_sections_that_each_hold_two_headings_count_as_navigation(tmp_path: Path) -> None:
    links = "".join(f'<a href="#g{i}">Group {i}</a>' for i in range(4))
    probe = _probe(_page("", f"<aside>{links}</aside><main>{_aside_sections()}</main>"), tmp_path)

    assert probe is None or probe.nav_missing is False


@pytest.mark.parametrize(
    "extra",
    [
        '<select><option>One</option><option>Two</option></select>',
        '<div><button>Web</button><button>Mobile</button><button>Data</button></div>',
        '<div role="tablist"><div role="tab">Web</div><div role="tab">Mobile</div><div role="tab">Data</div></div>',
        '<ul style="list-style:none;padding:0"><li style="cursor:pointer">Web</li><li style="cursor:pointer">Mobile</li><li style="cursor:pointer">Data</li></ul>',
    ],
    ids=["select", "three-buttons", "tabs", "pointer-items"],
)
def test_script_driven_navigation_widgets_are_not_reported_as_missing_navigation(tmp_path: Path, extra: str) -> None:
    probe = _probe(_long_page(before=extra), tmp_path)

    assert probe is None or probe.nav_missing is False


def _h3_sections(count: int, height: int = 700) -> str:
    return "".join(f'<section id="p{i}"><h3>Project {i}</h3><p>Text</p><div style="height:{height}px"></div></section>' for i in range(count))


def test_top_level_sections_titled_with_h3_count_as_sections(tmp_path: Path) -> None:
    probe = _probe(_page("", f'<main><h1>Brand</h1><section><h2>About</h2><p>Hi</p></section>{_h3_sections(5)}</main>'), tmp_path)

    assert probe is not None and probe.nav_missing is True and probe.sections == 6


@pytest.mark.parametrize(
    "body",
    [
        '<main><h1>Brand</h1><section>' + "".join(f"<article><h3>Card {i}</h3><div style='height:700px'></div></article>" for i in range(6)) + "</section></main>",
        '<main><section><h1>Brand</h1><h3>Tagline</h3></section>' + _h3_sections(2) + "</main>",
        '<main><section><h3>All</h3>' + _h3_sections(5) + "</section></main>",
    ],
    ids=["cards-in-one-section", "hero-section", "nested-sections"],
)
def test_h3_cards_the_hero_and_nested_sections_do_not_inflate_the_section_count(tmp_path: Path, body: str) -> None:
    probe = _probe(_page("", body), tmp_path)

    assert probe is None or probe.nav_missing is False


HEADER_CONTACTS = '<a href="https://github.com/x/y">GitHub</a><a href="mailto:a@b.co">Mail</a><a href="tel:+8210">Call</a>'


def test_a_header_wrapping_the_hero_is_not_taken_for_navigation(tmp_path: Path) -> None:
    probe = _probe(_long_page(before=f'<header><h1>Hero</h1><a href="#s1">Start</a>{HEADER_CONTACTS}</header>'), tmp_path)

    assert probe is not None and probe.nav_missing is True and probe.sections == 5


@pytest.mark.parametrize(
    "before",
    [
        f'<header><h1>Hero</h1>{SECTION_LINKS}{HEADER_CONTACTS}</header>',
        f'<header><h1>Hero</h1><a href="projects.html">Projects</a>{HEADER_CONTACTS}</header>',
    ],
    ids=["in-page-links", "page-link"],
)
def test_a_header_without_nav_that_links_to_sections_or_pages_still_counts_as_navigation(tmp_path: Path, before: str) -> None:
    probe = _probe(_long_page(before=before), tmp_path)

    assert probe is None or probe.nav_missing is False


def test_a_missing_navigation_is_not_reported_for_a_page_that_was_not_created() -> None:
    probe = MobileMenuProbe(width=390, opened=False, keyboard_opened=False, nav_missing=True, sections=5, reason="x")

    assert len(find_refinable_browser_defects(_result(probe))) == 1
    assert find_refinable_browser_defects(_result(probe), report_missing_nav=False) == []


MOBILE_COPY_CSS = ".nav-links{display:none}.mobile-menu{display:none}.mobile-menu.open{display:block}"
MOBILE_COPY_JS = "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.mobile-menu');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o))});"
SEPARATE_COPY_BODY = f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header><div class="mobile-menu" id="mobileMenu"><ul>{LINKS}</ul></div><main><p>Body</p></main>'
SEPARATE_COPY_PAGE = _page(MOBILE_COPY_CSS, SEPARATE_COPY_BODY, MOBILE_COPY_JS)
SEPARATE_COPY_NO_HANDLER_PAGE = _page(MOBILE_COPY_CSS, SEPARATE_COPY_BODY)
UNRELATED_REVEAL_PAGE = _page(
    MOBILE_COPY_CSS,
    SEPARATE_COPY_BODY.replace(f'<ul>{LINKS}</ul></div>', '<ul><li><a href="https://x.test/1">Alpha</a></li><li><a href="https://x.test/2">Beta</a></li><li><a href="https://x.test/3">Gamma</a></li></ul></div>'),
    MOBILE_COPY_JS,
)
SEPARATE_COPY_ONCE_PAGE = _page(MOBILE_COPY_CSS, SEPARATE_COPY_BODY, MOBILE_COPY_JS.replace("});", "},{once:true});", 1))
SEPARATE_COPY_FOOTER_PAGE = _page(MOBILE_COPY_CSS + "footer{display:none}.mobile-menu.open ~ footer{display:block}", SEPARATE_COPY_BODY.replace('<div class="mobile-menu" id="mobileMenu">', '<div class="mobile-menu" id="mobileMenu" style="display:none">') + "<footer><ul>" + LINKS + "</ul></footer>", MOBILE_COPY_JS.replace("m.classList.toggle('open')", "(document.querySelector('footer').style.display='block')"))


def test_a_separate_mobile_menu_copy_outside_the_nav_opens_closes_and_takes_the_keyboard(tmp_path: Path) -> None:
    probe = _probe(SEPARATE_COPY_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened, probe.aria_mismatch) == (True, True, True, False)
    assert probe.reason is None


def test_a_separate_mobile_menu_copy_with_a_dead_toggle_still_stays_hidden(tmp_path: Path) -> None:
    probe = _probe(SEPARATE_COPY_NO_HANDLER_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is False
    assert probe.reason == "links stay hidden"


def test_links_revealed_by_the_toggle_that_do_not_match_the_nav_do_not_count_as_the_menu(tmp_path: Path) -> None:
    probe = _probe(UNRELATED_REVEAL_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is False
    assert probe.reason == "links stay hidden"


def test_a_separate_mobile_menu_copy_that_opens_but_never_closes_is_reported(tmp_path: Path) -> None:
    probe = _probe(SEPARATE_COPY_ONCE_PAGE, tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed) == (True, False)
    assert probe.reason == "links stay visible after tapping the toggle again"


def test_footer_links_revealed_by_the_toggle_do_not_count_as_the_menu(tmp_path: Path) -> None:
    probe = _probe(SEPARATE_COPY_FOOTER_PAGE, tmp_path)

    assert probe is not None
    assert probe.opened is False
    assert probe.reason == "links stay hidden"


TOGGLE_JS = "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o))});"
TOGGLE_HEADER = f'<header><a class="logo" href="#top">Brand</a><button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button><nav><ul class="nav-links">{LINKS}</ul></nav></header>'
TARGETS = "".join(f'<section id="{i}" style="padding-top:150px;height:900px"><h2>Target {i}</h2></section>' for i in "abc")
OFFSCREEN_FOCUS_PAGE = _page(".nav-links{position:fixed;top:-500px;left:0}.nav-links.open{top:80px}", TOGGLE_HEADER, TOGGLE_JS)
SKIP_LINK_PAGE = _page(
    ".nav-links{display:none}.nav-links.open{display:block}.skip{position:absolute;top:-100px}.skip:focus{top:0}",
    TOGGLE_HEADER.replace("<header>", '<header><a class="skip" href="#a">Skip</a>'),
    TOGGLE_JS,
)
COVERING_MENU_PAGE = _page(
    "header{position:fixed;top:0;left:0;right:0;background:#fff}.nav-links{display:none}.nav-links.open{display:block;position:fixed;top:70px;left:0;right:0;height:700px;background:#fff}",
    TOGGLE_HEADER + TARGETS,
    TOGGLE_JS,
)
STICKY_VISIBLE_PAGE = _page("header{position:sticky;top:0;background:#fff}nav ul{display:flex;gap:8px}", f'<header><nav><ul>{LINKS}</ul></nav></header>{TARGETS}')


def test_links_of_a_closed_menu_that_still_take_focus_are_reported(tmp_path: Path) -> None:
    probe = _probe(OFFSCREEN_FOCUS_PAGE, tmp_path)

    assert probe is not None and probe.closed_focus_links == 3
    assert any("keyboard (Tab) focus" in finding for finding in find_refinable_browser_defects(_result(probe)))
    assert any("keyboard (Tab) focus" in finding for finding in find_menu_floor_defects(_result(probe)))


def test_a_skip_link_shown_on_focus_is_not_reported(tmp_path: Path) -> None:
    probe = _probe(SKIP_LINK_PAGE, tmp_path)

    assert probe is not None and probe.opened is True and probe.closed_focus_links == 0


def test_a_menu_that_keeps_covering_the_tapped_target_is_reported(tmp_path: Path) -> None:
    probe = _probe(COVERING_MENU_PAGE, tmp_path)

    assert probe is not None and probe.covered_heading == "Target a"
    assert any("covers the target heading" in finding for finding in find_menu_floor_defects(_result(probe)))


def test_an_always_visible_sticky_nav_is_not_reported_as_covering(tmp_path: Path) -> None:
    probe = _probe(STICKY_VISIBLE_PAGE, tmp_path)

    assert probe is None or (probe.covered_heading is None and probe.closed_focus_links == 0)


def test_three_sections_without_navigation_are_reported(tmp_path: Path) -> None:
    probe = _probe(_long_page(count=3), tmp_path)

    assert probe is not None and probe.nav_missing is True and probe.sections == 3


@pytest.mark.parametrize(("width", "overflows"), [(350, True), (280, False)], ids=["wider-than-320", "fits"])
def test_overflow_at_320px_is_measured_on_the_mobile_viewport(tmp_path: Path, width: int, overflows: bool) -> None:
    config = BrowserConfig(enabled=True, viewports=[BrowserViewport(name="mobile", width=390, height=844)])
    result = BrowserEvaluator(config).evaluate(html=_page("", f'<div class="wide" style="width:{width}px">x</div>'), output_dir=tmp_path, iteration=1)

    findings = find_overflow_defects(result)
    assert bool(findings) is overflows
    assert not overflows or ("320px" in findings[0] and "div.wide" in findings[0])


def _tall_sections(count: int) -> str:
    return "".join(f'<section><h2>S{i}</h2><div style="height:1300px"></div></section>' for i in range(count))


@pytest.mark.parametrize(
    "body",
    [
        f'<main><section><h2>Brand</h2></section>{_tall_sections(2)}</main>',
        f'<main><section><h1>Brand</h1></section>{_tall_sections(2)}</main><footer><h2>Contact</h2></footer>',
        f'<header><a href="#s1">Work</a><a href="#s2">Contact</a></header><main><section><h1>Brand</h1></section>{_tall_sections(3)}</main>',
    ],
    ids=["h2-hero", "footer-h2", "two-header-links"],
)
def test_at_three_sections_the_hero_footer_and_two_header_links_are_allowed_for(tmp_path: Path, body: str) -> None:
    probe = _probe(_page("", body), tmp_path)

    assert probe is None or probe.nav_missing is False


def test_a_footer_nav_waiting_to_be_revealed_is_not_reported_for_focus(tmp_path: Path) -> None:
    page = _page(
        ".nav-links{display:none}.nav-links.open{display:block}.reveal{opacity:0;transition:opacity .6s}.reveal.in{opacity:1}",
        f'{TOGGLE_HEADER}{TARGETS}<footer class="reveal"><nav class="footer-nav"><ul>{LINKS}</ul></nav></footer>',
        TOGGLE_JS + "const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting)e.target.classList.add('in')}));io.observe(document.querySelector('.reveal'));",
    )
    probe = _probe(page, tmp_path)

    assert probe is not None and probe.closed is True and probe.closed_focus_links == 0


@pytest.mark.parametrize(
    "close",
    [
        "setTimeout(()=>m.classList.remove('open'),800)",
        "m.style.transition='opacity 2.5s';m.style.opacity=0",
    ],
    ids=["timer", "slow-fade"],
)
def test_a_menu_that_closes_late_after_a_tap_is_not_reported_as_covering(tmp_path: Path, close: str) -> None:
    script = TOGGLE_JS + "m.querySelectorAll('a').forEach(a=>a.addEventListener('click',()=>{" + close + "}));"
    probe = _probe(COVERING_MENU_PAGE.replace(TOGGLE_JS, script), tmp_path)

    assert probe is not None and probe.opened is True and probe.covered_heading is None


def _named_page(button: str, extra: str = "") -> str:
    return _page(".nav-links{display:none}.nav-links.open{display:block}", f'<header><a class="logo" href="#top">Brand</a>{button}<nav><ul class="nav-links">{LINKS}</ul></nav></header>{extra}', "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links');b.addEventListener('click',()=>{m.classList.toggle('open')});")


ICON = '<svg width="20" height="20"><rect width="20" height="2"/></svg>'


def test_a_menu_button_without_an_accessible_name_is_reported(tmp_path: Path) -> None:
    probe = _probe(_named_page(f'<button class="nav-toggle toggle">{ICON}</button>'), tmp_path)

    assert probe is not None and probe.toggle_unnamed is True
    assert any("no accessible name" in finding for finding in find_menu_floor_defects(_result(probe)))
    assert any("no accessible name" in finding for finding in find_refinable_browser_defects(_result(probe)))


@pytest.mark.parametrize(
    "button",
    [
        f'<button class="nav-toggle toggle" aria-label="Menu">{ICON}</button>',
        f'<button class="nav-toggle toggle" title="Menu">{ICON}</button>',
        f'<button class="nav-toggle toggle" aria-labelledby="name">{ICON}</button><span id="name" hidden>Menu</span>',
        '<button class="nav-toggle toggle"><svg width="20" height="20"><title>Menu</title><rect width="20" height="2"/></svg></button>',
        '<button class="nav-toggle toggle"><img alt="Menu" width="20" height="20"></button>',
    ],
    ids=["aria-label", "title", "labelledby", "svg-title", "img-alt"],
)
def test_a_named_menu_button_is_not_reported(tmp_path: Path, button: str) -> None:
    probe = _probe(_named_page(button), tmp_path)

    assert probe is not None and probe.opened is True and probe.toggle_unnamed is False


@pytest.mark.parametrize("menu_css", [".menu{display:none}.menu.open{display:block}", ".menu{display:none}.menu.open{display:block;position:absolute;top:100%;background:#fff}header{position:relative}"], ids=["in-flow", "overlay"])
def test_a_menu_that_repeats_the_links_already_on_screen_is_reported(tmp_path: Path, menu_css: str) -> None:
    page = _page(
        menu_css,
        f'<header><nav><ul>{LINKS}</ul></nav><button class="nav-toggle toggle" aria-label="Menu" aria-controls="menu">&#9776;</button><div id="menu" class="menu"><ul>{LINKS}</ul></div></header>',
        "document.querySelector('.nav-toggle').addEventListener('click',()=>document.getElementById('menu').classList.toggle('open'));",
    )
    probe = _probe(page, tmp_path)

    assert probe is not None and probe.duplicate_links == 3
    assert any("already on screen" in finding for finding in find_menu_floor_defects(_result(probe)))


def test_visible_links_beside_an_unnamed_button_are_still_checked(tmp_path: Path) -> None:
    page = ALWAYS_VISIBLE_PAGE.replace(' aria-label="Menu"', ' aria-controls="menu"').replace("&#9776;", ICON).replace("<nav><ul>", '<nav><ul id="menu">')
    probe = _probe(page, tmp_path)

    assert probe is not None and probe.toggle_unnamed is True and probe.duplicate_links == 0


def test_a_menu_beside_one_visible_link_is_not_reported_as_repeating(tmp_path: Path) -> None:
    probe = _probe(_named_page('<a href="#c">Contact</a><button class="nav-toggle toggle" aria-label="Menu">&#9776;</button>'), tmp_path)

    assert probe is not None and probe.opened is True and probe.duplicate_links == 0


def _sticky_target_page(css: str) -> str:
    return _page(
        ".nav-links{display:none}.nav-links.open{display:block}header{position:sticky;top:0;background:#fff;height:80px;box-sizing:border-box}h2{margin:0;font-size:32px;line-height:40px}" + css,
        f'{TOGGLE_HEADER}<div style="height:300px"></div><section id="a"><h2>Target a</h2></section><section id="b"><h2>B</h2></section><section id="c"><h2>C</h2></section><div style="height:2000px"></div>',
        TOGGLE_JS + "m.querySelectorAll('a').forEach(a=>a.addEventListener('click',()=>m.classList.remove('open')));",
    )


@pytest.mark.parametrize("css", ["", "html{scroll-behavior:smooth}"], ids=["instant", "smooth"])
def test_a_pinned_header_covering_the_tapped_heading_is_reported(tmp_path: Path, css: str) -> None:
    probe = _probe(_sticky_target_page(css), tmp_path)

    assert probe is not None and probe.covered_heading is None and probe.header_covered_heading == "Target a"
    assert any("pinned header covers" in finding for finding in find_menu_floor_defects(_result(probe)))


@pytest.mark.parametrize("css", ["html{scroll-padding-top:80px}", "section{padding-top:70px}", "header{position:static}"], ids=["scroll-padding", "quarter-covered", "static"])
def test_a_tapped_heading_left_readable_is_not_reported(tmp_path: Path, css: str) -> None:
    probe = _probe(_sticky_target_page(css), tmp_path)

    assert probe is not None and probe.opened is True and probe.header_covered_heading is None


def test_an_icon_marked_inside_a_named_button_is_not_reported_unnamed(tmp_path: Path) -> None:
    button = '<button aria-label="Menu" class="p-2"><span class="hamburger" style="display:block;width:20px;height:14px"></span></button>'
    script = "document.querySelector('.p-2').addEventListener('click',()=>document.querySelector('.nav-links').classList.toggle('open'));"
    probe = _probe(_page(".nav-links{display:none}.nav-links.open{display:block}", f'<header>{button}<nav><ul class="nav-links">{LINKS}</ul></nav></header>', script), tmp_path)

    assert probe is not None and "hamburger" in probe.toggle and probe.opened is True and probe.toggle_unnamed is False


def test_a_visually_hidden_heading_under_a_pinned_header_is_not_reported(tmp_path: Path) -> None:
    css = ".sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap}"
    page = _sticky_target_page(css).replace("<h2>Target a</h2>", '<h2 class="sr-only">Target a</h2><div style="height:90px"></div><p>Visible</p>')
    probe = _probe(page, tmp_path)

    assert probe is not None and probe.opened is True and probe.header_covered_heading is None


def test_an_unnamed_theme_button_beside_visible_links_is_not_taken_for_the_menu(tmp_path: Path) -> None:
    page = ALWAYS_VISIBLE_PAGE.replace('<button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button>', f'<button id="mode">{ICON}</button>')
    probe = _probe(page, tmp_path)

    assert probe is None or probe.toggle_unnamed is False


def _ordered_page(header: str, on_open: str = "") -> str:
    return _page(
        ".nav-links{display:none}.nav-links.open{display:block}",
        f'<header>{header}</header><main><a href="#a">One</a> <a href="#b">Two</a> <a href="#c">Three</a> <a href="#d">Four</a></main>',
        "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links');b.addEventListener('click',()=>{const o=m.classList.toggle('open');b.setAttribute('aria-expanded',String(o));" + on_open + "});",
    )


TOGGLE = '<button class="nav-toggle toggle" aria-label="Menu" aria-expanded="false">&#9776;</button>'
MENU = f'<nav><ul class="nav-links">{LINKS}</ul></nav>'


def test_a_menu_placed_before_its_toggle_is_skipped_by_tab(tmp_path: Path) -> None:
    probe = _probe(_ordered_page(MENU + TOGGLE), tmp_path)

    assert probe is not None
    assert (probe.opened, probe.closed, probe.keyboard_opened, probe.tab_skips_menu) == (True, True, True, True)


@pytest.mark.parametrize(
    ("header", "on_open"),
    [(TOGGLE + MENU, ""), (MENU + TOGGLE, "if(o)m.querySelector('a').focus()"), (TOGGLE + '<a href="#cta">Start</a>' + MENU, "")],
    ids=["toggle-first", "focus-moved", "cta-between"],
)
def test_a_menu_reachable_after_opening_is_not_reported_as_skipped(tmp_path: Path, header: str, on_open: str) -> None:
    probe = _probe(_ordered_page(header, on_open), tmp_path)

    assert probe is not None
    assert (probe.keyboard_opened, probe.tab_skips_menu) == (True, False)


def test_menuitem_links_left_out_of_the_tab_order_are_not_reported_as_skipped(tmp_path: Path) -> None:
    menu = MENU.replace("<a ", '<a role="menuitem" tabindex="-1" ')
    probe = _probe(_ordered_page(menu + TOGGLE), tmp_path)

    assert probe is not None
    assert (probe.keyboard_opened, probe.tab_skips_menu) == (True, False)


def test_a_menu_that_tab_closes_is_reopened_for_the_covered_heading_tap(tmp_path: Path) -> None:
    page = _page(
        ".nav-links{display:none}.nav-links.open{display:block}header{position:sticky;top:0;background:#fff;height:80px;box-sizing:border-box}h2{margin:0;font-size:32px;line-height:40px}",
        f'<header>{MENU}{TOGGLE}</header><a href="#c">More</a><div style="height:300px"></div><section id="a"><h2>Target a</h2></section><section id="b"><h2>B</h2></section><section id="c"><h2>C</h2></section><div style="height:2000px"></div>',
        "const b=document.querySelector('.nav-toggle'),m=document.querySelector('.nav-links'),h=document.querySelector('header');const set=o=>{m.classList.toggle('open',o);b.setAttribute('aria-expanded',String(o))};b.addEventListener('click',()=>set(!m.classList.contains('open')));h.addEventListener('focusout',e=>{if(!h.contains(e.relatedTarget))set(false)});m.querySelectorAll('a').forEach(a=>a.addEventListener('click',()=>set(false)));",
    )

    probe = _probe(page, tmp_path)

    assert probe is not None
    assert (probe.tab_skips_menu, probe.header_covered_heading) == (True, "Target a")


def test_a_menu_that_covers_its_toggle_without_a_close_control_is_a_floor_finding() -> None:
    stuck = MobileMenuProbe(toggle="button.nav-toggle", width=390, opened=True, closed=False, reason="the toggle is covered by the open menu and the menu has no close control")

    findings = find_menu_floor_defects(_result(stuck))

    assert len(findings) == 1 and "again does not hide" in findings[0]
    assert findings == find_refinable_browser_defects(_result(stuck))
    assert find_menu_floor_defects(_result(stuck.model_copy(update={"closed": None}))) == []


OPEN_ON_LOAD_SCRIPT = "const b=document.querySelector('.nav-toggle'),m=document.querySelector('nav');let n=0;b.addEventListener('click',()=>{n++;b.setAttribute('aria-expanded',String(n%2===1));m.style.display=n%2===0?'none':'block'});"


@pytest.mark.parametrize("script", [OPEN_ON_LOAD_SCRIPT, OPEN_ON_LOAD_SCRIPT.replace("n%2===0?", "n%2===1?")], ids=["second-tap-hides", "first-tap-hides"])
def test_a_menu_already_open_on_load_is_reported(tmp_path: Path, script: str) -> None:
    probe = _probe(_page("", HEADER, script), tmp_path)

    assert probe is not None and probe.open_on_load is True
    assert any("already open" in finding for finding in find_menu_floor_defects(_result(probe)))


def test_visible_links_beside_a_theme_button_are_not_an_open_menu(tmp_path: Path) -> None:
    page = _page("", HEADER, "document.querySelector('.nav-toggle').addEventListener('click',()=>document.body.classList.toggle('dark'));")

    assert _probe(page, tmp_path) is None


HIDDEN_ICON_CSS = ".toggle{color:#fff;background:#fff;border:0}"


def test_a_toggle_in_the_colour_of_its_background_is_reported(tmp_path: Path) -> None:
    probe = _probe(WORKING_PAGE.replace("</style>", HIDDEN_ICON_CSS + "</style>"), tmp_path)

    assert probe is not None and probe.toggle_invisible is True
    assert any("cannot be seen" in finding for finding in find_menu_floor_defects(_result(probe)))


@pytest.mark.parametrize("css", [".toggle{background:none;border:0}", ".toggle{color:#000;background:#fff;border:1px solid #000}", ".toggle{color:#fff;background:#036;border:0}"], ids=["plain", "bordered", "filled"])
def test_a_visible_toggle_icon_is_not_reported(tmp_path: Path, css: str) -> None:
    probe = _probe(WORKING_PAGE.replace("</style>", css + "</style>"), tmp_path)

    assert probe is not None and probe.toggle_invisible is False and probe.open_on_load is False


BAR = '<span class="{name}" style="display:block;width:24px;height:2px;margin:5px 0;background:{color}"></span>'
ICON_TOGGLES = {
    "button": '<button class="icon-btn" aria-label="Menu" onclick="document.getElementById(\'m\').classList.toggle(\'open\')">{bars}</button>',
    "bare": '<div class="hamburger" onclick="document.getElementById(\'m\').classList.toggle(\'open\')">{bars}</div>',
}


@pytest.mark.parametrize("shell", ICON_TOGGLES)
@pytest.mark.parametrize("name", ["hamburger", "hamburger-line"])
@pytest.mark.parametrize(("color", "invisible"), [("#111", False), ("#fff", True)])
def test_an_icon_made_of_bars_is_judged_with_its_surroundings(tmp_path: Path, shell: str, name: str, color: str, invisible: bool) -> None:
    bars = BAR.format(name=name, color=color) * (1 if name == "hamburger" else 3)
    toggle = ICON_TOGGLES[shell].format(bars=bars)
    css = "header{background:#fff;padding:16px}.icon-btn{background:none;border:0}.hamburger{cursor:pointer;width:24px}#m{display:none}#m.open{display:block}"
    probe = _probe(_page(css, f'<header>{toggle}<nav id="m"><ul>{LINKS}</ul></nav></header><main><h1>Brand</h1></main>'), tmp_path)

    assert probe is not None and probe.opened is True
    assert probe.toggle_invisible is invisible


HIDE_NAV = "const n=document.getElementById('n');n.hidden=!n.hidden"
SEARCH = "const q=document.getElementById('q');q.hidden=!q.hidden;" + HIDE_NAV
NOTICE = "const p=document.getElementById('p');p.hidden=!p.hidden"


def _button_page(attributes: str, action: str, label: str = "", before: str = "", css: str = "") -> str:
    return _page(css, f'<header><button {attributes} onclick="{action}">{label}</button>{before}<nav id="n"><ul>{LINKS}</ul></nav></header><main><h1>Brand</h1></main>')


@pytest.mark.parametrize("html", [
    _button_page('class="icon-btn" aria-label="검색"', SEARCH, "Q", '<input id="q" hidden>'),
    _button_page('class="icon-btn" aria-label="검색" aria-expanded="false" aria-controls="q"', SEARCH, "Q", '<input id="q" hidden>'),
    _button_page('class="nav-btn" aria-label="문의하기"', HIDE_NAV, "?"),
    _button_page('class="navbar-icon" aria-label="Filter"', HIDE_NAV, "?"),
    _button_page('aria-expanded="false"', NOTICE, "공지", '<div id="p" hidden style="height:900px">notice</div>'),
    _button_page('aria-expanded="false"', NOTICE, "", '<div id="p" hidden style="height:900px">notice</div>'),
], ids=["search", "search-controls-input", "contact", "filter", "notice", "nameless-panel"])
def test_a_button_that_is_not_the_menu_is_not_an_open_menu(tmp_path: Path, html: str) -> None:
    probe = _probe(html, tmp_path)

    assert probe is None or probe.open_on_load is False
    assert find_menu_floor_defects(_result(probe)) == [] or probe.toggle_unnamed


SLIDE = "document.getElementById('n').classList.toggle('away')"


@pytest.mark.parametrize("html", [
    _button_page('class="icon-btn" aria-label="메뉴"', HIDE_NAV, "="),
    _button_page('class="nav-btn" aria-label="열기"', HIDE_NAV, "="),
    _button_page('class="nav-btn"', HIDE_NAV, "="),
    _button_page('class="btn" aria-label="열기" aria-controls="n"', HIDE_NAV, "="),
    _button_page('class="hamburger" aria-label="메뉴"', SLIDE, "", css=".away{transform:translateX(-400px)}"),
    _button_page('class="hamburger" aria-label="메뉴"', SLIDE, "", css=".away{transform:translateY(-300%)}"),
    _button_page('class="hamburger" aria-label="메뉴"', SLIDE, "", css=".away{position:absolute;top:860px}"),
], ids=["named", "generic-name", "class-only", "controls-nav", "slides-left", "slides-up", "drops-below-the-screen"])
def test_a_menu_button_that_hides_the_open_nav_is_reported(tmp_path: Path, html: str) -> None:
    probe = _probe(html, tmp_path)

    assert probe is not None and probe.open_on_load is True


COVER_JS = TOGGLE_JS.replace("'.nav-links'", "'header nav'")
COVER_CSS = "header nav{display:none;position:absolute;top:100%;left:0;right:0;background:#fff}header nav.open{display:block}header{position:relative}main{position:relative;z-index:5}.hero{height:600px;background:#123}"
COVERED_MENU_PAGE = _page(COVER_CSS, HEADER + '<main><div class="hero"></div></main>', COVER_JS)
UNCOVERED_MENU_PAGE = _page(COVER_CSS + "header{z-index:10}", HEADER + '<main><div class="hero"></div></main>', COVER_JS)
SCROLL_MENU_PAGE = _page(
    COVER_CSS + "header{z-index:10}header nav{max-height:150px;overflow-y:auto}li a{display:block;height:30px}",
    HEADER.replace(LINKS, TOC) + '<main><div class="hero"></div></main>',
    COVER_JS,
)
LEAVING_COVER_PAGE = _page(
    OPEN_CSS + "#c{position:fixed;top:60px;left:0;right:0;height:400px;background:#123;display:none}",
    HEADER + '<div id="c"></div>',
    COVER_JS + "const c=document.getElementById('c');b.addEventListener('click',()=>{c.style.display='block';setTimeout(()=>c.style.display='none',1200)});",
)


STICKY_CTA_MENU_PAGE = _page(
    "header nav{display:none;position:fixed;top:80px;left:0;right:0;bottom:0;overflow-y:auto;background:#fff}header nav.open{display:block}li a{display:block;height:40px}.cta{position:sticky;bottom:0;height:60px;background:#123}",
    HEADER.replace(f"<ul>{LINKS}</ul>", "<ul>" + "".join(f'<li><a href="#s{i}">Section {i}</a></li>' for i in range(20)) + '</ul><div class="cta">Call</div>'),
    COVER_JS,
)
CALL_BAR_MENU_PAGE = _page(
    "header{display:block}header nav{display:none}header nav.open{display:block}li a{display:block;height:56px}.bar{position:fixed;left:0;right:0;bottom:0;height:80px;background:#123}",
    HEADER.replace(LINKS, "".join(f'<li><a href="#s{i}">Section {i}</a></li>' for i in range(14))) + '<main style="height:1500px"></main><div class="bar"></div>',
    COVER_JS,
)


@pytest.mark.parametrize("page", [STICKY_CTA_MENU_PAGE, CALL_BAR_MENU_PAGE], ids=["sticky-cta", "call-bar"])
def test_menu_links_that_scroll_clear_of_a_bar_are_not_covered(tmp_path: Path, page: str) -> None:
    probe = _probe(page, tmp_path)

    assert probe is not None and probe.opened
    assert probe.covered_links == 0


def test_menu_links_drawn_under_the_page_content_are_counted(tmp_path: Path) -> None:
    probe = _probe(COVERED_MENU_PAGE, tmp_path)

    assert probe is not None and probe.opened
    assert (probe.covered_links, probe.covered_link_text) == (3, "About us")
    assert any("covered" in finding for finding in find_menu_floor_defects(_result(probe)))


@pytest.mark.parametrize("page", [UNCOVERED_MENU_PAGE, SCROLL_MENU_PAGE, LEAVING_COVER_PAGE], ids=["above-hero", "scrollable", "animating"])
def test_menu_links_that_can_be_reached_are_not_counted_as_covered(tmp_path: Path, page: str) -> None:
    probe = _probe(page, tmp_path)

    assert probe is not None and probe.opened
    assert probe.covered_links == 0


def test_an_aria_mismatch_reaches_the_refiner_but_not_the_floor():
    menu = MobileMenuProbe(toggle="button#m", width=390, opened=True, aria_mismatch=True)
    result = BrowserEvaluationResult(enabled=True, mobile_menu=menu)
    findings = find_refinable_browser_defects(result)

    assert len(findings) == 1 and findings[0].startswith(MOBILE_MENU_PREFIX) and "`button#m`" in findings[0] and "390px" in findings[0]
    assert find_menu_floor_defects(result) == []
    assert find_refinable_browser_defects(BrowserEvaluationResult(enabled=True, mobile_menu=menu.model_copy(update={"aria_mismatch": False}))) == []

    unnamed = find_refinable_browser_defects(BrowserEvaluationResult(enabled=True, mobile_menu=menu.model_copy(update={"toggle_unnamed": True})))
    assert len({defect_key(finding) for finding in unnamed}) == 2
    wider = find_refinable_browser_defects(BrowserEvaluationResult(enabled=True, mobile_menu=menu.model_copy(update={"width": 320})))
    other = find_refinable_browser_defects(BrowserEvaluationResult(enabled=True, mobile_menu=menu.model_copy(update={"toggle": "button#other"})))
    assert defect_key(wider[0]) == defect_key(findings[0]) != defect_key(other[0])


def test_an_invisible_and_an_unnamed_menu_button_are_separate_defects():
    def keys(**fields):
        menu = MobileMenuProbe(**{"toggle": "button#m", "width": 390, "opened": True, **fields})
        return [defect_key(finding) for finding in find_menu_floor_defects(BrowserEvaluationResult(enabled=True, mobile_menu=menu))]

    invisible, unnamed = keys(toggle_invisible=True), keys(toggle_unnamed=True)

    assert len(invisible) == len(unnamed) == 1 and invisible != unnamed
    assert keys(toggle_invisible=True, toggle_unnamed=True) == invisible + unnamed
    assert keys(toggle_invisible=True, width=320) == invisible and keys(toggle_unnamed=True, width=320) == unnamed
    assert keys(toggle_invisible=True, toggle="button#other") != invisible
