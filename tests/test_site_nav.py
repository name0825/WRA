from pathlib import Path

from test_hill_climbing import _config, _evaluation, _HtmlGenerator
from test_iteration_brief import _RecordingEvaluator, _SpecDesigner, _page
from wra.core.iteration import IterationEngine
from wra.core.preparation import SitePage
from wra.core.site_nav import ensure_site_navigation

PAGES = (SitePage("index", "Home", True), SitePage("about", "About", False), SitePage("contact", "Contact", False))
BLOG = SitePage("blog", "Blog", False)
FULL ='<html><body><header><nav><a href="index.html">Home</a><a href="./about.html#top">About</a><a href="/contact.html?x=1">Contact</a></nav></header><main>x</main></body></html>'


def test_missing_sibling_links_are_added_inside_the_header_with_the_current_page_marked() -> None:
    html = '<html><body><header><nav><a href="index.html">Home</a></nav></header><main>x</main></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES, "index")

    assert repairs
    assert '<nav aria-label="사이트 페이지">' in result
    assert result.index('<nav aria-label="사이트 페이지">') < result.index("</header>")
    assert '<a href="index.html" aria-current="page">Home</a>' in result
    assert '<a href="about.html">About</a>' in result and '<a href="contact.html">Contact</a>' in result
    assert result.endswith("<main>x</main></body></html>")


def test_a_page_that_already_links_every_sibling_is_left_alone() -> None:
    assert ensure_site_navigation(FULL, PAGES, "index") == (FULL, [])


def test_a_single_page_site_is_left_alone() -> None:
    html = "<html><body><main>x</main></body></html>"
    assert ensure_site_navigation(html, (), "index") == (html, [])
    assert ensure_site_navigation(html, PAGES[:1], "index") == (html, [])


def test_a_commented_out_link_does_not_count() -> None:
    html = '<html><body><header><a href="index.html">Home</a><!-- <a href="about.html">About</a> --></header></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES[:2], "index")

    assert repairs and result.count('href="about.html"') == 2


def test_without_a_header_the_list_follows_the_nav_or_the_skip_link() -> None:
    with_nav = '<html><body><nav><a href="index.html">Home</a></nav><main>x</main></body></html>'
    result, _ = ensure_site_navigation(with_nav, PAGES[:2], "index")
    assert result.index("</nav>") < result.index('aria-label="사이트 페이지"') < result.index("<main>")

    bare = '<html><body><a class="skip" href="#main">Skip</a><main id="main">x</main></body></html>'
    result, _ = ensure_site_navigation(bare, PAGES[:2], "about")
    assert result.index("Skip</a>") < result.index('aria-label="사이트 페이지"') < result.index("<main")
    assert '<a href="about.html" aria-current="page">About</a>' in result


def test_a_partial_list_navigation_gets_only_the_missing_items() -> None:
    html = '<html><body><header><nav><ul><li><a href="about.html" aria-current="page">About</a></li><li><a href="index.html">Home</a></li></ul></nav></header><main>x</main></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES, "about")

    assert repairs and "existing navigation" in repairs[0]
    assert result.count("<nav") == 1 and result.count('aria-current="page"') == 1
    assert result.count('href="index.html"') == 1 and result.count('href="contact.html"') == 1
    assert '<li><a href="contact.html">Contact</a></li></ul></nav>' in result


def test_a_partial_flat_navigation_gets_anchors_with_the_last_class() -> None:
    html = '<html><body><nav><a href="about.html">About</a><a class="nav-link" href="index.html">Home</a></nav><main>x</main></body></html>'

    result, _ = ensure_site_navigation(html, PAGES, "about")

    assert result.count("<nav") == 1
    assert '<a class="nav-link" href="index.html">Home</a><a href="contact.html" class="nav-link">Contact</a></nav>' in result


def test_a_navigation_without_sibling_links_still_gets_a_new_one() -> None:
    html = '<html><body><header><nav><a href="#top">Top</a></nav></header><main>x</main></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES, "index")

    assert repairs and "new site navigation" in repairs[0]
    assert result.count("<nav") == 2 and 'aria-label="사이트 페이지"' in result


def test_an_unquoted_href_counts_as_linked() -> None:
    html = '<html><body><nav><a href=index.html>Home</a><a href=./about.html#top>About</a><a href=contact.html>Contact</a></nav></body></html>'

    assert ensure_site_navigation(html, PAGES, "index") == (html, [])


def test_missing_links_go_next_to_the_top_level_anchors_not_into_a_dropdown() -> None:
    html = '<html><body><nav><a href="index.html">Home</a><a href="contact.html">Contact</a><a href="#more">More</a><ul class="sub"><li><a href="#x">X</a></li></ul></nav></body></html>'

    result, _ = ensure_site_navigation(html, PAGES + (BLOG,), "about")

    assert '<a href="contact.html">Contact</a><a href="blog.html">Blog</a><a href="#more">' in result
    assert result.count("<nav") == 1 and result.count("<ul") == 1


def test_missing_links_join_the_main_list_and_not_a_trailing_social_list() -> None:
    html = '<html><body><nav><ul><li><a href="index.html">Home</a></li><li><a href="contact.html">Contact</a></li><li><a href="#x">X</a></li></ul><ul class="social"><li><a href="#gh">GitHub</a></li></ul></nav></body></html>'

    result, _ = ensure_site_navigation(html, PAGES, "contact")

    assert '<li><a href="index.html">Home</a></li><li><a href="about.html">About</a></li><li><a href="contact.html">Contact</a></li><li><a href="#x">X</a></li></ul><ul class="social"><li><a href="#gh">GitHub</a></li></ul></nav>' in result
    assert result.count("<nav") == 1


def test_every_navigation_with_a_sibling_link_gets_its_own_missing_links() -> None:
    html = '<html><body><nav id="d"><a href="contact.html">Contact</a><a href="index.html">Home</a></nav><nav id="m"><a href="contact.html">Contact</a><a href="about.html">About</a></nav></body></html>'

    result, _ = ensure_site_navigation(html, PAGES + (BLOG,), "contact")

    assert result.count("<nav") == 2
    assert '<nav id="d"><a href="contact.html">Contact</a><a href="index.html">Home</a><a href="about.html">About</a><a href="blog.html">Blog</a></nav>' in result
    assert '<nav id="m"><a href="contact.html">Contact</a><a href="about.html">About</a><a href="index.html">Home</a><a href="blog.html">Blog</a></nav>' in result


def test_the_list_item_and_anchor_classes_are_copied() -> None:
    html = '<html><body><nav><ul><li class="item"><a href="about.html">About</a></li><li class="item"><a class="link" href="index.html">Home</a></li></ul></nav></body></html>'

    result, _ = ensure_site_navigation(html, PAGES, "about")

    assert '<li class="item"><a class="link" href="index.html">Home</a></li><li class="item"><a href="contact.html" class="link">Contact</a></li></ul>' in result


def test_a_sibling_anchor_without_a_closing_tag_does_not_raise() -> None:
    html = '<html><body><nav><a href="about.html">About</a><a href="index.html">Home</nav><main>x</main></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES, "about")

    assert repairs and 'aria-label="사이트 페이지"' in result


def test_an_aria_current_anchor_counts_as_the_link_to_the_current_page() -> None:
    html = '<html><body><header><nav><ul><li><a href="#" aria-current="page">About</a></li><li><a href="projects.html">Projects</a></li><li><a href="#contact">Contact</a></li></ul></nav></header><main>x</main></body></html>'
    pages = (SitePage("about", "About", False), SitePage("projects", "Projects", False), SitePage("index", "Home", True))

    result, repairs = ensure_site_navigation(html, pages, "about")

    assert repairs and "existing navigation" in repairs[0]
    assert result.count("<nav") == 1 and result.count('aria-current="page"') == 1
    assert result.count('href="projects.html"') == 1 and result.count('href="index.html"') == 1
    assert '<li><a href="projects.html">Projects</a></li><li><a href="index.html">Home</a></li><li><a href="#contact">' in result


def test_a_breadcrumb_and_a_pager_are_left_alone_when_the_site_menu_is_complete() -> None:
    html = '<html><body><header><nav><a href="index.html">Home</a><a href="about.html">About</a><a href="contact.html">Contact</a></nav></header><nav class="crumbs"><a href="index.html">Home</a> / About</nav><nav class="pager"><a href="contact.html">Next</a></nav></body></html>'

    assert ensure_site_navigation(html, PAGES, "about") == (html, [])


def test_a_complete_menu_with_a_standard_breadcrumb_list_is_left_alone() -> None:
    html = '<html><body><header><nav><a href="index.html">Home</a><a href="about.html">About</a><a href="contact.html">Contact</a></nav></header><nav aria-label="Breadcrumb"><ol><li><a href="index.html">Home</a></li><li><a href="about.html" aria-current="page">About</a></li></ol></nav></body></html>'

    assert ensure_site_navigation(html, PAGES, "about") == (html, [])


def test_a_pager_is_skipped_and_the_missing_page_goes_into_the_header_navigation() -> None:
    work = SitePage("work", "Work", False)
    html = '<html><body><header><nav><a href="index.html">Home</a><a href="about.html" aria-current="page">About</a><a href="work.html">Work</a></nav></header><nav class="pager"><a href="index.html">Prev</a><a href="work.html">Next</a></nav></body></html>'

    result, _ = ensure_site_navigation(html, PAGES + (work,), "about")

    assert '<a href="work.html">Work</a><a href="contact.html">Contact</a></nav></header>' in result
    assert '<nav class="pager"><a href="index.html">Prev</a><a href="work.html">Next</a></nav>' in result and result.count("contact.html") == 1


def test_a_breadcrumb_labelled_navigation_is_not_extended() -> None:
    html = '<html><body><header><nav aria-label="Breadcrumb"><a href="index.html">Home</a><a href="about.html" aria-current="page">About</a></nav></header></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES, "about")

    assert repairs and "new site navigation" in repairs[0]
    assert result.count("<nav") == 2 and result.count('aria-current="page"') == 1


def test_a_lone_breadcrumb_is_not_extended_and_the_page_gets_a_new_navigation() -> None:
    html = '<html><body><header><nav class="crumbs"><a href="index.html">Home</a> / About</nav></header><main>x</main></body></html>'

    result, repairs = ensure_site_navigation(html, PAGES, "about")

    assert repairs and "new site navigation" in repairs[0]
    assert '<nav class="crumbs"><a href="index.html">Home</a> / About</nav>' in result and result.count("<nav") == 2


def test_a_link_inside_a_dropdown_item_puts_new_items_after_the_top_level_item() -> None:
    html = '<html><body><nav><ul><li class="top"><a href="index.html">Home</a></li><li class="top"><a href="#w">Work</a><ul><li><a href="contact.html">Contact</a></li></ul></li><li><a href="#z">Z</a></li></ul></nav></body></html>'

    result, _ = ensure_site_navigation(html, PAGES + (BLOG,), "about")

    assert '<ul><li><a href="contact.html">Contact</a></li></ul></li><li class="top"><a href="blog.html">Blog</a></li><li><a href="#z">' in result


def test_a_new_navigation_does_not_repeat_an_existing_aria_current() -> None:
    html = '<html><body><header><nav><a href="#top" aria-current="page">Top</a></nav></header><main>x</main></body></html>'

    result, _ = ensure_site_navigation(html, PAGES, "index")

    assert 'aria-label="사이트 페이지"' in result and result.count('aria-current="page"') == 1
    assert '<a href="index.html">Home</a>' in result


def test_the_generation_rules_list_the_site_pages_only_for_a_multi_page_site(tmp_path: Path) -> None:
    engine = IterationEngine(config=_config(), designer=None, generator=None, evaluator=None)
    page = _page(tmp_path)

    assert not any("Site pages" in rule for rule in engine._build_generation_rules(page))

    rules = engine._build_generation_rules(_with_pages(page))
    assert any("about.html (About)" in rule and "index.html (Home, entry)" in rule for rule in rules)


def _with_pages(page):
    from dataclasses import replace

    return replace(page, site_pages=PAGES)


def test_the_engine_publishes_the_page_with_links_to_its_siblings(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": SimpleNamespace(valid=True, errors=[], warnings=[]))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    config = config.model_copy(update={"pipeline": config.pipeline.model_copy(update={"max_iterations": 1, "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})})})
    generator = _HtmlGenerator(["<html><body><header><h1>Site</h1></header><main><p>x</p></main></body></html>"])
    engine = IterationEngine(config=config, designer=_SpecDesigner(), generator=generator, evaluator=_RecordingEvaluator([_evaluation(7.0)]))

    results = engine.run_pages([_with_pages(_page(tmp_path))])

    assert 'href="about.html"' in results[0].html and 'href="contact.html"' in results[0].html
    assert 'href="about.html"' in (tmp_path / "index.html").read_text(encoding="utf-8")


def test_prepared_pages_carry_the_site_page_list_and_entry_only_input_carries_none(tmp_path: Path) -> None:
    from test_site_plan import _prepare

    pages, _ = _prepare(tmp_path / "site", "low", "site", None)
    assert [(item.file, item.is_entry) for item in pages[0].site_pages] == [("index.html", True), ("about.html", False), ("history.html", False)]
    assert all(page.site_pages == pages[0].site_pages for page in pages)

    pages, _ = _prepare(tmp_path / "entry", "low", "entry", None)
    assert len(pages) == 1 and pages[0].site_pages == ()
