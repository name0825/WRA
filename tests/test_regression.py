"""A candidate is blamed only for what it lost or broke relative to the page it came from."""

from wra.browser.models import BrowserEvaluationResult, BrowserViewportResult
from wra.core.models import FeatureModel
from wra.validator.regression import find_regressions, misplaced_source_links, missing_source_links, source_link_defects, undecidable_source_links

PHONE = "02-1234-5678"
MAIL = "mailto:hello@example.com"
SITE = "https://example.com/shop"

FEATURES = FeatureModel(
    business={"phone": [PHONE]},
    content={"links": [{"text": "메일", "href": MAIL}, {"text": "상점", "href": SITE}, {"text": "위로", "href": "#top"}]},
    media={"images": [{"src": "assets/a.jpg"}, {"src": "assets/b.jpg"}, {"src": "assets/c.jpg"}]},
)

BASE = (
    f'<html><body><p>전화 {PHONE}</p><a href="{MAIL}">메일</a><a href="{SITE}/">상점</a><a href="#top">위로</a>'
    '<img src="assets/a.jpg"><img src="assets/b.jpg"><img src="assets/c.jpg"></body></html>'
)


def _browser(width: int = 1280, scroll: int = 1280, broken=(), errors=(), name: str = "desktop") -> BrowserEvaluationResult:
    viewport = BrowserViewportResult(name=name, width=width, height=800, viewport_width=width, scroll_width=scroll, broken_images=list(broken), page_errors=list(errors))
    return BrowserEvaluationResult(enabled=True, viewports=[viewport])


def _check(html: str, base_html: str = BASE, base_browser=None, browser=None, features: FeatureModel = FEATURES, brief: bool = True) -> list[str]:
    return find_regressions(base_html, base_browser, html, browser, features, check_brief_facts=brief)


def test_a_lost_brief_fact_is_flagged() -> None:
    found = _check(BASE.replace(PHONE, ""))
    assert len(found) == 1 and found[0].startswith("regression:") and PHONE in found[0]


ITEM_FEATURES = FeatureModel(
    business={"services": ["Brand Strategy Consulting", "Web Design"], "cta": ["Book a call"], "products": ["Starter Kit"]},
    content={"buttons": [{"text": "Get started"}]},
)
ITEMS_BASE = "<body><p>Brand Strategy Consulting</p><p>Web Design</p><a>Book a call</a><p>Starter Kit</p><button>Get started</button></body>"


def _items(html: str, base_html: str = ITEMS_BASE, features: FeatureModel = ITEM_FEATURES, **flags) -> list[str]:
    return find_regressions(base_html, None, html, None, features, check_source_items=True, **flags)


def test_a_source_item_the_base_showed_and_the_candidate_lost_is_flagged_by_exact_text() -> None:
    found = _items(ITEMS_BASE.replace("<p>Web Design</p>", ""))
    assert len(found) == 1 and found[0].startswith("regression:") and "Web Design" in found[0]
    assert any("Book a call" in item for item in _items(ITEMS_BASE.replace("Book a call", "Contact us")))


def test_a_source_item_absent_from_both_pages_or_unchecked_is_not_flagged() -> None:
    without = ITEMS_BASE.replace("<p>Web Design</p>", "")
    assert _items(without, base_html=without) == []
    assert find_regressions(ITEMS_BASE, None, without, None, ITEM_FEATURES) == []


def test_exact_item_matching_ignores_whitespace_and_markup_differences() -> None:
    assert _items(ITEMS_BASE.replace("Web Design", "Web  <b>Design</b>")) == []


def test_lost_source_items_are_capped() -> None:
    names = [f"Service number {index}" for index in range(15)]
    features = FeatureModel(business={"services": names})
    base = "".join(f"<p>{name}</p>" for name in names)
    assert len(_items("<p>nothing</p>", base_html=base, features=features)) == 10


def test_a_reworded_item_is_not_flagged_when_rewording_is_allowed() -> None:
    reworded = ITEMS_BASE.replace("Brand Strategy Consulting", "Consulting on brand strategy").replace("Book a call", "Call us to book")
    assert _items(reworded, allow_rewording=True) == []
    assert _items(reworded)


def test_a_title_case_reworded_item_is_not_flagged_when_rewording_is_allowed() -> None:
    features = FeatureModel(business={"cta": ["Free Consultation Today"]})
    base = "<a>Free Consultation Today</a>"
    assert _items("<a>Book Your Free Consultation</a>", base_html=base, features=features, allow_rewording=True) == []
    assert _items("<a>Contact Us</a>", base_html=base, features=features, allow_rewording=True)


def test_item_words_inside_other_words_do_not_count_as_a_counterpart() -> None:
    features = FeatureModel(business={"cta": ["Join us to grow"]})
    base = "<a>Join us to grow</a>"
    assert _items("<p>Focus on business tomorrow</p>", base_html=base, features=features, allow_rewording=True)
    assert _items("<a>Grow with us</a>", base_html=base, features=features, allow_rewording=True) == []


def test_a_korean_particle_after_an_item_word_still_matches() -> None:
    features = FeatureModel(business={"services": ["무료 상담 예약"]})
    base = "<p>무료 상담 예약</p>"
    assert _items("<p>상담을 무료로 예약하세요</p>", base_html=base, features=features, allow_rewording=True) == []
    assert _items("<p>회사 소개</p>", base_html=base, features=features, allow_rewording=True)


def test_a_case_only_change_is_not_flagged_by_exact_text() -> None:
    features = FeatureModel(content={"buttons": [{"text": "Contact Us"}]})
    assert _items("<a>Contact us</a>", base_html="<a>Contact Us</a>", features=features) == []
    assert _items("<a>Reach out</a>", base_html="<a>Contact Us</a>", features=features)


def test_very_short_items_are_not_checked_by_exact_text() -> None:
    features = FeatureModel(content={"buttons": [{"text": "홈"}, {"text": "Go"}, {"text": "문의"}, {"text": "Buy"}]})
    base = "<a>홈</a><a>Go</a><a>문의</a><a>Buy</a>"
    found = _items("<p>nothing</p>", base_html=base, features=features)
    assert len(found) == 2 and any("문의" in item for item in found) and any("Buy" in item for item in found)


def test_a_dropped_item_is_flagged_by_count_when_rewording_is_allowed() -> None:
    found = _items(ITEMS_BASE.replace("<p>Starter Kit</p>", "").replace("<button>Get started</button>", ""), allow_rewording=True)
    assert len(found) == 2 and all(item.startswith("regression:") for item in found)
    assert any("product" in item for item in found) and any("button" in item for item in found)


def _engine_regressions(freedom: str, html: str, created: bool = False) -> list[str]:
    from types import SimpleNamespace

    from wra.core.iteration import IterationEngine

    best = SimpleNamespace(html=ITEMS_BASE, evaluation=object(), browser=None)
    state = SimpleNamespace(best=best, page=SimpleNamespace(features=ITEM_FEATURES, created=created, is_entry=False, slug="index"))
    return IterationEngine._regressions(state, 2, html, None, object(), freedom)


def test_the_engine_checks_source_items_by_exact_text_up_to_high_and_by_count_at_ultra_and_madmax() -> None:
    reworded = ITEMS_BASE.replace("Web Design", "Designing websites")
    dropped = ITEMS_BASE.replace("<p>Web Design</p>", "")
    for freedom in ("low", "medium", "high"):
        assert _engine_regressions(freedom, reworded), freedom
    for freedom in ("ultra", "madmax"):
        assert _engine_regressions(freedom, reworded) == [], freedom
        assert _engine_regressions(freedom, dropped), freedom
    assert _engine_regressions("high", ITEMS_BASE.replace("Web Design", "")) and _engine_regressions("high", reworded, created=True) == []


def test_brief_facts_are_ignored_unless_asked_for() -> None:
    assert _check(BASE.replace(PHONE, ""), brief=False) == []


def test_a_fact_already_missing_in_the_base_is_not_blamed_on_the_candidate() -> None:
    without = BASE.replace(PHONE, "")
    assert _check(without, base_html=without) == []


def test_a_lost_mailto_or_external_link_is_flagged() -> None:
    assert any(MAIL in item for item in _check(BASE.replace(MAIL, "#")))
    assert any(SITE in item for item in _check(BASE.replace(f"{SITE}/", "#")))


def test_a_new_bracketed_placeholder_is_flagged() -> None:
    found = _check(BASE.replace("</body>", "<p>[Visual Detail]</p></body>"))
    assert len(found) == 1 and "[Visual Detail]" in found[0]


def test_a_placeholder_already_in_the_base_or_the_source_is_not_flagged() -> None:
    marked = BASE.replace("</body>", "<p>[Visual Detail]</p></body>")
    assert _check(marked, base_html=marked) == []
    sourced = FeatureModel(**{**FEATURES.model_dump(), "content": {"text": ["[Visual Detail]"], "links": FEATURES.model_dump()["content"]["links"]}})
    assert _check(marked, features=sourced) == []


def test_dropping_every_source_image_is_flagged() -> None:
    html = BASE.replace("assets/a.jpg", "x").replace("assets/b.jpg", "y").replace("assets/c.jpg", "z")
    found = _check(html)
    assert len(found) == 1 and "image" in found[0]


def test_omitting_some_images_is_not_flagged() -> None:
    assert _check(BASE.replace('<img src="assets/b.jpg">', "").replace('<img src="assets/c.jpg">', "")) == []


def test_a_reordered_page_with_the_same_facts_and_links_is_not_flagged() -> None:
    reordered = (
        f'<html><body><footer><a href="{SITE}">상점</a><a href="{MAIL}">메일</a></footer><img src="assets/c.jpg">'
        f"<section><h2>연락</h2><p>전화 {PHONE}</p></section></body></html>"
    )
    assert _check(reordered) == []


def test_a_reworded_fact_that_is_still_shown_is_not_flagged() -> None:
    assert _check(BASE.replace(f"전화 {PHONE}", f"문의는 {PHONE} 으로")) == []


def test_removing_an_internal_anchor_is_not_flagged() -> None:
    assert _check(BASE.replace('<a href="#top">위로</a>', "")) == []


def test_new_browser_defects_are_flagged() -> None:
    clean = _browser()
    assert any("broken image" in item for item in _check(BASE, base_browser=clean, browser=_browser(broken=["assets/a.jpg"])))
    assert any("overflow" in item for item in _check(BASE, base_browser=clean, browser=_browser(scroll=1500)))
    assert any("script error" in item for item in _check(BASE, base_browser=clean, browser=_browser(errors=["boom"])))


def test_browser_defects_already_in_the_base_are_not_blamed_on_the_candidate() -> None:
    dirty = _browser(scroll=1500, broken=["assets/a.jpg"], errors=["boom"])
    assert _check(BASE, base_browser=dirty, browser=_browser(scroll=1600, broken=["assets/a.jpg"], errors=["boom"])) == []


def test_browser_checks_are_skipped_without_both_results() -> None:
    bad = _browser(scroll=1500, broken=["assets/a.jpg"], errors=["boom"])
    assert _check(BASE, base_browser=None, browser=bad) == []
    assert _check(BASE, base_browser=_browser(), browser=None) == []
    assert _check(BASE, base_browser=BrowserEvaluationResult(enabled=False), browser=bad) == []


def _linked(href: str, source: str) -> list[str]:
    features = FeatureModel(content={"links": [{"text": "x", "href": source}]})
    return find_regressions(f'<a href="{source}">x</a>', None, f'<a href="{href}">x</a>', None, features)


def test_equivalent_spellings_of_a_source_link_are_not_regressions() -> None:
    assert _linked("tel:01012345678", "tel:010-1234-5678") == []
    assert _linked("tel:+82-10-1234-5678", "tel:+821012345678") == []
    assert _linked("tel:+82269520418", "tel:02-6952-0418") == []
    assert _linked("tel:02-6952-0418", "tel:+82-2-6952-0418") == []
    assert _linked("mailto:A@B.com?subject=x", "mailto:a@b.com") == []
    assert _linked("https://example.com/x", "HTTPS://Example.com/x") == []
    assert _linked("https://example.com/p?a=1&amp;b=2", "https://example.com/p?a=1&b=2") == []


def test_a_genuinely_removed_or_changed_link_is_still_a_regression() -> None:
    assert _linked("#top", "https://example.com/x")
    assert _linked("tel:01099999999", "tel:010-1234-5678")
    assert _linked("tel:+82269520418", "tel:02-6952-0419")
    assert _linked("https://example.com/y", "https://example.com/x")


def test_a_bracket_label_whose_text_is_in_the_source_is_not_flagged() -> None:
    features = FeatureModel(content={"text": ["Read more about us"]})
    assert find_regressions("<p>hi</p>", None, "<p>[Read more]</p>", None, features) == []
    assert find_regressions("<p>hi</p>", None, "<p>[Visual Detail]</p>", None, features)


def test_a_meta_note_is_compared_whole_against_the_normalized_source() -> None:
    note = "(source: 회사 소개서)"
    features = FeatureModel(content={"text": [f"문서 {note}"]})
    assert find_regressions("<p>hi</p>", None, f"<p>{note}</p>", None, features) == []
    assert find_regressions("<p>hi</p>", None, "<p>(source: 다른 문서)</p>", None, features)
    assert find_regressions("<p>hi</p>", None, "<p>（source: 다른 문서）</p>", None, features)


def test_a_viewport_missing_from_the_base_is_not_blamed_for_overflow() -> None:
    assert _check(BASE, base_browser=_browser(name="desktop"), browser=_browser(scroll=1500, name="mobile")) == []


def test_a_bracket_label_is_matched_as_a_whole_word_in_the_source() -> None:
    features = FeatureModel(content={"text": ["images and photography of Mapo"]})
    for label in ("Image", "Photo", "Map"):
        assert find_regressions("<p>hi</p>", None, f"<p>[{label}]</p>", None, features), label
    features = FeatureModel(content={"text": ["Read more"]})
    assert find_regressions("<p>hi</p>", None, "<p>[Read more]</p>", None, features) == []


def test_missing_source_links_names_the_links_absent_from_the_page() -> None:
    source = "https://github.com/name0825/Token-Monitor"
    features = FeatureModel(content={"links": [{"text": "x", "href": source}]})

    assert missing_source_links("<p>none</p>", features) == {source}
    assert missing_source_links(f'<a href="{source}/">x</a>', features) == set()


_PROJECTS = FeatureModel(content={"links": [
    {"text": "GitHub", "href": "https://github.com/me", "section": "Hero"},
    {"text": "GitHub", "href": "https://github.com/me/dmw", "section": "DMW"},
    {"text": "GitHub", "href": "https://github.com/me/WRA", "section": "WRA"},
    {"text": "GitHub", "href": "https://github.com/me", "section": "Contact"},
]})
_CORRECT = (
    '<h1>Hero</h1><a href="https://github.com/me">g</a>'
    '<h3>DMW</h3><a href="https://github.com/me/dmw">g</a>'
    '<h3>WRA</h3><a href="https://github.com/me/WRA">g</a>'
)
_SHIFTED = (
    '<h1>Hero</h1><h3>DMW</h3><a href="https://github.com/me">g</a>'
    '<h3>WRA</h3><a href="https://github.com/me/dmw">g</a>'
    '<h3>Token</h3><a href="https://github.com/me/WRA">g</a>'
)


def test_misplaced_source_links_flags_links_under_the_wrong_heading() -> None:
    shifted = '<h3>DMW</h3><a href="https://github.com/me/WRA">g</a><h3>WRA</h3><a href="https://github.com/me/dmw">g</a>'

    assert misplaced_source_links(shifted, _PROJECTS) == {"https://github.com/me/dmw", "https://github.com/me/WRA"}
    assert misplaced_source_links(_CORRECT, _PROJECTS) == set()
    assert source_link_defects(shifted, _PROJECTS) == {"https://github.com/me", "misplaced:https://github.com/me/dmw", "misplaced:https://github.com/me/WRA"}


def test_misplaced_source_links_skips_reworded_headings_and_repeated_links() -> None:
    renamed = '<h3>Data</h3><a href="https://github.com/me/WRA">g</a><h3>Web</h3><a href="https://github.com/me/dmw">g</a>'

    assert misplaced_source_links(renamed, _PROJECTS) == set()
    assert misplaced_source_links('<h3>DMW</h3><a href="https://github.com/me">g</a>', _PROJECTS) == set()


def test_find_regressions_blames_only_newly_misplaced_source_links() -> None:
    blamed = find_regressions(_CORRECT, None, _SHIFTED, None, _PROJECTS)

    assert any("source link moved away from its section: https://github.com/me/dmw (expected under 'DMW')" in item for item in blamed)
    assert find_regressions(_SHIFTED, None, _SHIFTED, None, _PROJECTS) == []


def test_misplaced_source_links_follows_the_enclosing_container_not_only_the_preceding_heading() -> None:
    contact = FeatureModel(content={"links": [{"text": "mail", "href": MAIL, "section": "Contact"}]})
    nested = f'<h2>Contact</h2><div><h3>Email</h3><a href="{MAIL}">m</a></div>'
    cards = '<div><h3>DMW</h3><a href="https://github.com/me/dmw">g</a></div><div><a href="https://github.com/me/WRA"><img src="a.png"></a><h3>WRA</h3></div>'
    flat_swapped = '<h3>DMW</h3><h3>WRA</h3><a href="https://github.com/me/dmw">g</a><a href="https://github.com/me/WRA">g</a>'

    assert misplaced_source_links(nested, contact) == set()
    assert misplaced_source_links(cards, _PROJECTS) == set()
    assert misplaced_source_links(flat_swapped, _PROJECTS) == {"https://github.com/me/dmw"}


def test_undecidable_source_links_are_not_misplaced_and_buttons_do_not_hide_a_link() -> None:
    renamed = '<h3>Data</h3><a href="https://github.com/me/WRA">g</a><h3>Web</h3><a href="https://github.com/me/dmw">g</a>'
    assert undecidable_source_links(renamed, _PROJECTS) == {"https://github.com/me/dmw", "https://github.com/me/WRA"}
    assert undecidable_source_links(_CORRECT, _PROJECTS) == set()

    with_button = FeatureModel(content={
        "links": [{"text": "g", "href": "https://github.com/me/dmw", "section": "DMW"}, {"text": "g", "href": "https://github.com/me/WRA", "section": "WRA"}],
        "buttons": [{"text": "g", "href": "https://github.com/me/dmw"}],
    })
    shifted = '<h3>DMW</h3><a href="https://github.com/me/WRA">g</a><h3>WRA</h3><a href="https://github.com/me/dmw">g</a>'
    assert misplaced_source_links(shifted, with_button) == {"https://github.com/me/dmw", "https://github.com/me/WRA"}


def test_misplaced_source_links_flags_every_shifted_link_even_under_a_heading_the_source_has_no_link_for() -> None:
    features = FeatureModel(content={
        "links": [
            {"text": "g", "href": "https://github.com/me", "section": "Hero"},
            {"text": "g", "href": "https://github.com/me/dmw", "section": "DMW"},
            {"text": "g", "href": "https://github.com/me/WRA", "section": "WRA"},
            {"text": "g", "href": "https://github.com/me", "section": "Contact"},
        ],
        "headings": [{"level": 1, "text": "Hero"}, {"level": 3, "text": "DMW"}, {"level": 3, "text": "WRA"}, {"level": 3, "text": "Token"}],
    })
    cards = (
        '<h1>Hero</h1><div><h3>DMW</h3><a href="https://github.com/me">g</a></div>'
        '<div><h3>WRA</h3><a href="https://github.com/me/dmw">g</a></div><div><h3>Token</h3><a href="https://github.com/me/WRA">g</a></div>'
    )
    flat = '<h3>DMW</h3><a href="https://github.com/me">g</a><h3>WRA</h3><a href="https://github.com/me/dmw">g</a><h3>Token</h3><a href="https://github.com/me/WRA">g</a>'
    expected = {"https://github.com/me/dmw", "https://github.com/me/WRA"}

    assert misplaced_source_links(cards, features) == expected
    assert misplaced_source_links(flat, features) == expected
    assert len([item for item in find_regressions(_CORRECT, None, cards, None, features) if "moved away" in item]) == 2


def _repeated_subheading_page(links: tuple[str, str, str], flat: bool) -> str:
    me = "https://github.com/me"
    titles = ("DMW", "WRA", "Token Monitor")
    details = '<h4>주요 기능</h4><ul><li>a</li></ul><h4>기술 스택</h4><ul><li>b</li></ul>'
    if flat:
        cards = "".join(f'<article><div class="flex"><h3>{title}</h3><a href="{href}">g</a></div><div>{details}</div></article>' for title, href in zip(titles, links))
    else:
        cards = "".join(f'<article><div><h3>{title}</h3><p>d</p><div>{details}</div><a href="{href}">g</a></div></article>' for title, href in zip(titles, links))
    return f'<html><body><h1>Me</h1><a href="{me}">hero</a><h2>기술 스택</h2><ul><li>Python</li></ul><h2>프로젝트</h2>{cards}<h2>Contact</h2><a href="{me}">c</a></body></html>'


def test_repeated_subheadings_per_card_neither_hide_nor_fake_a_moved_link() -> None:
    from wra.analyzer.analyzer import HTMLAnalyzer

    me = "https://github.com/me"
    dmw, wra, token = f"{me}/dmw", f"{me}/WRA", f"{me}/Token-Monitor"
    source = _repeated_subheading_page((dmw, wra, token), flat=False)
    features = HTMLAnalyzer().analyze(source)
    candidate_ok = _repeated_subheading_page((dmw, wra, token), flat=True)
    shifted = _repeated_subheading_page((me, dmw, wra), flat=True)

    assert misplaced_source_links(source, features) == set()
    assert misplaced_source_links(candidate_ok, features) == set()
    assert not [item for item in find_regressions(source, None, candidate_ok, None, features) if "moved away" in item]
    assert misplaced_source_links(shifted, features) == {dmw, wra}
    assert len([item for item in find_regressions(source, None, shifted, None, features) if "moved away" in item]) == 2


def test_link_stored_under_a_repeated_heading_is_undecidable_not_misplaced() -> None:
    repo = "https://github.com/me/dmw"
    features = FeatureModel(content={
        "links": [{"text": "g", "href": repo, "section": "기술 스택"}],
        "headings": [{"level": 4, "text": "기술 스택"}, {"level": 4, "text": "기술 스택"}],
    })
    html = f'<div><h4>기술 스택</h4><a href="{repo}">g</a></div><div><h4>기술 스택</h4></div>'

    assert repo not in misplaced_source_links(html, features)
