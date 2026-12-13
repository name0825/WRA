import time

import pytest
from unittest.mock import patch

from wra.browser.evaluator import (
    MAX_FONT_URLS_PER_PAGE,
    _find_blocked_external_resources,
    _iter_font_face_urls,
    _localize_google_fonts,
    _parse_unicode_range,
    _unicode_range_matches,
    _visible_text_codepoints,
)


def test_parses_a_simple_range() -> None:
    assert _parse_unicode_range("U+AC00-D7A3") == [(0xAC00, 0xD7A3)]


def test_parses_a_wildcard_range() -> None:
    assert _parse_unicode_range("U+4??") == [(0x400, 0x4FF)]


def test_parses_a_single_codepoint_and_multi_token_list() -> None:
    assert _parse_unicode_range("U+0-FF, U+131, U+152-153") == [
        (0x0, 0xFF),
        (0x131, 0x131),
        (0x152, 0x153),
    ]


def test_visible_text_extracts_body_text_and_labelled_attributes() -> None:
    html = (
        '<html><head><style>body{content:"가"}</style>'
        '<script>var x="나";</script></head>'
        '<body><h1>가나</h1>'
        '<img src="x.png" alt="다"><input placeholder="라">'
        '</body></html>'
    )
    codepoints = _visible_text_codepoints(html)
    assert ord("가") in codepoints  # from body text
    assert ord("나") in codepoints  # from body text
    assert ord("다") in codepoints  # from alt=
    assert ord("라") in codepoints  # from placeholder=
    # CSS/JS-only text must not leak in as "visible" text.
    # (both chars above already appear in the body, so use a CSS/JS-only one)
    css_only_html = '<style>body{content:"ㅎ"}</style><body>hi</body>'
    assert ord("ㅎ") not in _visible_text_codepoints(css_only_html)


def test_unicode_range_matches_only_when_a_page_codepoint_is_in_range() -> None:
    assert _unicode_range_matches("U+AC00-D7A3", [ord("가")]) is True
    assert _unicode_range_matches("U+AC00-D7A3", [ord("A")]) is False
    assert _unicode_range_matches("U+AC00-D7A3", []) is False


def test_visible_text_codepoints_handles_pathological_input_quickly() -> None:
    start = time.perf_counter()
    _visible_text_codepoints("<" * 2_000_000)
    _visible_text_codepoints("<script>" * 200_000)
    elapsed = time.perf_counter() - start

    assert elapsed < 1.0


def test_unclosed_style_repeated_stays_linear() -> None:
    start = time.perf_counter()
    _visible_text_codepoints("<style></style>" * 200_000)
    elapsed = time.perf_counter() - start

    assert elapsed < 1.0


def test_unclosed_script_repeated_stays_linear() -> None:
    start = time.perf_counter()
    _visible_text_codepoints("<script></script>" * 200_000)
    elapsed = time.perf_counter() - start

    assert elapsed < 1.0


def test_multibyte_lowercasing_does_not_shift_script_boundaries() -> None:
    html = "İ" * 10 + "<script>SECRETXYZ</script>visible"
    codepoints = _visible_text_codepoints(html)

    for ch in "SECRETXYZ":
        assert ord(ch) not in codepoints
    for ch in "visible":
        assert ord(ch) in codepoints


def test_large_input_matches_quickly() -> None:
    # 20k distinct code points, sorted once (as the caller now does per-page),
    # then checked against 500 unicode-range slices x 100 tokens each: the
    # scale that reached ~10**9 linear-scan comparisons before the fix.
    sorted_points = sorted(set(range(0x4E00, 0x4E00 + 20000)))
    range_text = ",".join(f"U+{i:X}-{i:X}" for i in range(0x0, 0x0 + 100))

    start = time.perf_counter()
    for _ in range(500):
        assert _unicode_range_matches(range_text, sorted_points) is False
    elapsed = time.perf_counter() - start

    assert elapsed < 1.0


def _font_face(url: str, unicode_range: str | None) -> str:
    range_decl = f"unicode-range:{unicode_range};" if unicode_range else ""
    return f"@font-face{{font-family:'Noto Sans KR';{range_decl}src:url({url}) format('woff2');}}"


def test_only_intersecting_slices_are_fetched() -> None:
    matching_url = "https://fonts.gstatic.com/s/notosanskr/v39/match.woff2"
    non_matching_url = "https://fonts.gstatic.com/s/notosanskr/v39/nomatch.woff2"
    css_text = _font_face(matching_url, "U+AC00-D7A3") + _font_face(non_matching_url, "U+0-FF")

    sorted_page_points = [ord("가")]  # a Korean syllable, in the matching range only
    urls = list(_iter_font_face_urls(css_text, sorted_page_points))

    assert urls == [matching_url]


def test_a_block_without_unicode_range_is_always_fetched() -> None:
    url = "https://fonts.gstatic.com/s/roboto/v30/plain.woff2"
    css_text = _font_face(url, None)

    urls = list(_iter_font_face_urls(css_text, [ord("z")]))

    assert urls == [url]


def test_localize_skips_visible_text_scan_when_no_font_link_present(tmp_path) -> None:
    html = "<html><body>no google fonts here</body></html>"

    with patch("wra.browser.evaluator._visible_text_codepoints") as mock_scan:
        result = _localize_google_fonts(html, tmp_path, tmp_path)

    mock_scan.assert_not_called()
    assert result == html


def test_non_utf8_css_falls_back_to_leaving_url_untouched(tmp_path) -> None:
    css_url = "https://fonts.googleapis.com/css2?family=Noto+Sans+KR"
    html = f'<link href="{css_url}">'
    bad_css = tmp_path / "bad.css"
    bad_css.write_bytes(b"\xff\xfe\x00\x01")

    with patch("wra.browser.evaluator.fetch_cached", return_value=bad_css):
        result = _localize_google_fonts(html, tmp_path, tmp_path)

    assert result == html


_PRETENDARD_CSS_URL = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css"
_PRETENDARD_GH_CSS_URL = "https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css"
_PRETENDARD_MONO_CSS_URL = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/static/pretendard-mono.css"
_HANGUL_REF = "woff2-dynamic-subset/PretendardVariable.subset.1.woff2"
_LATIN_REF = "woff2-dynamic-subset/PretendardVariable.subset.11.woff2"
_PRETENDARD_CSS_TEXT = (
    "@font-face{font-family:'Pretendard Variable';font-weight:45 920;font-display:swap;"
    f"src:url({_HANGUL_REF}) format('woff2-variations');unicode-range:U+AC00-D7A3;}}"
    "@font-face{font-family:'Pretendard Variable';font-weight:45 920;font-display:swap;"
    f"src:url({_LATIN_REF}) format('woff2-variations');unicode-range:U+100-17F;}}"
)


def test_relative_font_refs_are_yielded_only_with_a_base_url_and_matching_range() -> None:
    assert list(_iter_font_face_urls(_PRETENDARD_CSS_TEXT, [ord("가")])) == []
    assert list(_iter_font_face_urls(_PRETENDARD_CSS_TEXT, [ord("가")], _PRETENDARD_CSS_URL)) == [_HANGUL_REF]


def test_absolute_and_data_refs_are_not_treated_as_relative() -> None:
    css_text = (
        "@font-face{src:url(data:font/woff2;base64,AAAA) format('woff2');}"
        "@font-face{src:url(https://example.com/a.woff2) format('woff2');}"
        "@font-face{src:url(//example.com/b.woff2) format('woff2');}"
    )
    assert list(_iter_font_face_urls(css_text, [], _PRETENDARD_CSS_URL)) == []


def _fake_fetch(seeded: dict):
    calls = []

    def fake_fetch_cached(url, cache_dir, **kwargs):
        calls.append(url)
        return seeded.get(url)

    return fake_fetch_cached, calls


@pytest.mark.parametrize("css_url", [_PRETENDARD_CSS_URL, _PRETENDARD_GH_CSS_URL])
def test_pretendard_css_and_matching_slices_are_rewritten_to_local_paths(tmp_path, css_url) -> None:
    seeded_css = tmp_path / "seeded.css"
    seeded_css.write_text(_PRETENDARD_CSS_TEXT, encoding="utf-8")
    seeded_font = tmp_path / "font-abc.woff2"
    seeded_font.write_bytes(b"\x00fake")
    base = css_url.rsplit("/", 1)[0] + "/"
    fake, calls = _fake_fetch({css_url: seeded_css, base + _HANGUL_REF: seeded_font})
    html = f'<html><head><link rel="stylesheet" href="{css_url}"></head><body><h1>가</h1></body></html>'
    dest = tmp_path / "dest"

    with patch("wra.browser.evaluator.fetch_cached", fake):
        result = _localize_google_fonts(html, tmp_path / "cache", dest)

    assert calls == [css_url, base + _HANGUL_REF]
    assert css_url not in result
    assert f'href="_http_cache/{seeded_css.name}"' in result
    written = (dest / "_http_cache" / seeded_css.name).read_text(encoding="utf-8")
    assert f"url({seeded_font.name})" in written
    assert _HANGUL_REF not in written
    assert f"url({base}{_LATIN_REF})" in written
    assert (dest / "_http_cache" / seeded_font.name).read_bytes() == b"\x00fake"
    assert _find_blocked_external_resources(result) == []


def test_a_relative_ref_that_is_a_suffix_of_another_is_not_corrupted(tmp_path) -> None:
    css_text = (
        "@font-face{src:url(a.woff2) format('woff2');}"
        "@font-face{src:url(aa.woff2) format('woff2');}"
    )
    seeded_css = tmp_path / "seeded.css"
    seeded_css.write_text(css_text, encoding="utf-8")
    seeded_font = tmp_path / "font-one.woff2"
    seeded_font.write_bytes(b"x")
    base = _PRETENDARD_CSS_URL.rsplit("/", 1)[0] + "/"
    fake, _ = _fake_fetch({_PRETENDARD_CSS_URL: seeded_css, base + "a.woff2": seeded_font})
    html = f'<link rel="stylesheet" href="{_PRETENDARD_CSS_URL}">'
    dest = tmp_path / "dest"

    with patch("wra.browser.evaluator.fetch_cached", fake):
        _localize_google_fonts(html, tmp_path / "cache", dest)

    written = (dest / "_http_cache" / seeded_css.name).read_text(encoding="utf-8")
    assert "url(font-one.woff2)" in written
    assert f"url({base}aa.woff2)" in written


def test_a_missing_pretendard_css_leaves_html_untouched_and_still_listed_as_blocked(tmp_path) -> None:
    html = f'<html><head><link rel="stylesheet" href="{_PRETENDARD_MONO_CSS_URL}"></head><body><h1>Hi</h1></body></html>'
    fake, calls = _fake_fetch({})

    with patch("wra.browser.evaluator.fetch_cached", fake):
        result = _localize_google_fonts(html, tmp_path / "cache", tmp_path / "dest")

    assert result == html
    assert calls == [_PRETENDARD_MONO_CSS_URL]
    assert _find_blocked_external_resources(result) == [_PRETENDARD_MONO_CSS_URL]


def test_non_pretendard_jsdelivr_urls_are_never_fetched(tmp_path) -> None:
    html = '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css">'
    fake, calls = _fake_fetch({})

    with patch("wra.browser.evaluator.fetch_cached", fake):
        result = _localize_google_fonts(html, tmp_path / "cache", tmp_path / "dest")

    assert result == html
    assert calls == []


def test_pretendard_css_url_with_query_is_never_fetched_and_href_is_left_untouched(tmp_path) -> None:
    html = f'<link rel="stylesheet" href="{_PRETENDARD_CSS_URL}?v=1">'

    result = _localize_google_fonts(html, tmp_path / "cache", tmp_path / "dest")

    assert result == html


def test_slices_past_the_font_cap_are_rewritten_to_absolute_urls(tmp_path) -> None:
    refs = [f"woff2-dynamic-subset/PretendardVariable.subset.{index}.woff2" for index in range(MAX_FONT_URLS_PER_PAGE + 28)]
    css_text = "".join(
        f"@font-face{{font-family:'Pretendard Variable';src:url({ref}) format('woff2-variations');unicode-range:U+AC00-D7A3;}}"
        for ref in refs
    )
    seeded_css = tmp_path / "seeded.css"
    seeded_css.write_text(css_text, encoding="utf-8")
    seeded_font = tmp_path / "font-abc.woff2"
    seeded_font.write_bytes(b"\x00fake")
    base = _PRETENDARD_CSS_URL.rsplit("/", 1)[0] + "/"
    fake, _ = _fake_fetch({_PRETENDARD_CSS_URL: seeded_css, **{base + ref: seeded_font for ref in refs}})
    html = f'<html><head><link rel="stylesheet" href="{_PRETENDARD_CSS_URL}"></head><body><h1>가</h1></body></html>'
    dest = tmp_path / "dest"

    with patch("wra.browser.evaluator.fetch_cached", fake):
        _localize_google_fonts(html, tmp_path / "cache", dest)

    written = (dest / "_http_cache" / seeded_css.name).read_text(encoding="utf-8")
    assert written.count(f"url({seeded_font.name})") == MAX_FONT_URLS_PER_PAGE
    assert f"url({base}{refs[MAX_FONT_URLS_PER_PAGE]})" in written
    assert f"url({base}{refs[-1]})" in written
