from wra.browser.http_cache import is_allowed_url
from wra.generator.font_link_repair import (
    PRETENDARD_STATIC_URL,
    PRETENDARD_VARIABLE_URL,
    repair_google_pretendard,
)

GOOGLE_VARIABLE = "https://fonts.googleapis.com/css2?family=Pretendard+Variable:ital,wght@0,1..900;1,1..900&display=swap"
GOOGLE_STATIC = "https://fonts.googleapis.com/css2?family=Pretendard:wght@300;400;500;600;700&display=swap"


def _page(head: str) -> str:
    return f"<!DOCTYPE html><html><head>{head}</head><body><p>hi</p></body></html>"


def test_single_pretendard_link_moves_to_jsdelivr():
    html = _page(f'<link rel="stylesheet" href="{GOOGLE_STATIC}">')
    fixed, notes = repair_google_pretendard(html)
    assert f'href="{PRETENDARD_STATIC_URL}"' in fixed
    assert "googleapis" not in fixed
    assert len(notes) == 1


def test_mixed_families_keep_google_url_and_add_pretendard_link():
    url = "https://fonts.googleapis.com/css2?family=Pretendard:wght@400&family=JetBrains+Mono&display=swap"
    fixed, notes = repair_google_pretendard(_page(f'<link rel="stylesheet" href="{url}">'))
    assert 'href="https://fonts.googleapis.com/css2?family=JetBrains+Mono&display=swap"' in fixed
    assert f'<link rel="stylesheet" href="{PRETENDARD_STATIC_URL}">' in fixed
    assert fixed.index("googleapis") < fixed.index("jsdelivr")
    assert "Pretendard:" not in fixed
    assert len(notes) == 1


def test_mixed_families_with_html_escaped_ampersands():
    url = "https://fonts.googleapis.com/css2?family=Inter&amp;family=Pretendard:wght@400&amp;display=swap"
    fixed, _ = repair_google_pretendard(_page(f'<link href="{url}" rel="stylesheet">'))
    assert 'href="https://fonts.googleapis.com/css2?family=Inter&amp;display=swap"' in fixed
    assert PRETENDARD_STATIC_URL in fixed


def test_import_form_all_pretendard():
    html = _page(f'<style>@import url("{GOOGLE_STATIC}");\nbody{{font-family:Pretendard}}</style>')
    fixed, notes = repair_google_pretendard(html)
    assert f'@import url("{PRETENDARD_STATIC_URL}");' in fixed
    assert "googleapis" not in fixed
    assert notes


def test_import_form_mixed_puts_pretendard_import_first():
    url = "https://fonts.googleapis.com/css2?family=Noto+Sans+KR&family=Pretendard:wght@400&display=swap"
    fixed, _ = repair_google_pretendard(_page(f"<style>@import url('{url}');\nbody{{margin:0}}</style>"))
    assert fixed.index(PRETENDARD_STATIC_URL) < fixed.index("googleapis")
    assert "@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+KR&display=swap');" in fixed
    assert f'@import url("{PRETENDARD_STATIC_URL}");' in fixed


def test_pretendard_variable_uses_variable_url():
    fixed, _ = repair_google_pretendard(_page(f'<link rel="stylesheet" href="{GOOGLE_VARIABLE}">'))
    assert f'href="{PRETENDARD_VARIABLE_URL}"' in fixed
    assert PRETENDARD_STATIC_URL not in fixed


def test_page_without_pretendard_is_unchanged():
    html = _page('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400&display=swap">')
    fixed, notes = repair_google_pretendard(html)
    assert fixed == html
    assert notes == []


def test_commented_out_link_is_ignored():
    html = _page(f'<!-- <link rel="stylesheet" href="{GOOGLE_STATIC}"> -->')
    fixed, notes = repair_google_pretendard(html)
    assert fixed == html
    assert notes == []


def test_second_run_is_noop():
    mixed = "https://fonts.googleapis.com/css2?family=Pretendard:wght@400&family=JetBrains+Mono&display=swap"
    html = _page(f'<link rel="stylesheet" href="{mixed}"><style>@import url("{GOOGLE_VARIABLE}");</style>')
    once, _ = repair_google_pretendard(html)
    twice, notes = repair_google_pretendard(once)
    assert twice == once
    assert notes == []


def test_result_urls_are_allowed():
    assert is_allowed_url(PRETENDARD_VARIABLE_URL)
    assert is_allowed_url(PRETENDARD_STATIC_URL)
    fixed, _ = repair_google_pretendard(_page(f'<link rel="stylesheet" href="{GOOGLE_STATIC}">'))
    assert PRETENDARD_STATIC_URL in fixed


JSDELIVR_BROKEN = "https://cdn.jsdelivr.net/npm/@pretendard-font@1.3.9/dist/variable/pretendardvariable.min.css"


def test_a_pretendard_package_that_is_not_real_is_replaced():
    fixed, notes = repair_google_pretendard(_page(f'<link rel="stylesheet" href="{JSDELIVR_BROKEN}">'))
    assert f'href="{PRETENDARD_VARIABLE_URL}"' in fixed
    assert JSDELIVR_BROKEN not in fixed
    assert len(notes) == 1


def test_a_static_pretendard_package_that_is_not_real_gets_the_static_url():
    broken = "https://cdn.jsdelivr.net/npm/@pretendard-font@1.3.9/dist/static/pretendard.css"
    fixed, _ = repair_google_pretendard(_page(f'<style>@import url("{broken}");</style>'))
    assert PRETENDARD_STATIC_URL in fixed and broken not in fixed


def test_real_jsdelivr_packages_are_untouched():
    head = (
        f'<link rel="stylesheet" href="{PRETENDARD_VARIABLE_URL}">'
        '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/static/pretendard.css">'
        '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/pretendard@5.0.0/index.css">'
        '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@scope/name@1.0.0/dist/a.css">'
    )
    assert repair_google_pretendard(_page(head)) == (_page(head), [])


def test_a_broken_scoped_package_that_is_not_pretendard_is_untouched():
    html = _page('<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@other-font@1.0.0/dist/a.css">')
    assert repair_google_pretendard(html) == (html, [])


def test_a_broken_package_inside_a_comment_or_script_is_untouched():
    html = _page(f"<!-- {JSDELIVR_BROKEN} --><script>var u = '{JSDELIVR_BROKEN}';</script>")
    assert repair_google_pretendard(html) == (html, [])
