import importlib.util

import pytest

from wra.generator.hangul_wrap import repair_hangul_wrap, repair_small_hangul_tracking


def _page(body: str, style: str = "") -> str:
    return f'<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><style>{style}</style></head><body>{body}</body></html>'


def test_injected_for_hangul_heading():
    html = _page("<h2>파트너 소개</h2><p>text</p>")
    out, repairs = repair_hangul_wrap(html)
    assert repairs
    assert out.count('data-wra-repair="hangul-wrap"') == 1
    assert "word-break:keep-all" in out
    assert out.index("hangul-wrap") < out.index("</head>")


def test_injected_when_hangul_is_inside_nested_tag_and_heading_has_attrs():
    out, repairs = repair_hangul_wrap(_page('<h1 class="t">Hello <span>안녕하세요</span></h1>'))
    assert repairs and "hangul-wrap" in out


def test_not_injected_for_non_hangul_headings():
    html = _page("<h1>Partners</h1><h2>About us</h2>")
    out, repairs = repair_hangul_wrap(html)
    assert out == html and repairs == []


@pytest.mark.parametrize("body", [
    "<h1>Partners</h1><p>파트너 소개</p>",
    "<ul><li>One<li>파트너 소개</ul>",
    "<dl><dt>Role<dd>파트너 소개</dl>",
    "<ul><li><ul><li>a</li></ul>파트너 소개</li></ul>",
])
def test_injected_for_hangul_body_text(body):
    out, repairs = repair_hangul_wrap(_page(body))
    assert repairs and "hangul-wrap" in out


@pytest.mark.parametrize("body", [
    '<p>a</p><script>const s = "<p>파트너</p>";</script><style>p::after{content:"파트너"}</style>',
    "<p>a<!-- 파트너 --></p>",
    '<p title="파트너">Partners</p>',
    "<div>파트너 소개</div>",
    "<p>a<div>파트너 소개</div>",
    "<ul><li>a</ul><div>파트너 소개</div>",
])
def test_not_injected_when_hangul_is_outside_text_elements(body):
    html = _page(body)
    out, repairs = repair_hangul_wrap(html)
    assert out == html and repairs == []


def test_not_injected_when_hangul_only_in_heading_attribute():
    html = _page('<h1 title="파트너">Partners</h1>')
    out, repairs = repair_hangul_wrap(html)
    assert out == html and repairs == []


def test_idempotent():
    once, _ = repair_hangul_wrap(_page("<h2>파트너 소개</h2>"))
    twice, repairs = repair_hangul_wrap(once)
    assert twice == once and repairs == []


def test_style_inserted_after_doctype_when_no_head_or_body():
    out, repairs = repair_hangul_wrap("<!DOCTYPE html><h2>파트너 소개</h2>")
    assert repairs
    assert out.startswith("<!DOCTYPE html>")
    assert "word-break:keep-all" in out


def test_style_inserted_after_leading_doctype_not_inside_script():
    html = '<!-- note -->\n<!DOCTYPE html><h2>파트너 소개</h2><script>const s = "<!doctype x>";</script>'
    out, repairs = repair_hangul_wrap(html)
    assert repairs
    assert out.index('data-wra-repair="hangul-wrap"') < out.index("<h2>")
    assert out.startswith("<!-- note -->\n<!DOCTYPE html>\n<style")


def test_doctype_inside_script_is_not_an_insertion_point():
    out, repairs = repair_hangul_wrap('<h2>파트너 소개</h2><script>const s = "<!doctype x>";</script>')
    assert repairs
    assert out.startswith('<style data-wra-repair="hangul-wrap">')


def test_many_leading_comments_without_doctype_do_not_backtrack():
    out, repairs = repair_hangul_wrap("<!-- c -->" * 40 + "<h2>파트너 소개</h2>")
    assert repairs
    assert out.startswith('<style data-wra-repair="hangul-wrap">')


def test_rule_uses_where_selector_and_break_word():
    out, _ = repair_hangul_wrap(_page("<h2>파트너 소개</h2>", "h2{word-break:normal}"))
    assert ":where(h1,h2,h3,h4,h5,h6){word-break:keep-all}" in out
    assert ":where(html){overflow-wrap:break-word}" in out and "anywhere" not in out


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
@pytest.mark.parametrize("selector", ["body", "html"])
def test_inherited_anywhere_is_not_overridden(selector):
    from playwright.sync_api import sync_playwright

    out, _ = repair_hangul_wrap(_page('<p id="a">파트너 소개</p>', selector + "{overflow-wrap:anywhere}"))
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(out)
            value = page.evaluate("getComputedStyle(document.getElementById('a')).overflowWrap")
        finally:
            browser.close()
    assert value == "anywhere"


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
@pytest.mark.parametrize("width, expected", [(390, ["keep-all", "keep-all"]), (320, ["normal", "keep-all"])])
def test_body_text_keep_all_starts_at_360px(width, expected):
    from playwright.sync_api import sync_playwright

    out, _ = repair_hangul_wrap(_page('<p id="a">파트너 소개</p><h2 id="b">파트너 소개</h2>'))
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.set_content(out)
            values = page.evaluate("['a','b'].map(i => getComputedStyle(document.getElementById(i)).wordBreak)")
        finally:
            browser.close()
    assert values == expected


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
def test_author_word_break_wins_and_keep_all_applies():
    from playwright.sync_api import sync_playwright

    html = _page('<h2 id="a">파트너 소개</h2><h2 id="b" class="x">파트너 소개</h2>', ".x{word-break:break-all}")
    out, _ = repair_hangul_wrap(html)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(out)
            values = page.evaluate("['a','b'].map(i => getComputedStyle(document.getElementById(i)).wordBreak)")
        finally:
            browser.close()
    assert values == ["keep-all", "break-all"]


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
def test_body_text_keeps_words_and_a_long_word_does_not_overflow():
    from playwright.sync_api import sync_playwright

    html = _page(f'<p id="a">{"파트너" * 20}</p>', "p{width:80px}")
    out, _ = repair_hangul_wrap(html)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(out)
            word_break, scroll, client = page.evaluate("(e => [getComputedStyle(e).wordBreak, e.scrollWidth, e.clientWidth])(document.getElementById('a'))")
        finally:
            browser.close()
    assert word_break == "keep-all"
    assert scroll <= client


def _spacings(html: str, ids: list[str]) -> list[str]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(html)
            return page.evaluate("ids => ids.map(id => getComputedStyle(document.getElementById(id)).letterSpacing)", ids)
        finally:
            browser.close()


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
def test_small_hangul_negative_tracking_is_removed_and_others_keep_theirs():
    html = _page(
        '<p id="small">작은 글씨</p><h2 id="large">큰 제목</h2><p id="latin">Latin only</p>'
        '<div id="parent">부모 <span id="child_latin">Latin</span><b id="child_large">큰 자식</b><i id="child_small">자식</i></div>',
        "body{letter-spacing:-1px}#small{font-size:23.9px}#large,#child_large{font-size:24px}",
    )
    out, repairs = repair_small_hangul_tracking(html)
    assert len(repairs) == 6
    assert _spacings(out, ["small", "large", "latin", "parent", "child_latin", "child_large", "child_small"]) == ["normal", "-1px", "-1px", "normal", "-1px", "-1px", "normal"]
    assert repair_small_hangul_tracking(out) == (out, [])


def test_tracking_repair_skips_pages_without_negative_tracking():
    html = _page('<p style="letter-spacing:0.1em">작은 글씨</p>')
    assert repair_small_hangul_tracking(html) == (html, [])


def _spacings_at(html: str, width: int, ids: list[str]) -> list[str]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.set_content(html)
            return page.evaluate("ids => ids.map(id => getComputedStyle(document.getElementById(id)).letterSpacing)", ids)
        finally:
            browser.close()


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
def test_tracking_rules_are_rebuilt_after_a_redesign():
    body = '<div id="parent">부모 <span id="child">자식</span></div>'
    first, _ = repair_small_hangul_tracking(_page(body, "#parent{letter-spacing:-1px}#child{font-size:30px}"))
    redesigned = first.replace("#child{font-size:30px}", "#parent{font-size:40px}#child{font-size:18px}")
    out, repairs = repair_small_hangul_tracking(redesigned)
    assert repairs
    assert _spacings_at(out, 1280, ["parent", "child"]) == ["-1px", "normal"]
    spaced = out.replace("#parent{letter-spacing:-1px}", "#parent{letter-spacing:2px}")
    cleared, _ = repair_small_hangul_tracking(spaced)
    assert "data-wra-tracking" not in cleared
    assert _spacings_at(cleared, 1280, ["parent", "child"]) == ["2px", "2px"]


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="playwright not installed")
def test_tracking_is_repaired_per_width():
    html = _page(
        '<p id="grows">모바일에서 큰 글</p><p id="shrinks">모바일에서 작은 글</p><div id="parent">부모 <span id="child">Latin</span></div>',
        "p,#parent{letter-spacing:-1px}#grows{font-size:20px}#shrinks{font-size:clamp(20px,3vw,30px)}"
        "@media (max-width:600px){#grows{font-size:28px}#parent{letter-spacing:0}}",
    )
    out, repairs = repair_small_hangul_tracking(html)
    assert repairs
    assert _spacings_at(out, 1280, ["grows", "shrinks", "parent", "child"]) == ["normal", "-1px", "normal", "-1px"]
    assert _spacings_at(out, 390, ["grows", "shrinks", "parent", "child"]) == ["-1px", "normal", "normal", "normal"]
    assert repair_small_hangul_tracking(out) == (out, [])
