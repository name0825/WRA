import importlib.util
import io
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage

from wra.analyzer.analyzer import HTMLAnalyzer
from wra.analyzer.dom_augment import _trim_known, merge_rendered_dom, needs_dom_augmentation
from wra.analyzer.vision import SOURCE_PREVIEW_PREFIX
from wra.core.inputs import discover
from wra.core.models import BusinessInfo, Button, FeatureModel, Heading, Image, Link, Section, Video, WRAConfig
from wra.core.preparation import InputPreparer
from wra.designer.site_plan import SitePlan, SitePlanPage
from wra.validator.dates import find_dropped_dates
from wra.validator.quantities import find_dropped_questions
from support import sample_config_data

THIN_SHELL = '<html><head><title>Shell</title></head><body><div id="app"></div><script>var a = 1;</script></body></html>'
RENDERED = (
    '<html><head><title>Shell</title></head><body><div id="app"><h2>Rendered Title</h2>'
    '<p>Injected paragraph</p><img src="assets/hero.png" alt="Hero image"></div></body></html>'
)


def _features(**text) -> FeatureModel:
    features = FeatureModel()
    features.content.text = [text["text"]] if "text" in text else []
    return features


@pytest.mark.parametrize(
    "html, text, expected",
    [
        ("<body><script>x()</script></body>", "x" * 300, False),
        ("<body><p>short</p></body>", "short", False),
        ("<body><script>x()</script></body>", "short", True),
        ('<body><SCRIPT src="app.js"></SCRIPT></body>', "short", True),
        ('<script type="application/ld+json">{}</script>', "short", False),
        ('<script type="importmap">{}</script>', "short", False),
        ('<script type="application/json">{}</script><script>x()</script>', "short", True),
    ],
    ids=["thick-text", "no-script", "inline-script", "src-script", "ld-json-only", "importmap-only", "json-then-real-script"],
)
def test_trigger_table(html: str, text: str, expected: bool) -> None:
    assert needs_dom_augmentation(html, _features(text=text), 200) is expected


def _static() -> FeatureModel:
    features = FeatureModel()
    features.metadata.title = "Static Title"
    features.content.headings = [Heading(level=1, text="Welcome Home")]
    features.content.paragraphs = ["Call us at 02-123-4567 today"]
    features.content.text = ["Welcome Home Call us at 02-123-4567 today"]
    features.content.buttons = [Button(text="Join", href="join.html")]
    features.media.images = [Image(src="assets/old.png", alt="Old")]
    features.media.urls = ["assets/old.png"]
    features.business = BusinessInfo(phone=["02-123-4567"], contact=["02-123-4567"], address="Seoul")
    features.requirements.must_preserve = ["Welcome Home", "Join", "Old"]
    return features


def test_merge_only_appends_and_never_changes_static_values() -> None:
    static = _static()
    before = static.model_copy(deep=True)
    dom = FeatureModel()
    dom.metadata.title = "Changed"
    dom.content.headings = [Heading(level=1, text="Welcome Home"), Heading(level=2, text="Rendered Title")]
    dom.content.paragraphs = ["Call us at 02-123-4567 today", "Injected paragraph"]
    dom.business = BusinessInfo(phone=["02-123-4567", "031-999-0000"], contact=["031-999-0000"], address="Busan", company_name="Other")
    dom.structure.footer = True

    added = merge_rendered_dom(static, dom, set())

    assert static.metadata.title == "Static Title"
    assert static.content.headings[:1] == before.content.headings
    assert [h.text for h in static.content.headings] == ["Welcome Home", "Rendered Title"]
    assert static.content.paragraphs == ["Call us at 02-123-4567 today", "Injected paragraph"]
    assert static.content.text[0] == before.content.text[0]
    assert static.content.text[1:] == ["Rendered Title Injected paragraph"]
    assert static.business.phone == ["02-123-4567", "031-999-0000"]
    assert static.business.contact == ["02-123-4567", "031-999-0000"]
    assert static.business.address == "Seoul"
    assert static.business.company_name is None
    assert static.structure.footer is True
    assert static.requirements.must_preserve == ["Welcome Home", "Join", "Old", "Rendered Title"]
    assert added == 4


def test_rendered_body_text_adds_only_units_missing_from_the_static_body() -> None:
    static = FeatureModel()
    static.content.text = ["Home About Contact Copyright 2026 Acme Inc"]
    dom = FeatureModel()
    dom.content.text = ["Home About Contact Open on 2026-12-20 at noon Copyright 2026 Acme Inc"]

    added = merge_rendered_dom(static, dom, set())

    assert static.content.text == ["Home About Contact Copyright 2026 Acme Inc", "Open on 2026-12-20 at noon"]
    assert added == 1


def test_merge_skips_duplicates_counters_and_present_text() -> None:
    static = _static()
    dom = FeatureModel()
    dom.content.paragraphs = ["Slide one text", "Slide one text", "37", "12,000 %", "x", "welcome   HOME"]
    dom.content.lists = [["Alpha item", "Alpha item", "99"], ["Slide one text"]]

    added = merge_rendered_dom(static, dom, set())

    assert static.content.paragraphs == ["Call us at 02-123-4567 today", "Slide one text"]
    assert static.content.lists == [["Alpha item"]]
    assert added == 2


def test_merge_buttons_links_sections_and_forms_by_identity() -> None:
    static = _static()
    static.content.links = [Link(text="Home", href="index.html")]
    dom = FeatureModel()
    dom.content.buttons = [Button(text="Join", href="join.html"), Button(text="Join", href="other.html"), Button(text="  ")]
    dom.content.links = [Link(text="Home", href="index.html"), Link(text="Blog", href="blog.html")]
    dom.structure.sections = [Section(tag="section", text="Fresh section text")]

    added = merge_rendered_dom(static, dom, set())

    assert [(b.text, b.href) for b in static.content.buttons] == [("Join", "join.html"), ("Join", "other.html")]
    assert [(l.text, l.href) for l in static.content.links] == [("Home", "index.html"), ("Blog", "blog.html")]
    assert [s.text for s in static.structure.sections] == ["Fresh section text"]
    assert added == 3
    assert static.requirements.must_preserve.count("Join") == 1


def test_rendered_tables_extend_existing_rows_and_preserve_distinct_tables_with_the_same_header() -> None:
    static = FeatureModel()
    static.content.tables = [[["Class", "Price"]], [["Day", "Hours"]]]
    dom = FeatureModel()
    dom.content.tables = [
        [["Class", "Price"], ["Sunday", "$25"]],
        [["Day", "Hours"]],
        [["Day", "Hours"], ["Saturday", "9 to 5"]],
    ]

    merge_rendered_dom(static, dom, set())
    merge_rendered_dom(static, dom, set())

    assert static.content.tables == dom.content.tables


def test_merge_sections_keep_only_text_missing_from_static() -> None:
    static = _static()
    static.structure.sections = [Section(tag="section", text="Welcome Home Call us at 02-123-4567 today")]
    dom = FeatureModel()
    dom.content.paragraphs = ["Injected paragraph"]
    dom.structure.sections = [
        Section(tag="section", text="Welcome Home Call us at 02-123-4567 today. Injected paragraph. Extra offer"),
        Section(tag="section", text="Welcome Home Call us at 02-123-4567 today. Injected paragraph."),
        Section(tag="section", text="Welcome Home"),
    ]

    merge_rendered_dom(static, dom, set())

    assert [section.text for section in static.structure.sections] == ["Welcome Home Call us at 02-123-4567 today", "Extra offer"]


def test_trim_known_only_cuts_at_sentence_boundaries() -> None:
    assert _trim_known("Free parking is not available", ["is not available"]) == "Free parking is not available"
    assert _trim_known("Open 9 to 6 Monday to Friday", ["Monday to Friday"]) == "Open 9 to 6 Monday to Friday"
    assert _trim_known("Open 9 to 6. Monday to Friday", ["Monday to Friday"]) == "Open 9 to 6."
    assert _trim_known("Monday to Friday. Open 9 to 6", ["Monday to Friday"]) == "Open 9 to 6"
    assert _trim_known("Monday to Friday open", ["Monday to Friday"]) == "Monday to Friday open"
    assert _trim_known("Price is 3.5 million won here", ["price is 3"]) == "Price is 3.5 million won here"
    assert _trim_known("Total 3.5 million won", ["total 3", "5 million won"]) == "Total 3.5 million won"


def test_merge_sections_never_splice_short_known_texts_out_of_a_sentence() -> None:
    static = _static()
    static.content.tables = [[["No", "10"]]]
    static.content.links = [Link(text="Menu", href="menu.html")]
    dom = FeatureModel()
    dom.structure.sections = [
        Section(tag="section", text="No parking on Sunday. Open 10 am"),
        Section(tag="section", text="Our menu changes daily"),
    ]

    merge_rendered_dom(static, dom, set())

    assert [section.text for section in static.structure.sections] == ["No parking on Sunday. Open 10 am", "Our menu changes daily"]


def test_merge_media_only_keeps_known_assets() -> None:
    static = _static()
    dom = FeatureModel()
    dom.media.images = [
        Image(src="assets/old.png"),
        Image(src="./assets/new.png?v=2", alt="New photo"),
        Image(src="data:image/png;base64,AAAA"),
        Image(src="https://example.com/a.png"),
        Image(src="//cdn.example.com/a.png"),
        Image(src="file:///etc/x.png"),
        Image(src="assets/unknown.png"),
    ]
    dom.media.videos = [Video(src="assets/clip.mp4"), Video(src="http://example.com/v.mp4")]

    added = merge_rendered_dom(static, dom, {"assets/old.png", "assets/new.png", "assets/clip.mp4"})

    assert [image.src for image in static.media.images] == ["assets/old.png", "./assets/new.png?v=2"]
    assert [video.src for video in static.media.videos] == ["assets/clip.mp4"]
    assert static.media.urls == ["assets/old.png", "./assets/new.png?v=2", "assets/clip.mp4"]
    assert "New photo" in static.requirements.must_preserve
    assert added == 2


def test_merge_takes_contact_data_when_static_business_is_missing() -> None:
    static = FeatureModel()
    dom = FeatureModel()
    dom.business = BusinessInfo(email=["a@b.co"], contact=["a@b.co"], address="Seoul", company_name="Other", cta=["Go"])

    assert merge_rendered_dom(static, dom, set()) == 2
    assert static.business.email == ["a@b.co"]
    assert static.business.address is None
    assert static.business.company_name is None
    assert static.business.cta == []


def _config(**input_overrides) -> WRAConfig:
    data = sample_config_data()
    data["input"] = {**data.get("input", {}), **input_overrides}
    data["input"]["vision"] = {**data["input"].get("vision", {}), "enabled": False}
    return WRAConfig.model_validate(data)


def _png(path: Path) -> None:
    buffer = io.BytesIO()
    PILImage.new("RGB", (8, 8), (200, 30, 30)).save(buffer, format="PNG")
    path.write_bytes(buffer.getvalue())


def _site(root: Path, page_html: str) -> Path:
    (root / "img").mkdir(parents=True)
    (root / "index.html").write_text(page_html, encoding="utf-8")
    _png(root / "img" / "hero.png")
    return root


def _prepare(tmp_path: Path, page_html: str, **input_overrides):
    root = _site(tmp_path / "input", page_html)
    config = _config(**input_overrides)
    bundle = discover(root, entry=config.input.entry, asset_directory=config.input.asset_directory)
    pages = InputPreparer(config=config, analyzer=HTMLAnalyzer(None)).prepare(bundle, tmp_path / "run")
    return pages[0].features


def test_preparer_appends_rendered_items(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []

    def fake_render(html, asset_root, browser_config):
        calls.append(html)
        return RENDERED

    monkeypatch.setattr("wra.core.preparation.render_source_dom", fake_render)
    features = _prepare(tmp_path, THIN_SHELL)

    assert len(calls) == 1
    assert [heading.text for heading in features.content.headings] == ["Rendered Title"]
    assert features.content.paragraphs == ["Injected paragraph"]
    assert [image.src for image in features.media.images] == ["assets/hero.png"]
    assert features.metadata.title == "Shell"


def test_preparer_does_not_rewrite_delivered_paths_again(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "input"
    (root / "img").mkdir(parents=True)
    page_html = '<html><head><title>Shell</title></head><body><img src="img/logo.png" alt="Static logo"><div id="app"></div><script>var a = 1;</script></body></html>'
    (root / "index.html").write_text(page_html, encoding="utf-8")
    _png(root / "img" / "logo.png")
    _png(root / "logo.png")
    config = _config()
    bundle = discover(root, entry=config.input.entry, asset_directory=config.input.asset_directory)
    delivered = bundle.render_map["img/logo.png"]
    other = bundle.render_map["logo.png"]
    assert delivered != other
    rendered = f'<html><body><img src="{delivered}" alt="Static logo"><div id="app"><p>Injected paragraph</p></div></body></html>'
    monkeypatch.setattr("wra.core.preparation.render_source_dom", lambda *args: rendered)

    features = InputPreparer(config=config, analyzer=HTMLAnalyzer(None)).prepare(bundle, tmp_path / "run")[0].features

    assert [image.src for image in features.media.images] == [delivered]
    assert features.content.paragraphs == ["Injected paragraph"]
    assert "Static logo" in features.requirements.must_preserve


def test_prepared_facts_include_generic_rendered_text_and_preserve_original(tmp_path: Path, monkeypatch) -> None:
    rendered = '<html><body><main><div>Open on 2026-12-20</div><details><summary>When do doors open?</summary>At noon.</details></main></body></html>'
    monkeypatch.setattr("wra.core.preparation.render_source_dom", lambda *args: rendered)
    root = _site(tmp_path / "input", THIN_SHELL)
    page, = InputPreparer(_config(), HTMLAnalyzer(None)).prepare(discover(root), tmp_path / "run")

    assert "Open on 2026-12-20" in " ".join(page.features.content.text)
    assert (page.data_dir / "original.html").read_text(encoding="utf-8") == THIN_SHELL
    assert page.html == THIN_SHELL
    assert (page.data_dir / "fact_source.html").read_text(encoding="utf-8") == page.fact_source_html
    assert find_dropped_dates("", page.fact_source_html)
    assert find_dropped_questions("", page.fact_source_html)


def test_shared_and_exclusive_fact_sources_follow_site_plan(tmp_path: Path) -> None:
    shared = "<html><body><p>Opens on 2026-12-20.</p></body></html>"
    exclusive = "<html><body><p>Closing date 2026-12-30.</p></body></html>"
    root = _site(tmp_path / "input", shared)
    (root / "dates.html").write_text(exclusive, encoding="utf-8")
    config = _config(mode="site")
    config = config.model_copy(update={"content": config.content.model_copy(update={"freedom": "madmax"})})
    plan = SitePlan(pages=[
        SitePlanPage(slug="index", sources=["index"], entry=True),
        SitePlanPage(slug="calendar", sources=["dates", "index"]),
    ])
    preparer = InputPreparer(config, HTMLAnalyzer(None), site_planner=SimpleNamespace(plan=lambda _: plan))

    first, second = preparer.prepare(discover(root), tmp_path / "run")

    assert first.fact_source_html == ""
    assert first.shared_fact_sources == second.shared_fact_sources
    assert [(slug, html) for slug, html, _ in first.shared_fact_sources] == [("index", shared)]
    assert second.fact_source_html == exclusive
    assert (first.data_dir / "fact_source.html").read_text(encoding="utf-8") == ""
    assert (second.data_dir / "original.html").read_text(encoding="utf-8") == exclusive


@pytest.mark.parametrize("failure", ["none", "raise"])
def test_preparer_keeps_static_result_when_render_fails(tmp_path: Path, monkeypatch, caplog, failure: str) -> None:
    def fake_render(html, asset_root, browser_config):
        if failure == "raise":
            raise RuntimeError("boom")
        return None

    monkeypatch.setattr("wra.core.preparation.render_source_dom", fake_render)
    with caplog.at_level(logging.WARNING, logger="wra.core.preparation"):
        features = _prepare(tmp_path / "a", THIN_SHELL)
    monkeypatch.setattr("wra.core.preparation.render_source_dom", lambda *args: pytest.fail("flag off must not render"))
    baseline = _prepare(tmp_path / "b", THIN_SHELL, augment_rendered_dom=False)

    assert features.model_dump_json() == baseline.model_dump_json()
    assert any("keeping static result" in record.getMessage() for record in caplog.records)


def test_untriggered_pages_are_identical_and_never_render(tmp_path: Path, monkeypatch) -> None:
    thick = "<html><head><title>T</title></head><body><p>" + "word " * 100 + "</p><script>x()</script></body></html>"
    plain = "<html><head><title>T</title></head><body><p>hi</p></body></html>"
    monkeypatch.setattr("wra.core.preparation.render_source_dom", lambda *args: pytest.fail("must not render"))
    for index, html in enumerate((thick, plain)):
        on = _prepare(tmp_path / f"on{index}", html)
        off = _prepare(tmp_path / f"off{index}", html, augment_rendered_dom=False)
        assert on.model_dump_json() == off.model_dump_json()


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="Playwright is not installed")
def test_real_browser_captures_script_built_content(tmp_path: Path) -> None:
    page_html = (
        '<html><head><title>SPA</title></head><body><div id="app"></div><script>'
        "setTimeout(()=>{app.innerHTML='<h2>Rendered Title</h2><p>Injected paragraph</p><div>Children enter free.</div><img src=\"img/hero.png\" alt=\"Hero\">'},50)"
        "</script></body></html>"
    )
    features = _prepare(tmp_path, page_html)

    assert [heading.text for heading in features.content.headings] == ["Rendered Title"]
    assert features.content.paragraphs == ["Injected paragraph"]
    assert [image.src for image in features.media.images] == ["assets/hero.png"]
    assert list((tmp_path / "run").glob(SOURCE_PREVIEW_PREFIX + "*")) == []
    assert "Children enter free." in " ".join(features.content.text)
