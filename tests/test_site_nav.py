from pathlib import Path

from test_hill_climbing import _config, _evaluation, _HtmlGenerator
from test_iteration_brief import _RecordingEvaluator, _SpecDesigner, _page
from wra.core.iteration import IterationEngine
from wra.core.preparation import SitePage
from wra.core.site_nav import ensure_site_navigation

PAGES = (SitePage("index", "Home", True), SitePage("about", "About", False), SitePage("contact", "Contact", False))
FULL = '<html><body><header><nav><a href="index.html">Home</a><a href="./about.html#top">About</a><a href="/contact.html?x=1">Contact</a></nav></header><main>x</main></body></html>'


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
