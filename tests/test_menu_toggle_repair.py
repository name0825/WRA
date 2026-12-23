import pytest

from wra.generator import menu_toggle_repair
from wra.generator.menu_toggle_repair import reapply_menu_toggle, repair_menu_toggle

pytest.importorskip("playwright.sync_api")

_LINKS = '<a href="#a">A</a><a href="#b">B</a><a href="#c">C</a>'

_PAGE = """<!DOCTYPE html><html lang="{lang}"><head><style>
body {{ margin: 0; }}
header {{ padding: 16px; }}
section {{ height: 900px; }}
#t {{ display: none; }}
#m {{ display: none; }}
@media (max-width: 767px) {{
  #t {{ display: inline-block; }}
  {nav}
  {menu}
}}
</style></head><body>
<header><a href="#top">Home</a><nav class="wide"><div>{links}</div></nav><button id="t" {label}><svg width="20" height="20"></svg></button>
<div id="m" {attrs}>{links}</div></header>
<section id="a">a</section><section id="b">b</section><section id="c">c</section>
<script>
document.getElementById('t').addEventListener('click', function () {{
  {script}
}});
</script></body></html>"""

_TOGGLE_CLASS = "document.getElementById('m').classList.toggle('open');"
_WORKING = "#m { position: fixed; top: 60px; left: 0; right: 0; } #m.open { display: block; }"
_TRANSLATED = "#m { display: block; position: fixed; top: 60px; left: 0; width: 100%; translate: 100%; } #m.open { transform: translateX(0); }"
_BELOW = "#m { display: flex; position: absolute; top: 100%; left: 0; width: 100%; }"


def _page(menu=_WORKING, nav=".wide { display: none; }", label='aria-label="menu"', script=_TOGGLE_CLASS, lang="ko", attrs=""):
    return _PAGE.format(menu=menu, nav=nav, label=label, script=script, lang=lang, attrs=attrs, links=_LINKS)


def _links_on_screen(html, selector, width=390, taps=0):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 844})
        page.set_content(html)
        for _ in range(taps):
            page.click("#t")
        count = page.evaluate("(s) => [...document.querySelectorAll(s + ' a')].filter(a => { const r = a.getBoundingClientRect(); return a.checkVisibility({checkVisibilityCSS: true}) && r.top < innerHeight && r.left < innerWidth; }).length", selector)
        browser.close()
    return count


@pytest.mark.parametrize("menu", [_TRANSLATED, _BELOW, "#m { display: block; }"], ids=["translate", "below", "always_shown"])
def test_menu_that_does_not_open_is_repaired(menu):
    repaired, repairs = repair_menu_toggle(_page(menu))

    assert repairs == ["made the menu toggle open and close #m"]
    assert [_links_on_screen(repaired, "#m", taps=taps) for taps in (0, 1, 2)] == [0, 3, 0]
    assert _links_on_screen(repaired, ".wide", width=1280) == 3
    assert repair_menu_toggle(repaired) == (repaired, [])


@pytest.mark.parametrize(
    ("attrs", "script"),
    [
        ('data-state="closed"', "const m = document.getElementById('m'); m.dataset.state = m.dataset.state === 'open' ? 'closed' : 'open';"),
        ('class="shut"', "document.getElementById('m').classList.toggle('shut');"),
    ],
    ids=["attribute", "removed_class"],
)
def test_open_state_is_read_from_what_the_tap_changes(attrs, script):
    repaired, repairs = repair_menu_toggle(_page(_TRANSLATED, attrs=attrs, script=script))

    assert repairs
    assert [_links_on_screen(repaired, "#m", taps=taps) for taps in (0, 1, 2)] == [0, 3, 0]


def test_links_repeated_next_to_the_toggle_are_hidden_up_to_its_breakpoint():
    repaired, repairs = repair_menu_toggle(_page(nav=""))

    assert len(repairs) == 1
    assert "max-width: 767.98px" in repaired
    assert _links_on_screen(repaired, ".wide", width=767) == 0
    assert _links_on_screen(repaired, ".wide", width=768) == 3
    assert _links_on_screen(repaired, "#m", taps=1) == 3
    assert repair_menu_toggle(repaired) == (repaired, [])


def test_visible_links_the_menu_lacks_are_kept():
    html = _page(nav="").replace("<div><a", '<div><a href="#d">D</a><a', 1)
    assert repair_menu_toggle(html) == (html, [])


@pytest.mark.parametrize(("lang", "name"), [("ko", "메뉴"), ("en", "Menu")])
def test_unnamed_toggle_gets_a_label_and_nothing_else_changes(lang, name):
    html = _page(label='class="x"', lang=lang).replace("<header>", "<!-- <button> --><header>")

    repaired, repairs = repair_menu_toggle(html)

    assert repairs == [f'named the menu toggle "{name}"']
    assert repaired == html.replace('<button id="t"', f'<button aria-label="{name}" id="t"')
    assert repair_menu_toggle(repaired) == (repaired, [])


def test_working_menu_is_left_byte_identical():
    html = _page()
    assert repair_menu_toggle(html) == (html, [])


def test_toggle_whose_menu_never_reacts_is_left_byte_identical():
    html = _page(_TRANSLATED, script="")
    assert repair_menu_toggle(html) == (html, [])


def test_one_failing_repair_does_not_stop_the_others(monkeypatch):
    monkeypatch.setattr(menu_toggle_repair, "_menu_works", lambda *args: False)

    repaired, repairs = repair_menu_toggle(_page(_TRANSLATED, label='aria-controls="m"'))

    assert repairs == ['named the menu toggle "메뉴"']
    assert "data-wra-repair" not in repaired


def test_reapply_replaces_its_own_rules_and_keeps_them_when_it_cannot_run(monkeypatch):
    repaired, _ = repair_menu_toggle(_page(_TRANSLATED))
    stale = repaired.replace("translate: none !important", "color: red")

    reapplied, repairs = reapply_menu_toggle(stale)

    assert repairs and reapplied == repaired
    monkeypatch.setattr(menu_toggle_repair, "launch_guarded", lambda playwright: (_ for _ in ()).throw(RuntimeError("no browser")))
    assert reapply_menu_toggle(stale) == (stale, [])


@pytest.mark.parametrize("style", ["position: fixed; bottom: 0;", ""], ids=["bottom_tab_bar", "toc"])
def test_nav_away_from_the_toggle_is_not_taken_for_a_copy(style):
    html = _page().replace("</header>", f'</header><nav style="{style}">{_LINKS}</nav>')

    assert repair_menu_toggle(html) == (html, [])


def test_reapply_keeps_right_rules_where_they_are():
    repaired, _ = repair_menu_toggle(_page(_TRANSLATED))
    later = repaired.replace("</head>", "<style>p { margin: 0; }</style></head>")

    assert reapply_menu_toggle(later) == (later, [])


def test_toggle_shown_at_every_width_keeps_the_menu_on_wide_screens():
    html = _page("#m { display: block; }").replace("#t { display: none; }", "")

    assert repair_menu_toggle(html) == (html, [])


def test_reapply_keeps_the_old_rules_when_a_step_raises(monkeypatch):
    repaired, _ = repair_menu_toggle(_page(_TRANSLATED))

    def fail(*args):
        raise RuntimeError("step")

    monkeypatch.setattr(menu_toggle_repair, "_menu_works", fail)

    assert reapply_menu_toggle(repaired) == (repaired, [])


def test_unnamed_button_that_is_not_the_menu_toggle_is_not_named():
    html = _page(nav="", script="", label='aria-label="x"').replace("#t { display: inline-block; }", "")
    html = html.replace("</button>", '</button><button id="mode"><svg width="20" height="20"></svg></button>', 1)
    html = html.replace("</script>", "document.getElementById('mode').onclick = () => document.querySelector('.wide').classList.toggle('night');\n</script>")

    assert repair_menu_toggle(html) == (html, [])


def test_name_goes_on_the_button_around_the_picked_icon():
    html = _page(label='class="x"').replace('<svg width="20" height="20"></svg>', '<i class="hamburger" style="display: inline-block; width: 20px; height: 20px"></i>')

    repaired, repairs = repair_menu_toggle(html)

    assert repairs == ['named the menu toggle "메뉴"']
    assert repaired == html.replace('<button id="t"', '<button aria-label="메뉴" id="t"')


def test_a_launch_failure_returns_the_input(monkeypatch):
    def fail(playwright):
        raise RuntimeError("no browser")

    monkeypatch.setattr(menu_toggle_repair, "launch_guarded", fail)
    html = _page(_TRANSLATED)

    assert repair_menu_toggle(html) == (html, [])
