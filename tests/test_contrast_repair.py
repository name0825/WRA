import importlib.util
import re

import pytest

from wra.browser.contrast import CONTRAST_CANDIDATES_SCRIPT, contrast_failures, hover_contrast_candidates, measure_hover_contrast
from wra.generator.contrast_repair import repair_low_contrast

pytestmark = pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")


def _page(style: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html>
<head>
<style>
  body {{ margin: 0; font-size: 16px; }}
  {style}
</style>
</head>
<body>
{body}
</body>
</html>"""


def _failures(html: str) -> list:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            found = []
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 800})
                page.set_content(html)
                found.extend(contrast_failures(page.evaluate(CONTRAST_CANDIDATES_SCRIPT)))
            return found
        finally:
            browser.close()


def _button_html() -> str:
    return _page(
        ".btn { display: inline-block; padding: 12px 24px; background: #5b6ee1; color: #ffffff; }",
        '<main><a class="btn" href="#">Start Free Trial</a></main>',
    )


def test_white_text_on_accent_button_darkens_the_button_background():
    html = _button_html()
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 2 and repairs[1] == f"hover {repairs[0]}"
    assert "'Start Free Trial' #ffffff/#5b6ee1 4.41->" in repairs[0]
    assert "(bg #" in repairs[0]
    assert 'data-wra-contrast="1"' in repaired
    assert repaired.count('<style data-wra-repair="contrast">') == 1
    assert "data-wra-i" not in repaired


def test_white_text_on_oklch_accent_button_darkens_the_button_background():
    html = _page(
        ".btn { display: inline-block; padding: 12px 24px; background: oklch(0.65 0.15 270); color: #ffffff; }",
        '<main><a class="btn" href="#">Start Free Trial</a></main>',
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 2 and repairs[1] == f"hover {repairs[0]}"
    assert "(bg #" in repairs[0]


def test_muted_text_on_dark_background_is_lightened():
    html = _page("body { background: #0f172a; } p { color: #64748b; }", "<main><p>Muted caption text</p></main>")
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert "(fg #" in repairs[0]


def test_invisible_text_matching_its_background_is_repaired():
    html = _page(
        ".brand-block { background: #2c1a14; padding: 12px; } .brand { color: #2c1a14; }",
        '<main><div class="brand-block"><span class="brand">Brand Name</span></div></main>',
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 1


def test_large_text_uses_the_lower_threshold():
    html = _page("h1 { font-size: 32px; color: #888888; }", "<main><h1>Big Heading</h1></main>")
    assert _failures(html) == []
    assert repair_low_contrast(html) == (html, [])


def test_text_large_only_on_desktop_is_repaired_to_the_stricter_mobile_threshold():
    html = _page(
        "body { background: #f5f7fa; } h3 { font-size: 26px; font-weight: 600; color: #90a1b9; } @media (max-width: 600px) { h3 { font-size: 20px; } }",
        "<main><h3>Phone</h3></main>",
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 1


def test_passing_page_is_returned_unchanged():
    html = _page("p { color: #111111; }", "<main><p>Readable text</p></main>")
    assert repair_low_contrast(html) == (html, [])


def test_text_on_ancestor_background_with_white_foreground_is_skipped():
    html = _page(
        ".hero { background: #5b6ee1; padding: 20px; } .hero p { color: #ffffff; }",
        '<main><div class="hero"><p>White on an ancestor accent</p></div></main>',
    )
    assert _failures(html)
    assert repair_low_contrast(html) == (html, [])


def test_repeated_failures_share_one_repair_entry_and_only_marked_elements_change():
    html = _page(
        "p { color: #999999; } p.ok { color: #111111; }",
        "<main><p>Price one</p><p>Price two</p><p>Price three</p><p class=\"ok\">Fine text</p></main>",
    )
    repaired, repairs = repair_low_contrast(html)
    assert len(repairs) == 1
    assert repairs[0].endswith("x3")
    assert repaired.count("data-wra-contrast=") == 3 + 1
    assert '<p class="ok">' in repaired
    assert _failures(repaired) == []


def test_repair_is_idempotent():
    repaired, repairs = repair_low_contrast(_button_html())
    assert repairs
    assert repair_low_contrast(repaired) == (repaired, [])


def test_inline_styles_are_overridden():
    html = _page(
        "body { background: #1e293b; }",
        '<main><span style="color: #64748B;">Inline muted</span>'
        '<div style="position: relative; background: #8b5cf6; color: white; display: inline-block; padding: 4px">Inline badge</div></main>',
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 2
    assert "!important" in repaired


def test_rule_does_not_override_hover_styles():
    repaired, _ = repair_low_contrast(_button_html())
    assert '[data-wra-contrast="1"][data-wra-contrast]:not(:where(a,button,[role="button"]):hover)' in repaired


def test_recolouring_a_parent_that_would_break_a_dark_child_is_dropped():
    html = _page(
        ".parent { background: #ffffff; color: #999999; } .dark { background: #111111; padding: 4px; }",
        '<main><div class="parent">Parent text <span class="dark">Child text</span></div></main>',
    )
    before_texts = {failure.text for failure in _failures(html)}
    assert "Parent text" in before_texts
    repaired, repairs = repair_low_contrast(html)
    assert "Child text" not in {failure.text for failure in _failures(repaired)}
    assert (repaired, repairs) == (html, [])


def test_render_exception_returns_input_unchanged(monkeypatch):
    def boom(page, html):
        raise RuntimeError("render failed")

    monkeypatch.setattr("wra.generator.contrast_repair._find_failures", boom)
    html = _button_html()
    assert repair_low_contrast(html) == (html, [])


def test_uppercase_tags_and_gt_inside_attribute_values():
    html = (
        "<!DOCTYPE html><HTML><HEAD><STYLE>body{margin:0}</STYLE></HEAD>"
        '<BODY><MAIN><P DATA-X="a>b" STYLE="color:#999999">Faint text</P></MAIN></BODY></HTML>'
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert len(repairs) == 1
    assert _failures(repaired) == []
    assert '<P data-wra-contrast="1" DATA-X="a>b"' in repaired
    assert repaired.index('<style data-wra-repair="contrast">') < repaired.index("</BODY>")


def test_important_class_colour_is_overridden():
    html = _page(
        "body { background: #222222; } .text-muted { color: #212427 !important; }",
        '<main><p class="text-muted">Copyright notice</p></main>',
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 1


def test_black_text_on_dark_ancestor_background_is_lightened():
    html = _page(
        ".band { background: #003366; padding: 20px; } .band p { color: #000000; }",
        '<main><div class="band"><p>Research Areas</p></div></main>',
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert "(fg #" in repairs[0]


def test_oklch_low_contrast_page_is_repaired():
    html = _page("body { background: oklch(0.208 0.042 265.755); } p { color: oklch(0.554 0.041 257.417); }", "<main><p>Muted caption text</p></main>")
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert len(repairs) == 1
    assert "(fg #" in repairs[0]


@pytest.fixture
def probe_server():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", hits
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("use_asset_root", [False, True])
def test_repair_never_requests_urls_found_in_generated_html(probe_server, tmp_path, use_asset_root):
    base, hits = probe_server
    html = _page(
        ".low { color: #bbb; background: #fff; }",
        f'<script src="{base}/repair-probe.js"></script><img src="{base}/repair-probe.png"><p class="low">hello</p>',
    )

    repaired, repairs = repair_low_contrast(html, tmp_path if use_asset_root else None)

    assert repairs
    assert hits == []


def _hover(html: str):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_content(html)
            return measure_hover_contrast(page)
        finally:
            browser.close()


def _old_repair(html: str) -> str:
    return html.replace("</body>", '<style data-wra-repair="contrast">\n[data-wra-contrast="1"][data-wra-contrast]:not(:hover){color:#595959 !important}\n</style>\n</body>')


def test_a_repaired_button_stays_readable_while_hovered():
    released = _button_html().replace('class="btn"', 'data-wra-contrast="1" class="btn"').replace(
        "</body>", '<style data-wra-repair="contrast">\n[data-wra-contrast="1"][data-wra-contrast]:not(:hover){background-color:#5467df !important}\n</style>\n</body>'
    )
    assert [failure.text for failure in _hover(released).failures] == ["Start Free Trial"]

    for html in (_button_html(), released):
        repaired, repairs = repair_low_contrast(html)
        assert _failures(repaired) == []
        assert _hover(repaired).failures == []
        assert any(entry.startswith("hover ") for entry in repairs)
        assert repair_low_contrast(repaired) == (repaired, [])


@pytest.mark.parametrize(
    "style",
    [
        ".btn { background: #1d4ed8; color: #ffffff; } a:hover { color: #1e40af; }",
        ".btn { background: #ffffff; color: #1f2937; transition: background-color .3s; } .btn:hover { background: #111827; }",
    ],
)
def test_a_hover_style_that_hides_the_label_is_repaired_only_for_hover(style):
    html = _page(".btn { display: inline-block; padding: 12px 24px; } " + style, '<main><a class="btn" href="#">Contact <span>now</span></a></main>')
    assert _failures(html) == []
    assert _hover(html).failures

    repaired, repairs = repair_low_contrast(html)

    assert _hover(repaired).failures == []
    assert _failures(repaired) == []
    assert repairs and all(entry.startswith("hover ") for entry in repairs)
    assert "data-wra-contrast=" not in repaired
    assert repair_low_contrast(repaired) == (repaired, [])


def test_a_gradient_button_is_skipped_and_counted(caplog):
    html = _page(".btn { padding: 12px; background: linear-gradient(#fff, #eee); color: #111; } .btn:hover { color: #fff; }", '<main><a class="btn" href="#">Gradient</a></main>')
    result = _hover(html)
    assert result.failures == [] and result.skipped_unknown_bg == 1

    with caplog.at_level("INFO", logger="wra.generator.contrast_repair"):
        assert repair_low_contrast(html) == (html, [])
    assert "skipped_unknown_bg=1" in caplog.text


def test_a_hover_repair_that_would_break_child_text_is_dropped():
    html = _page(
        ".btn { display: block; padding: 12px; background: #ffffff; color: #111111; } .btn:hover { color: #dddddd; } .tag { background: #111111; padding: 4px; color: #ffffff; } .btn:hover .tag { color: inherit; }",
        '<main><a class="btn" href="#">Parent label <span class="tag">Child tag</span></a></main>',
    )
    assert [failure.text for failure in _hover(html).failures] == ["Parent label"]
    assert repair_low_contrast(html) == (html, [])


def test_old_rules_on_plain_text_no_longer_release_on_hover():
    html = _old_repair(_page("p, span { color: #aaaaaa; }", '<main><p data-wra-contrast="1">Muted paragraph</p><span data-wra-contrast="1">Muted span</span></main>'))
    assert _failures(html) == []
    assert len(_hover(html).failures) == 2

    repaired, repairs = repair_low_contrast(html)

    assert repairs
    assert _hover(repaired).failures == [] and _failures(repaired) == []
    assert "data-wra-contrast-hover" not in repaired
    assert repair_low_contrast(repaired) == (repaired, [])


def test_repaired_plain_text_keeps_its_colour_while_hovered():
    html = _page("p, span { color: #aaaaaa; }", "<main><p>Muted paragraph</p><span>Muted span</span></main>")
    repaired, _ = repair_low_contrast(html)
    assert _hover(repaired).failures == [] and _failures(repaired) == []


def test_repaired_text_on_its_own_hover_background_gets_a_hover_rule():
    html = _page("p { color: #aaaaaa; } p:hover { background: #333333; }", "<main><p>Muted paragraph</p></main>")
    repaired, _ = repair_low_contrast(html)
    assert "data-wra-contrast-hover" in repaired
    assert _hover(repaired).failures == [] and _failures(repaired) == []
    assert repair_low_contrast(repaired) == (repaired, [])


def test_a_repaired_text_stays_readable_while_only_the_card_padding_is_hovered():
    from playwright.sync_api import sync_playwright

    html = _page(".card { background: #ffffff; padding: 60px; } .card:hover { background: #111111; } p { color: #aaaaaa; margin: 0; }", '<main><div class="card"><p>Card text</p></div></main>')
    repaired, repairs = repair_low_contrast(html)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_content(repaired)
            page.mouse.move(10, 10)
            assert page.evaluate("() => document.querySelector('.card').matches(':hover') && !document.querySelector('p').matches(':hover')")
            assert contrast_failures(page.evaluate(CONTRAST_CANDIDATES_SCRIPT)) == []
        finally:
            browser.close()
    assert any(entry.startswith("hover ") for entry in repairs)
    assert _hover(repaired).failures == [] and _failures(repaired) == []
    assert repair_low_contrast(repaired) == (repaired, [])


@pytest.mark.parametrize("reason", ["error", "out of time"])
def test_a_failed_hover_stage_keeps_the_rest_repairs(monkeypatch, reason):
    def boom(page):
        raise RuntimeError("hover failed")

    if reason == "error":
        monkeypatch.setattr("wra.generator.contrast_repair._find_hover_failures", boom)
    else:
        monkeypatch.setattr("wra.generator.contrast_repair._HOVER_STAGE_SECONDS", -1.0)
    repaired, repairs = repair_low_contrast(_button_html())
    assert len(repairs) == 1 and not repairs[0].startswith("hover ")
    assert _failures(repaired) == [] and "data-wra-contrast-hover" not in repaired


def test_a_hover_rule_whose_target_went_unchecked_on_remeasure_is_not_applied(monkeypatch):
    calls = []

    def unchecked_later(page, limit=None):
        calls.append(page)
        return hover_contrast_candidates(page, limit) if len(calls) == 1 else ([], 0, 0, 1)

    monkeypatch.setattr("wra.generator.contrast_repair.hover_contrast_candidates", unchecked_later)
    html = _page("a { color: #111111; } a:hover { color: #eeeeee; }", '<main><a href="#">Contact</a></main>')
    assert repair_low_contrast(html) == (html, [])
    assert len(calls) == 2


def test_one_bad_member_does_not_cost_the_others_their_hover_repair():
    html = _page(
        ".btn { display: block; padding: 12px; background: #ffffff; color: #111111; } .btn:hover { color: #dddddd; } .tag { background: #111111; padding: 4px; color: #ffffff; } .btn:hover .tag { color: inherit; }",
        '<main><a class="btn" href="#">Bad label <span class="tag">Child tag</span></a><a class="btn" href="#">Good label</a></main>',
    )
    repaired, repairs = repair_low_contrast(html)
    assert len(repairs) == 1 and "'Good label'" in repairs[0]
    assert [failure.text for failure in _hover(repaired).failures] == ["Bad label"]
    assert repair_low_contrast(repaired) == (repaired, [])


def test_stale_pin_from_an_earlier_repair_is_released_and_remeasured():
    html = _page(
        "body { background: #ffffff; } .badge { padding: 4px; background: #e6f4f1; color: #1a8a7d; }"
        ' [data-wra-contrast="1"][data-wra-contrast]:not(:hover) { background-color: #188175 !important; }',
        '<main><span data-wra-contrast="1" class="badge">PhD Student</span></main>',
    )
    assert _failures(html)
    repaired, repairs = repair_low_contrast(html)
    assert repairs
    assert _failures(repaired) == []
    assert repair_low_contrast(repaired) == (repaired, [])


def _ratios(html: str) -> list:
    return [round(failure.ratio, 2) for failure in _failures(html)]


def _assert_no_duplicate_markers(html: str) -> None:
    for tag in re.findall(r"<[a-zA-Z][^>]*>", html):
        names = re.findall(r"(data-wra-[\w-]+)\s*=", tag)
        assert len(names) == len(set(names)), tag


def _pin(number: int, declaration: str) -> str:
    return f' [data-wra-contrast="{number}"][data-wra-contrast]:not(:hover) {{ {declaration} !important; }}'


def test_pin_that_starts_failing_after_a_release_is_released_too():
    html = _page(
        "body { background: #ffffff; } .p { background: #e6f4f1; color: #1a8a7d; padding: 8px; }" + _pin(1, "background-color:#188175") + _pin(2, "color:#ffffff"),
        '<main><div class="p" data-wra-contrast="1">Parent<p data-wra-contrast="2">Child</p></div></main>',
    )
    repaired, _ = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert repair_low_contrast(repaired) == (repaired, [])
    _assert_no_duplicate_markers(repaired)


def test_release_that_cannot_be_repaired_keeps_the_earlier_pin():
    html = _page(
        "body { background: #888888; } .p { background: #888888; color: #a0a0a0; }" + _pin(1, "color:#ffffff"),
        '<main><p class="p" data-wra-contrast="1">Child</p></main>',
    )
    repaired, _ = repair_low_contrast(html)
    assert all(ratio >= before for ratio, before in zip(_ratios(repaired) or [21], _ratios(html)))
    assert repair_low_contrast(repaired)[0] == repaired
    _assert_no_duplicate_markers(repaired)


def test_new_marker_replaces_the_old_one_on_the_same_tag():
    html = _page(
        "body { background: #ffffff; } .p { background: #666666; padding: 8px; }" + _pin(1, "color:#000000") + _pin(2, "color:#aaaaaa"),
        '<main><div class="p" data-wra-contrast="1">Parent<p data-wra-contrast="2">Child</p></div></main>',
    )
    repaired, _ = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert repair_low_contrast(repaired) == (repaired, [])
    _assert_no_duplicate_markers(repaired)


def test_release_only_touches_the_failing_start_tag():
    html = _page(
        "body { background: #ffffff; } .badge { color: #1a8a7d; background: #e6f4f1; } .ok { background: #ffffff; }" + _pin(1, "background-color:#188175") + _pin(2, "color:#111111") + " .ok { color: #eeeeee; }",
        '<main><span title=\'data-wra-contrast="7"\' data-wra-contrast = "1" class="badge">PhD Student</span><p class="ok" data-wra-contrast="2">Kept</p></main>',
    )
    repaired, _ = repair_low_contrast(html)
    assert _failures(repaired) == []
    assert 'data-wra-contrast="2">Kept' in repaired
    assert "title='data-wra-contrast=\"7\"'" in repaired
    assert repair_low_contrast(repaired) == (repaired, [])
    _assert_no_duplicate_markers(re.sub(r"title='[^']*'", "", repaired))


def _found(html: str) -> set:
    return {(failure.text, round(failure.ratio, 2)) for failure in _failures(html)}


def test_an_unrepairable_stale_pin_does_not_cancel_unrelated_repairs():
    html = _page(
        "body { background: #888888; } .h { color: #a0a0a0; } .badge { padding: 4px; background: #e6f4f1; color: #1a8a7d; } .plain { background: #ffffff; color: #999999; }"
        + _pin(1, "color:#ffffff") + _pin(2, "background-color:#188175"),
        '<main><p class="h" data-wra-contrast="1">Hopeless</p><span class="badge" data-wra-contrast="2">Badge</span><p class="plain">Plain</p></main>',
    )
    assert {text for text, _ in _found(html)} == {"Hopeless", "Badge", "Plain"}
    repaired, repairs = repair_low_contrast(html)
    assert repairs
    assert _found(repaired) == {("Hopeless", 3.54)}
    assert 'data-wra-contrast="1">Hopeless' in repaired
    assert repair_low_contrast(repaired) == (repaired, [])
    _assert_no_duplicate_markers(repaired)


def test_one_unverifiable_element_does_not_cost_its_colour_group_the_repair():
    html = _page("p { color: #999999; } #stuck { color: #999999 !important; }", '<main><p id="stuck">Stuck text</p><p>Free text</p></main>')
    repaired, repairs = repair_low_contrast(html)
    assert len(repairs) == 1 and "'Free text'" in repairs[0]
    assert {text for text, _ in _found(repaired)} == {"Stuck text"}
    assert repair_low_contrast(repaired) == (repaired, [])


def test_nested_pins_never_leave_an_element_worse_than_before():
    html = _page(
        "body { background: #ffffff; } .p { background: #888888; color: #111111; padding: 8px; } .c { color: #ffffff; }"
        + _pin(1, "background-color:#000000") + _pin(2, "color:#ffffff"),
        '<main><div class="p" data-wra-contrast="1">Parent<p class="c" data-wra-contrast="2">Child</p></div></main>',
    )
    assert {text for text, _ in _found(html)} == {"Parent"}
    repaired, _ = repair_low_contrast(html)
    assert _found(repaired) <= _found(html)
    assert repair_low_contrast(repaired) == (repaired, [])
    _assert_no_duplicate_markers(repaired)


def test_a_hopeless_element_without_pins_keeps_the_other_repairs():
    html = _page(
        "body { background: #888888; } .h { color: #ffffff; } .plain { background: #ffffff; color: #999999; }",
        '<main><p class="h">Hopeless</p><p class="plain">Plain</p></main>',
    )
    repaired, repairs = repair_low_contrast(html)
    assert repairs
    assert _found(repaired) == {("Hopeless", 3.54)}
    assert repair_low_contrast(repaired) == (repaired, [])


_DROPPED_GROUP_STYLE = "body { background: #ffffff; } .d { color: #999999; background: #ffffff; } .d a { color: inherit; background: #222222; padding: 6px; display: inline-block; } .d a:hover { background: #ffffff; }"


@pytest.mark.parametrize(("style", "extra"), [("", ""), (" .q { color: #aaaaaa; }", '<p class="q">Other</p>')])
def test_hover_is_measured_on_the_returned_page_after_every_group_is_dropped(style, extra):
    html = _page(_DROPPED_GROUP_STYLE + style, f'<main><div class="d">Text <a href="/x">Link</a></div>{extra}</main>')
    assert [failure.text for failure in _hover(html).failures] == ["Link"]
    repaired, _ = repair_low_contrast(html)
    assert _hover(repaired).failures == []
    assert repair_low_contrast(repaired) == (repaired, [])


def test_a_worse_overlapping_element_does_not_cancel_unrelated_releases():
    html = _page(
        "body { background: #888888; } .badge { padding: 4px; background: #e6f4f1; color: #1a8a7d; } .box { color: #222222; height: 100px; width: 400px; margin: 0; }"
        " .w { position: relative; } .o { position: absolute; top: 40px; left: 10px; margin: 0; color: #ffffff; }"
        + _pin(1, "background-color:#188175") + _pin(2, "background-color:#303030"),
        '<main><div class="w"><p class="box" data-wra-contrast="2">Box text</p><p class="o">Overlay</p></div><p><span class="badge" data-wra-contrast="1">Badge</span></p></main>',
    )
    assert {text for text, _ in _found(html)} == {"Box text", "Badge"}
    repaired, _ = repair_low_contrast(html)
    assert {text for text, _ in _found(repaired)} <= {"Box text"}
    assert repair_low_contrast(repaired) == (repaired, [])
    _assert_no_duplicate_markers(repaired)
