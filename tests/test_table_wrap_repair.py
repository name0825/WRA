import importlib.util

import pytest
from playwright.sync_api import sync_playwright

from wra.generator.hangul_wrap import repair_hangul_wrap
from wra.generator.table_wrap_repair import _insert_breaks, repair_wide_tables

pytestmark = pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")

_EMAIL_TABLE = """<table class="people">
<tr><th>Name</th><th>Email</th></tr>
<tr><td>Kim</td><td>very.long.address.for.someone@subdomain.example-company.com</td></tr>
<tr><td>Lee</td><td>another.long.address.for.someone@subdomain.example-company.com</td></tr>
</table>"""


def _page(body: str, style: str = "") -> str:
    return f"""<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body {{ margin: 0; }}
  table {{ border-collapse: collapse; }}
  td, th {{ padding: 8px; border: 1px solid #888; }}
  {style}
</style>
</head>
<body>
<main>
{body}
</main>
</body>
</html>"""


def _wrapped(table: str, overflow: str) -> str:
    return _page(f'<div class="wrap">{table}</div>', f".wrap {{ overflow-x: {overflow}; }}")


def _table_overflow(html: str, width: int) -> int:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800})
        page.set_content(html)
        result = page.evaluate("() => { const t = document.querySelector('table'); return Math.round(t.getBoundingClientRect().width) - t.parentElement.clientWidth; }")
        browser.close()
    return result


def _text_content(html: str) -> str:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 800})
        page.set_content(html)
        result = page.evaluate("() => document.body.textContent")
        browser.close()
    return result


@pytest.mark.parametrize("overflow", ["auto", "hidden"])
def test_email_table_is_repaired_with_wbr_breaks(overflow):
    html = _wrapped(_EMAIL_TABLE.replace("<td>very", '<td><a href="mailto:a@b.co">very').replace("-company.com</td>", "-company.com</a></td>", 1), overflow)
    assert _table_overflow(html, 390) > 1

    repaired, repairs = repair_wide_tables(html)

    assert repaired != html
    assert len(repairs) == 1 and "(wbr breaks)" in repairs[0] and "@390" in repairs[0]
    assert _table_overflow(repaired, 390) <= 1
    assert "@<wbr>subdomain.<wbr>example-company.<wbr>com" in repaired
    assert 'href="mailto:a@b.co"' in repaired
    assert "@media" not in repaired.split("</style>")[1] and "table-wrap" not in repaired
    assert _text_content(repaired) == _text_content(html)


def test_wbr_plus_css_when_segment_is_still_too_wide():
    segment = "x" * 60
    table = f"<table><tr><th>Name</th><th>Email</th></tr><tr><td>Kim</td><td>{segment}@{segment}.com</td></tr></table>"
    html = _wrapped(table, "auto")

    repaired, repairs = repair_wide_tables(html)

    assert len(repairs) == 1 and "(wbr + long-token cells)" in repairs[0]
    assert f"{segment}@<wbr>{segment}.<wbr>com" in repaired
    assert _table_overflow(repaired, 390) <= 1
    assert _text_content(repaired) == _text_content(html)


def test_css_only_when_token_has_no_break_points():
    table = f"<table><tr><th>Name</th><th>Code</th></tr><tr><td>Kim</td><td>{'x' * 80}</td></tr></table>"
    html = _wrapped(table, "auto")

    repaired, repairs = repair_wide_tables(html)

    assert len(repairs) == 1 and "(long-token cells)" in repairs[0]
    assert "<wbr>" not in repaired
    assert _table_overflow(repaired, 390) <= 1


def test_insert_breaks_skips_raw_text_elements():
    html = "<table><tr><td>a@b.com <textarea>c@d.com</textarea> <noscript>e@f.com</noscript></td></tr></table>"

    assert _insert_breaks(html, 0, [0]) == html.replace("a@b.com", "a@<wbr>b.<wbr>com")


def test_insert_breaks_preserves_entities_crlf_and_implicit_cell_end():
    html = "<table>\r\n<tr><td>x&amp;y@z.com\r\n<td>keep@me.com\r\n</table>\r\n"

    assert _insert_breaks(html, 0, [0]) == html.replace("y@z.com", "y@<wbr>z.<wbr>com")
    assert _insert_breaks(html, 0, [1]) == html.replace("keep@me.com", "keep@<wbr>me.<wbr>com")


def test_fitting_table_is_unchanged():
    html = _wrapped("<table><tr><td>Name</td><td>Email</td></tr></table>", "auto")

    assert repair_wide_tables(html) == (html, [])


def test_wrapping_cannot_help_short_word_columns():
    cells = "".join(f"<td>{word}</td>" for word in ["alpha", "bravo", "delta", "gamma", "omega", "sigma", "theta", "kappa"])
    html = _wrapped(f'<table><tr>{cells}</tr></table>', "auto").replace("td, th { padding: 8px;", "td, th { white-space: nowrap; padding: 8px;")

    assert repair_wide_tables(html) == (html, [])


def test_table_in_closed_details_is_unchanged():
    html = _wrapped(f"<details>{_EMAIL_TABLE}</details>", "auto")

    assert repair_wide_tables(html) == (html, [])


def test_table_wide_only_on_desktop_is_unchanged():
    html = _wrapped("<table><tr><td>a@b.co</td><td>Name</td></tr></table>", "auto").replace(".wrap {", "@media (min-width: 900px) { .wrap { width: 60px; } } .wrap {")

    assert repair_wide_tables(html) == (html, [])


def test_a_paragraph_in_a_cell_is_still_repaired_after_the_hangul_wrap_rules():
    table = f"<table><tr><th>설명</th></tr><tr><td><p>한글 {'a' * 64}</p></td></tr></table>"
    html, _ = repair_hangul_wrap(_wrapped(table, "auto"))
    assert _table_overflow(html, 390) > 1

    repaired, repairs = repair_wide_tables(html)

    assert repairs
    assert _table_overflow(repaired, 390) <= 1


_SHORT_TABLE = "<table><tr><th>Name</th><th>Role</th><th>Team</th></tr><tr><td>Kim</td><td>Lead</td><td>Core</td></tr></table>"


def _cell_padding(html: str, width: int) -> str:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800})
        page.set_content(html)
        result = page.evaluate("() => { const t = document.querySelector('table'); return `${Math.round(t.getBoundingClientRect().width)} ${getComputedStyle(t.querySelector('td')).paddingLeft}`; }")
        browser.close()
    return result


def test_a_table_with_a_fixed_min_width_is_repaired():
    html = _wrapped(_SHORT_TABLE, "auto").replace(".wrap {", "table { min-width: 600px; } .wrap {")

    repaired, repairs = repair_wide_tables(html)

    assert len(repairs) == 1 and "(min-width)" in repairs[0]
    assert _table_overflow(repaired, 390) <= 1
    assert "@media (max-width:767px)" in repaired
    assert _cell_padding(repaired, 1280) == _cell_padding(html, 1280)


def test_a_table_with_wide_padding_is_repaired_by_compact_cells():
    html = _wrapped(_SHORT_TABLE, "hidden").replace(".wrap {", "td, th { padding-inline: 60px; } .wrap {")
    assert _table_overflow(html, 390) > 1

    repaired, repairs = repair_wide_tables(html)

    assert len(repairs) == 1 and "(compact)" in repairs[0]
    assert _table_overflow(repaired, 390) <= 1
    assert _cell_padding(repaired, 1280) == _cell_padding(html, 1280)


def test_content_that_cannot_fit_is_unchanged():
    table = "<table><tr>" + "<td style=\"min-width:200px\"><div style=\"width:200px\">a</div></td>" * 4 + "</tr></table>"
    html = _wrapped(table, "auto")

    assert repair_wide_tables(html) == (html, [])


def test_a_repair_that_spills_text_out_of_its_cell_is_rejected():
    cells = f"<td>{'many short words in one line ' * 2}</td>" * 2
    style = ".wrap { overflow-x: auto; } table { table-layout: fixed; width: 100%; min-width: 1000px; } td { white-space: nowrap; }"
    html = _page(f'<div class="wrap"><table><tr>{cells}</tr></table></div>', style)

    assert repair_wide_tables(html) == (html, [])


def test_a_sizing_repair_that_splits_a_word_falls_through_to_compact_cells():
    table = "<table><tr><th>Name</th><th>Role</th><th>Team</th></tr><tr><td>Seoyeon Lee</td><td>Postdoctoral Researcher</td><td>Robotics Laboratory</td></tr></table>"
    style = ".wrap { overflow-x: auto; } table { min-width: 600px; } td, th { padding-inline: 40px; overflow-wrap: anywhere; }"

    repaired, repairs = repair_wide_tables(_page(f'<div class="wrap">{table}</div>', style))

    assert len(repairs) == 1 and "(compact)" in repairs[0]


def test_second_run_is_idempotent():
    repaired, _ = repair_wide_tables(_wrapped(_EMAIL_TABLE, "auto"))

    assert repair_wide_tables(repaired) == (repaired, [])
