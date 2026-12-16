from dataclasses import replace
from pathlib import Path

from test_hill_climbing import _config, _evaluation, _HtmlGenerator
from test_iteration_brief import _RecordingEvaluator, _SpecDesigner, _page
from wra.core.iteration import IterationEngine, _PageRun, _assign_brief_facts, _site_brief_findings, _site_facts_kwargs
from wra.core.output import OutputManager
from wra.validator.brief_facts import MISSING_BRIEF_FACT_PREFIX, brief_fact_sections
from wra.validator.html import HTMLValidationResult

URL = "https://github.com/name0825/homelab"
BRIEF = f"# Profile\n\n## About\n\n- Backend developer\n\n## Projects\n\n- Home Lab {URL}\n"
LIVE = f'<html><body><a href="{URL}">Home Lab</a></body></html>'
TEXT = f"<html><body><p>Home Lab {URL}</p><a href=\"#\">Home Lab</a></body></html>"
DEAD = '<html><body><p>Backend developer</p><a href="#">Home Lab</a></body></html>'


def _pages(tmp_path: Path, brief: str = BRIEF):
    index = replace(_page(tmp_path, brief=""), site_brief=brief)
    projects = replace(_page(tmp_path, brief="", is_entry=False), slug="projects", relative="projects.html", data_dir=tmp_path / "data" / "projects", site_brief=brief)
    return [index, projects]


def test_a_url_shown_only_as_text_or_a_dead_anchor_on_every_page_is_missing(tmp_path: Path) -> None:
    findings = _site_brief_findings(_pages(tmp_path), {"index": TEXT, "projects": DEAD}, "madmax")

    assert [finding for finding in findings if URL in finding]


def test_a_url_linked_on_one_page_only_counts_for_the_site(tmp_path: Path) -> None:
    assert not [finding for finding in _site_brief_findings(_pages(tmp_path), {"index": DEAD, "projects": LIVE}, "madmax") if URL in finding]


def test_an_item_present_on_the_second_page_only_counts_for_the_site(tmp_path: Path) -> None:
    pages = _pages(tmp_path, "## About\n\n- Backend developer\n")

    assert _site_brief_findings(pages, {"index": "<p>hello</p>", "projects": "<p>Backend developer</p>"}, "madmax") == []
    assert _site_brief_findings(pages, {"index": "<p>hello</p>", "projects": "<p>world</p>"}, "madmax")


def test_enforced_coverage_or_no_site_brief_checks_nothing(tmp_path: Path) -> None:
    assert _site_brief_findings(_pages(tmp_path), {"index": TEXT, "projects": DEAD}, "low") == []
    assert _site_brief_findings(_pages(tmp_path, ""), {"index": TEXT, "projects": DEAD}, "madmax") == []


def test_a_brief_fact_names_the_heading_it_sits_under() -> None:
    findings = [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}", f"{MISSING_BRIEF_FACT_PREFIX}: item Nowhere"]

    assert brief_fact_sections(BRIEF, findings) == ["Projects", ""]


def test_a_missed_fact_goes_to_the_page_whose_name_matches_its_section(tmp_path: Path) -> None:
    states = [_PageRun(page=page) for page in _pages(tmp_path)]
    url = f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"
    stray = f"{MISSING_BRIEF_FACT_PREFIX}: item Backend developer"

    _assign_brief_facts(states, [url, stray])

    assert states[1].site_brief_findings == [url]
    assert states[0].site_brief_findings == [stray]


def test_a_single_page_or_a_clean_site_hands_over_no_site_facts(tmp_path: Path) -> None:
    state = _PageRun(page=_page(tmp_path))

    assert _site_facts_kwargs(state) == {}
    _assign_brief_facts([state], [])
    assert _site_facts_kwargs(state) == {}


def _site_manager(tmp_path: Path) -> OutputManager:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index", "about"])
    return manager


def _score(manager: OutputManager, iteration: int, score: float) -> None:
    for slug in ("index", "about"):
        manager.save_iteration(iteration=iteration, slug=slug, html=f"<html>{slug} {iteration}</html>", score=score, floor_violations=[])
    manager.complete_iteration(iteration)


def test_a_site_round_missing_a_brief_fact_loses_to_one_that_keeps_it_and_the_floor_is_not_met(tmp_path: Path) -> None:
    import json

    manager = _site_manager(tmp_path)
    manager.shared_source_validator = lambda html: [] if "index 1" in html["index"] else [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]
    _score(manager, 1, 7)
    _score(manager, 2, 9)

    assert manager.site_iteration == 1
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["floor_met"] is True
    manager.replace_best_html("index", "<html>changed</html>", [])
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["floor_met"] is False


class _SiteSpyGenerator(_HtmlGenerator):
    def __init__(self, pages) -> None:
        super().__init__(pages)
        self.facts: list = []

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, missing_brief_facts=None, defect_history=None):
        self.facts.append(missing_brief_facts)
        return super().generate(features, design_spec, generation_rules, model, think, timeout, asset_root, preserve_facts)


def test_a_site_fact_missed_by_every_page_reaches_the_owning_pages_next_generation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    config = config.model_copy(update={
        "pipeline": config.pipeline.model_copy(update={"max_iterations": 2, "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})}),
        "content": config.content.model_copy(update={"freedom": "madmax"}),
    })
    generator = _SiteSpyGenerator([DEAD])
    engine = IterationEngine(config=config, designer=_SpecDesigner(), generator=generator, evaluator=_RecordingEvaluator([_evaluation(7.0)] * 4))

    engine.run_pages(_pages(tmp_path))

    assert generator.facts[:2] == [None, None]
    assert generator.facts[2] is None
    assert [fact["restore_as"] for fact in generator.facts[3]] == [f'<a href="{URL}">']
