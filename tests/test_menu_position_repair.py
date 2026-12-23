import pytest

from wra.core.site_chrome import apply_site_chrome, extract_site_chrome
from wra.generator import menu_position_repair
from wra.generator.menu_position_repair import reapply_menu_position, repair_menu_position

pytest.importorskip("playwright.sync_api")

_PAGE = """<!DOCTYPE html><html><head><style>
body {{ margin: 0; }}
header {{ padding: 16px; {header} }}
nav a {{ display: block; padding: 8px; }}
nav {{ position: absolute; top: 100%; left: 0; right: 0; {closed} }}
body nav.open {{ display: block; }}
</style></head><body>
<header><a href="#top">Home</a><button id="t" aria-expanded="false" aria-controls="m">menu</button>
<nav id="m"><a href="#a">A</a><a href="#b">B</a><a href="#c">C</a></nav></header>
<section id="a">a</section><section id="b">b</section><section id="c">c</section>
<script>
document.getElementById('t').addEventListener('click', function () {{
  this.setAttribute('aria-expanded', document.getElementById('m').classList.toggle('open'));
}});
</script></body></html>"""


def _responsive(breakpoint_width):
    wide = _PAGE.format(header="", closed="")
    narrow = f"@media (max-width: {breakpoint_width}px) {{ #t {{ display: inline-block; }} nav {{ position: absolute; top: 100%; left: 0; right: 0; }} }}"
    return wide.replace("nav { position: absolute; top: 100%; left: 0; right: 0;  }", f"#t {{ display: none; }}\n{narrow}")


def _links_on_screen(html, width, tap=False):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 844})
        page.set_content(html)
        if tap:
            page.click("#t")
        count = page.evaluate("() => [...document.querySelectorAll('nav a')].filter(a => { const r = a.getBoundingClientRect(); return a.checkVisibility() && r.top < innerHeight; }).length")
        browser.close()
    return count


def test_menu_opening_below_the_screen_is_positioned_under_its_header():
    repaired, repairs = repair_menu_position(_PAGE.format(header="", closed="display: none;"))
    assert repairs
    assert 'data-wra-repair="menu-position"' in repaired
    assert ':has([aria-expanded="false"])' not in repaired
    assert repair_menu_position(repaired) == (repaired, [])


def test_menu_hidden_only_by_being_off_screen_gets_a_closed_state():
    repaired, repairs = repair_menu_position(_PAGE.format(header="", closed=""))
    assert repairs
    assert ':has([aria-expanded="false"]) > nav:nth-of-type(1) { display: none; }' in repaired


def test_working_menu_is_left_byte_identical():
    html = _PAGE.format(header="position: relative;", closed="display: none;")
    assert repair_menu_position(html) == (html, [])


@pytest.mark.parametrize("breakpoint_width", [640, 1023])
def test_closed_state_follows_the_toggle_breakpoint(breakpoint_width):
    html = _responsive(breakpoint_width)

    repaired, repairs = repair_menu_position(html)

    assert repairs
    assert f"max-width: {breakpoint_width}.98px" in repaired
    for width in (390, 700, 820, 1280):
        assert _links_on_screen(repaired, width) == (0 if width <= breakpoint_width else 3)


def test_menu_path_without_ids_still_gets_a_closed_state():
    html = _PAGE.format(header="", closed="").replace(' id="m"', "").replace(' aria-controls="m"', "").replace("document.getElementById('m')", "document.querySelector('nav')")

    repaired, repairs = repair_menu_position(html)

    assert repairs
    assert "> nav:nth-of-type(1) { display: none; }" in repaired
    assert _links_on_screen(repaired, 390, tap=True) == 3


def test_swapped_header_still_opens_its_menu_on_screen():
    lead, repairs = repair_menu_position(_PAGE.format(header="", closed="display: none;"))
    assert repairs
    sibling = _PAGE.format(header="", closed="display: none;").replace("<header>", '<header class="own">')

    swapped, _ = apply_site_chrome(sibling, extract_site_chrome(lead), "about.html", lambda candidate: True)
    final, _ = reapply_menu_position(swapped)

    assert _links_on_screen(final, 390, tap=True) == 3


def test_a_repair_that_cannot_run_keeps_the_old_rule(monkeypatch):
    repaired, repairs = repair_menu_position(_PAGE.format(header="", closed="display: none;"))
    assert repairs

    def fail(playwright):
        raise RuntimeError("no browser")

    monkeypatch.setattr(menu_position_repair, "launch_guarded", fail)

    assert reapply_menu_position(repaired) == (repaired, [])


def test_a_repair_that_finds_nothing_drops_the_stale_rule():
    html = _PAGE.format(header="position: relative;", closed="display: none;")
    stale = html.replace("</head>", '<style data-wra-repair="menu-position">\n.gone { position: relative; }\n</style>\n</head>')

    assert reapply_menu_position(stale) == (html, [])


def test_a_menu_closed_by_clipping_gets_only_the_plain_fix():
    html = _PAGE.format(header="", closed="max-height: 0; overflow: hidden;").replace("body nav.open {", "body nav.open { max-height: 400px;")

    repaired, repairs = repair_menu_position(html)

    assert repairs
    assert ':has([aria-expanded="false"])' not in repaired
