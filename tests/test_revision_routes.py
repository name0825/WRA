import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from support import sample_config_data
from test_generator import make_spec
from test_hill_climbing import FULL, PHONE, RESTRUCTURED, _HtmlGenerator, _NoteDesigner, _ScriptedEvaluator, _config, _evaluation, _refining_engine, _result, _state
from wra.browser.models import BrowserCraftMeasurements, BrowserEvaluationResult, BrowserViewportResult, ContrastFailure, MobileMenuProbe
from wra.validator.adherence import ROLE_PREFIX
from wra.core.iteration import IterationEngine, _adherence_findings, _brief_fact_findings, _dropped_source_facts, _focus_dimensions, _invented_form_findings, _link_target_findings, _restorable_dates, _source_fact_loss_findings, collect_content_findings, find_broken_anchors, find_browser_errors, find_refinable_browser_defects, find_refinable_craft_defects, find_syntax_defects, find_visual_defects
from wra.validator.dates import MISPAIRED_DATE_PREFIX
from wra.core.models import EvaluationResult, FeatureModel, WRAConfig
from wra.validator.html import HTMLValidationResult
from wra.core.output import OutputManager
from wra.core.preparation import PreparedPage
from wra.generator.generator import GeneratorContextError


def _based(weak: dict | None = None, overall: float = 8.0, first: float | None = None, **fields):
    state = _state()
    base = SimpleNamespace(iteration=2, evaluation=_evaluation(overall, **(weak or {})), browser=BrowserEvaluationResult(enabled=False), html="<html></html>", design_spec=None)
    state.best = state.base = base
    state.results = {1: SimpleNamespace(iteration=1, evaluation=_evaluation(first if first is not None else overall)), 2: base}
    for name, value in fields.items():
        setattr(state, name, value)
    return state


def _route(state, **revision):
    return _refining_engine(**revision)._choose_route(state)[0]


def test_auto_refines_a_weakness_a_local_edit_reaches_and_edits_a_structural_one():
    assert _route(_based({"readability": 3.0})) == "refine"
    assert _route(_based({"visual_hierarchy": 3.0})) == "edit"


def test_auto_redesigns_after_a_hard_regression_on_a_base_with_violations_or_after_stalls_but_never_when_stalls_are_off():
    violating = _created_based({"readability": 3.0}, hard_regression="score_drop")
    violating.base.floor_violations = ["no phone"]
    assert _route(violating) == "redesign"
    assert _route(_based({"readability": 3.0}, stalled=2)) == "redesign"
    assert _route(_based({"readability": 3.0}, stalled=1)) == "refine"
    assert _route(_based({"readability": 3.0}, stalled=5), redesign_after_stalls=0) == "refine"


def _created_based(*args, **fields):
    state = _based(*args, **fields)
    state.page = replace(state.page, created=True)
    return state


def test_a_hard_regression_on_a_floor_clean_base_of_a_created_page_is_revised_locally():
    assert _route(_created_based({"readability": 3.0}, hard_regression="score_drop")) == "refine"
    assert _route(_created_based({"visual_hierarchy": 3.0}, hard_regression="floor_violations")) == "edit"


def test_a_source_page_still_redesigns_after_a_hard_regression():
    assert _route(_based({"readability": 3.0}, hard_regression="score_drop")) == "redesign"


def test_a_floor_clean_base_with_a_hard_regression_still_redesigns_for_a_poor_first_page_or_stalls():
    state = _created_based(first=5.9, hard_regression="score_drop")
    state.best = state.base = state.results[1]
    assert _route(state) == "redesign"
    assert _route(_created_based({"readability": 3.0}, stalled=2, hard_regression="score_drop")) == "redesign"
    assert _route(_created_based({"readability": 3.0}, stalled=1, hard_regression="score_drop")) == "refine"


def test_shared_findings_outrank_a_floor_clean_base_with_a_hard_regression():
    assert _route(_created_based({"readability": 3.0}, hard_regression="score_drop", shared_findings=["missing: x"])) == "redesign"


def test_auto_redesigns_only_when_the_first_page_is_two_below_the_threshold():
    state = _based(first=5.9)
    state.best = state.base = state.results[1]
    assert _route(state) == "redesign"
    assert _route(_based({"readability": 3.0}, first=6.1)) == "refine"


def test_the_first_page_rule_ends_once_a_later_page_is_the_base():
    engine = _refining_engine()
    state = _state()
    state.record(_result(1, _evaluation(5.9)))
    assert engine._choose_route(state)[0] == "redesign"
    second = _result(2, _evaluation(8.5))
    second.browser = BrowserEvaluationResult(enabled=False)
    state.record(second)
    assert state.base.iteration == 2
    assert engine._choose_route(state)[0] != "redesign"


@pytest.mark.parametrize("mode", ["refine", "edit", "redesign"])
def test_a_fixed_mode_keeps_its_route_on_structural_weakness_and_stalls(mode):
    state = _based({"visual_hierarchy": 3.0}, stalled=5, hard_regression="score_drop")
    assert _route(state, mode=mode) == mode


def test_there_is_an_initial_route_without_a_scored_base():
    assert _route(_state(), mode="edit") == "initial"


def test_a_non_improving_result_leaves_best_as_the_base():
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    state.record(_result(2, _evaluation(7.5)))
    assert (state.base.iteration, state.best.iteration, state.hard_regression, state.stalled) == (1, 1, None, 1)
    assert state.setback is not None
    state.record(_result(3, _evaluation(7.9)))
    assert state.base.iteration == 1
    state.record(_result(4, _evaluation(8.5)))
    assert (state.base.iteration, state.best.iteration) == (4, 4)
    assert state.setback is None


def test_an_adopted_result_that_is_also_a_hard_regression_becomes_the_base_and_reports_its_losses():
    state = _state()
    flawed = _result(1, _evaluation(6.0))
    flawed.floor_violations = ["no phone", "no email"]
    state.record(flawed)
    fixed = _result(2, _evaluation(7.0))
    assert state.record(fixed, regressions=["regression: source item no longer on the page: Web Design"])
    assert (state.best.iteration, state.base.iteration, state.hard_regression) == (2, 2, "regressions")
    assert state.setback["regressions"] == ["regression: source item no longer on the page: Web Design"]
    assert "adopted as the new best" in state.setback["instruction"] and "restore them" in state.setback["instruction"]
    assert "discarded" not in state.setback["instruction"]


def test_each_hard_regression_cause_keeps_the_previous_base():
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    state.record(_result(2, _evaluation(6.9)))
    assert (state.base.iteration, state.hard_regression) == (1, "score_drop")
    assert state.setback is not None
    state.record(_result(3, _evaluation(8.0)), regressions=["lost the phone"])
    assert (state.base.iteration, state.hard_regression) == (1, "regressions")
    worse = _result(4, _evaluation(8.0))
    worse.floor_violations = ["no phone"]
    state.record(worse)
    assert (state.base.iteration, state.hard_regression) == (1, "floor_violations")
    state.record(_result(5, None))
    assert (state.base.iteration, state.hard_regression) == (1, "unscored")


def test_pipeline_refine_is_rejected_with_the_migration_message():
    data = sample_config_data()
    data["pipeline"] = {**data["pipeline"], "refine": {"enabled": True}}
    with pytest.raises(ValueError, match="pipeline.refine was replaced by pipeline.revision"):
        WRAConfig.model_validate(data)


def test_the_default_revision_mode_is_auto():
    assert WRAConfig.model_validate(sample_config_data()).pipeline.revision.mode == "auto"


class _OverflowGenerator(_HtmlGenerator):
    def generate(self, *args, previous_html=None, **kwargs):
        if previous_html is not None:
            raise GeneratorContextError("too big")
        return super().generate(*args, **kwargs)


class _FailingRefiner:
    def refine(self, *args, **kwargs):
        raise RuntimeError("refiner failed")


class _ChangingDesigner(_NoteDesigner):
    def revise(self, *args, **kwargs):
        super().revise(*args, **kwargs)
        spec = make_spec()
        spec.design.concept = "Changed"
        return spec


def _run(tmp_path: Path, monkeypatch, mode: str, generator, refiner=None, evaluations=None, threshold: float = 99.0, page_html: str = "", created: bool = True, designer=None):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    monkeypatch.setattr(OutputManager, "_write_json", lambda self, path, value: path.write_text(json.dumps(value, ensure_ascii=False, default=lambda item: getattr(item, "__dict__", str(item))), encoding="utf-8"))
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": 2, "evaluation_threshold": threshold,
        "revision": config.pipeline.revision.model_copy(update={"mode": mode}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "all"}),
    })
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": False})})
    designer = designer or _NoteDesigner()
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=_ScriptedEvaluator(evaluations or [_evaluation(7.0), _evaluation(7.5)]), refiner=refiner)
    features = FeatureModel(business={"phone": [PHONE]})
    page = PreparedPage(slug="index", relative="index.html", html=page_html, features=features, run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=created)
    engine.run_pages([page])
    route = json.loads((tmp_path / "iterations" / "iter2" / "data" / "index" / "route.json").read_text(encoding="utf-8"))
    return route, designer


def test_an_edit_that_overflows_the_context_falls_back_to_redesign_and_records_it(tmp_path, monkeypatch, caplog):
    route, designer = _run(tmp_path, monkeypatch, "edit", _OverflowGenerator([FULL]))
    assert (route["path"], route["fallback"], route["base_iteration"]) == ("redesign", "context_overflow", 1)
    assert "variation_policy" not in designer.constraints[0]
    assert "variation_policy" in designer.constraints[1]
    assert any(record.levelname == "WARNING" and "context budget" in record.getMessage() for record in caplog.records)


def test_a_failed_refiner_falls_back_to_redesign_and_records_it(tmp_path, monkeypatch, caplog):
    route, _ = _run(tmp_path, monkeypatch, "refine", _HtmlGenerator([FULL]), refiner=_FailingRefiner())
    assert (route["path"], route["fallback"], route["refine_failed"]) == ("redesign", "refine_failed", True)
    assert any(record.levelname == "WARNING" and "Refinement failed" in record.getMessage() for record in caplog.records)


def test_variation_policy_goes_only_to_initial_and_redesign(tmp_path, monkeypatch):
    route, designer = _run(tmp_path, monkeypatch, "edit", _HtmlGenerator([FULL]))
    assert route["path"] == "edit" and route["fallback"] is None
    assert "variation_policy" not in designer.constraints[0]
    assert (tmp_path / "iterations" / "iter2" / "data" / "index" / "feedback.json").exists()


def test_every_iteration_records_its_ledger_and_only_revisions_keep_the_history(tmp_path, monkeypatch):
    _run(tmp_path, monkeypatch, "edit", _HtmlGenerator([FULL]))
    first = json.loads((tmp_path / "iterations" / "iter1" / "data" / "index" / "feedback.json").read_text(encoding="utf-8"))
    second = json.loads((tmp_path / "iterations" / "iter2" / "data" / "index" / "feedback.json").read_text(encoding="utf-8"))
    assert set(first) == {"ledger_after"} and all(entry["status"] == "new" for entry in first["ledger_after"])
    assert {"defect_history", "setback", "spec_changes", "ledger_after"} <= set(second) and second["ledger_after"] and all(entry["status"] == "persisting" for entry in second["ledger_after"])


def test_an_edit_the_router_aims_at_a_dimension_carries_that_dimension_and_its_score(tmp_path, monkeypatch):
    route, designer = _run(tmp_path, monkeypatch, "auto", _HtmlGenerator([FULL, RESTRUCTURED]), refiner=_FailingRefiner(), evaluations=[_evaluation(7.5, visual_hierarchy=4.5), _evaluation(7.5)], threshold=8.0, designer=_ChangingDesigner())
    assert route["path"] == "edit"
    assert designer.constraints[0]["focus_dimensions"] == [{"name": "visual_hierarchy", "score": 4.5}]


def test_an_edit_that_falls_back_to_redesign_drops_the_focus(tmp_path, monkeypatch):
    route, designer = _run(tmp_path, monkeypatch, "auto", _OverflowGenerator([FULL, RESTRUCTURED]), refiner=_FailingRefiner(), evaluations=[_evaluation(7.5, visual_hierarchy=4.5), _evaluation(7.5)], threshold=8.0, designer=_ChangingDesigner())
    assert (route["path"], route["fallback"]) == ("redesign", "context_overflow")
    assert "focus_dimensions" in designer.constraints[0] and "focus_dimensions" not in designer.constraints[1]


def test_a_fixed_edit_has_no_targeted_dimension(tmp_path, monkeypatch):
    route, designer = _run(tmp_path, monkeypatch, "edit", _HtmlGenerator([FULL]))
    assert route["path"] == "edit"
    assert "focus_dimensions" not in designer.constraints[0]


def test_redesign_and_refine_routes_carry_no_focus(tmp_path, monkeypatch):
    _, redesigned = _run(tmp_path, monkeypatch, "redesign", _HtmlGenerator([FULL]))
    assert "focus_dimensions" not in redesigned.constraints[0]
    _, refined = _run(tmp_path / "refine", monkeypatch, "auto", _HtmlGenerator([FULL]), refiner=_FailingRefiner(), evaluations=[_evaluation(7.5, readability=4.5), _evaluation(7.5)], threshold=8.0)
    assert "focus_dimensions" not in refined.constraints[0]


def test_only_a_dimension_reason_names_a_focus():
    evaluation = _evaluation(8.0, originality=5.5)
    assert _focus_dimensions("weakest dimension 'originality' is structural", evaluation) == [{"name": "originality", "score": 5.5}]
    for reason in ("content stuck invisible: a reveal-script fix", "stalled 2 time(s)", "fixed mode edit", "no refiner configured", "no scored base page"):
        assert _focus_dimensions(reason, evaluation) == []


def test_redesign_mode_keeps_the_variation_policy(tmp_path, monkeypatch):
    route, designer = _run(tmp_path, monkeypatch, "redesign", _HtmlGenerator([FULL]))
    assert route["path"] == "redesign"
    assert "variation_policy" in designer.constraints[0]


_GATE_SOURCE = "<html><body><ul><li>Grand Prize 2023.05.10</li></ul></body></html>"
_GATE_BASE = "<html><body><ul><li>Grand Prize</li></ul></body></html>"


def _gated_evaluation(pre_gate: float = 8.0, freedom: str = "madmax"):
    payload = {
        name: {"score": 4.0 if name == "content_preservation" else pre_gate, "feedback": ""}
        for name in ("design_completeness", "visual_hierarchy", "design_consistency", "content_preservation",
                     "ux", "readability", "responsive_design", "originality", "html_quality")
    }
    return EvaluationResult.model_validate({**payload, "overall_score": 0.0, "summary": "", "content_freedom": freedom})


def _gated_result(iteration: int, pre_gate: float = 8.0, html: str = _GATE_BASE):
    return SimpleNamespace(iteration=iteration, evaluation=_gated_evaluation(pre_gate), browser=BrowserEvaluationResult(enabled=False), html=html, design_spec=None, slug="index")


def _gated_state(pre_gate: float = 8.0, source: str = _GATE_SOURCE, **fields):
    state = _state()
    state.page = PreparedPage(slug="index", relative="index.html", html=source, features=FeatureModel(), run_root=Path("."), data_dir=Path("."), is_entry=True)
    state.best = state.base = _gated_result(1, pre_gate)
    state.results = {1: state.base}
    for name, value in fields.items():
        setattr(state, name, value)
    return state


def test_a_gated_evaluation_remembers_its_pre_gate_score():
    gated = _gated_evaluation(8.0)
    assert (gated.overall_score, gated.pre_gate_score, gated.content_gated) == (4.0, 8.0, True)
    compliant = EvaluationResult.model_validate({**gated.model_dump(), "content_preservation": {"score": 9.0, "feedback": ""}})
    assert compliant.content_gated is False and compliant.pre_gate_score == 8.0
    assert _gated_evaluation(8.0, freedom="low").pre_gate_score is None
    assert _gated_evaluation(8.0, freedom="low").content_gated is False


def test_dropped_source_facts_pair_each_dropped_date_with_its_source_line():
    page = _gated_state().page
    assert _dropped_source_facts(page, _GATE_BASE) == [{"fact": "2023.05.10", "source_line": "Grand Prize 2023.05.10"}]
    assert _dropped_source_facts(page, _GATE_SOURCE) == []
    assert _dropped_source_facts(replace(page, created=True), _GATE_BASE) == []


def test_a_mispaired_date_is_not_a_restore_fact_and_stays_a_content_finding(tmp_path, monkeypatch):
    finding = f"{MISPAIRED_DATE_PREFIX}: '2023.05.10' should go with 'Grand Prize'"
    monkeypatch.setattr("wra.core.iteration._dropped_date_findings", lambda page, html: [finding])
    assert _dropped_source_facts(_gated_state().page, _GATE_BASE) == []
    refiner = _RecordingRefiner(FULL)
    _run(tmp_path, monkeypatch, "refine", _HtmlGenerator([FULL]), refiner=refiner, page_html=f"{FULL}<p>Grand Prize 2023.05.10</p>", created=False)
    assert finding in refiner.kwargs["content_findings"]
    assert "missing_brief_facts" not in refiner.kwargs


def test_a_dropped_date_with_no_source_line_stays_a_content_finding(monkeypatch):
    page = _gated_state().page
    finding = "dropped source date: '1999.01.01' is in the source but not on the page"
    monkeypatch.setattr("wra.core.iteration._dropped_date_findings", lambda page, html: [finding])
    assert _dropped_source_facts(page, _GATE_BASE) == []
    assert list(_restorable_dates(page, _GATE_BASE)) == []


def test_a_gated_page_with_confirmed_dropped_facts_is_refined_not_redesigned():
    route, reason = _refining_engine()._choose_route(_gated_state())
    assert route == "refine" and "content gate" in reason


def test_the_gate_fix_falls_back_to_redesign_after_the_stall_budget():
    assert _route(_gated_state(stalled=1)) == "refine"
    assert _route(_gated_state(stalled=2)) == "redesign"
    assert _route(_gated_state(stalled=1), redesign_after_stalls=0) == "refine"
    assert _route(_gated_state(stalled=2), redesign_after_stalls=0) == "redesign"


def test_the_gate_fix_needs_a_good_pre_gate_score_and_a_deterministic_finding():
    assert _route(_gated_state(pre_gate=5.0)) == "redesign"
    assert _route(_gated_state(source=_GATE_BASE)) == "redesign"
    engine = _refining_engine()
    engine._refiner = None
    assert engine._choose_route(_gated_state())[0] != "refine"


def test_the_gate_fix_leaves_created_pages_alone():
    state = _gated_state()
    state.page = replace(state.page, created=True)
    assert _route(state) == "redesign"


def test_the_gate_fix_does_not_override_a_hard_regression():
    assert _route(_gated_state(hard_regression="score_drop")) == "redesign"


def test_a_gated_first_page_is_refined_twice_then_redesigned():
    engine = _refining_engine()
    state = _gated_state()
    state.results = {}
    state.best = state.base = None
    routes = []
    for iteration in (1, 2, 3):
        state.record(_gated_result(iteration))
        routes.append(engine._choose_route(state)[0])
    assert routes == ["refine", "refine", "redesign"]


class _RecordingRefiner:
    def __init__(self, html):
        self.html = html
        self.kwargs = None

    def refine(self, *args, **kwargs):
        self.kwargs = kwargs
        return self.html


def test_the_refine_call_gets_dropped_dates_as_restore_facts_and_not_as_repairs(tmp_path, monkeypatch):
    refiner = _RecordingRefiner(FULL)
    _run(tmp_path, monkeypatch, "refine", _HtmlGenerator([FULL]), refiner=refiner, page_html=f"{FULL}<p>Grand Prize 2023.05.10</p>", created=False)
    assert refiner.kwargs["missing_brief_facts"] == [{"fact": "2023.05.10", "source_line": "Grand Prize 2023.05.10"}]
    assert not any("2023.05.10" in finding for finding in refiner.kwargs["content_findings"])


class _RoleBrowser:
    def evaluate(self, **kwargs):
        return BrowserEvaluationResult(enabled=True, viewports=[], craft=BrowserCraftMeasurements(token_roles={"bodyBackground": "rgb(255, 0, 255)"}))


class _RoleRefiner:
    def __init__(self):
        self.visual_findings = []

    def refine(self, features, html, evaluation, **kwargs):
        self.visual_findings.append(kwargs["visual_findings"])
        return RESTRUCTURED


def test_the_refiner_receives_the_role_deviations_of_the_base_page(tmp_path, monkeypatch):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr(OutputManager, "_write_json", lambda self, path, value: path.write_text(json.dumps(value, ensure_ascii=False, default=lambda item: getattr(item, "__dict__", str(item))), encoding="utf-8"))
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"max_iterations": 2, "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "refine"})})
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": True})})
    refiner = _RoleRefiner()
    engine = IterationEngine(config=config, designer=_NoteDesigner(), generator=_HtmlGenerator([FULL]), evaluator=_ScriptedEvaluator([_evaluation(7.0), _evaluation(7.5)]), browser_evaluator=_RoleBrowser(), refiner=refiner)

    engine.run_pages([PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(business={"phone": [PHONE]}), run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=True)])

    assert refiner.visual_findings and any(finding.startswith(ROLE_PREFIX) for finding in refiner.visual_findings[0])


class _KwargsRefiner:
    def refine(self, features, html, evaluation, **kwargs):
        self.kwargs = kwargs
        return html


def test_the_evaluation_and_refine_paths_list_the_same_common_defects(tmp_path):
    source = f"{FULL}<p>Grand Prize 2023.05.10</p>"
    html = f'{FULL}<a href="#nowhere">Go</a><a href="#">Dead</a><div><p>open'
    page = PreparedPage(slug="index", relative="index.html", html=source, features=FeatureModel(business={"phone": [PHONE]}), run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=False)
    browser = BrowserEvaluationResult(
        enabled=True,
        mobile_menu=MobileMenuProbe(toggle="button#m", width=390, opened=True, toggle_unnamed=True),
        viewports=[BrowserViewportResult(name="mobile", width=390, height=844, hover_contrast_failures=[ContrastFailure(text="Go", ratio=1.2, foreground="#111111", background="#222222")], contrast_failures=[ContrastFailure(text="Low", ratio=1.1, foreground="#eeeeee", background="#ffffff")])],
        craft=BrowserCraftMeasurements(focus_invisible_selectors=["a.x"], token_roles={"bodyBackground": "rgb(255, 0, 255)"}),
    )
    engine = _refining_engine()
    engine._refiner = refiner = _KwargsRefiner()
    freedom = engine._config.content.freedom
    spec = make_spec()
    state = _state()
    state.page = page
    state.shared_findings = ["shared: nav differs"]
    previous = SimpleNamespace(html=html, evaluation=_evaluation(7.0), design_spec=spec, browser=browser, visual_inspection_findings=["inspector: cramped hero"])

    engine._refine_base(state, previous, SimpleNamespace(run_dir=tmp_path, site_iteration=None), SimpleNamespace(name="m", think=False, timeout=1), [])

    restorable = _restorable_dates(page, html)
    content = collect_content_findings(page, html, freedom)
    fact_loss = _source_fact_loss_findings(page, html, freedom)
    ux = find_broken_anchors(html) + _link_target_findings(page, html) + find_browser_errors(browser) + find_syntax_defects(html) + _brief_fact_findings(page, html) + _invented_form_findings(page, html) + find_refinable_craft_defects(html, page.features) + find_refinable_browser_defects(browser, report_missing_nav=False)
    visual = find_visual_defects(html, page.features, browser)
    adherence = _adherence_findings(page, html, spec, engine._config.frameworks, None, browser)
    assert restorable and set(restorable) <= set(content) and ux and visual and adherence
    assert refiner.kwargs["content_findings"] == [finding for finding in content if finding not in restorable] + fact_loss
    assert refiner.kwargs["ux_findings"] == ["shared: nav differs"] + ux
    assert refiner.kwargs["visual_findings"] == visual + ["inspector: cramped hero"] + adherence
    assert engine._findings(page, html, spec, browser) == content + fact_loss + ux + visual + adherence


def test_an_undeclared_css_variable_is_reported_once(tmp_path):
    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(), run_root=tmp_path, data_dir=tmp_path, is_entry=True, created=True)
    html = "<style>a { color: var(--nope); }</style>"
    findings = _refining_engine()._findings(page, html, make_spec(), BrowserEvaluationResult(enabled=False))
    assert len([finding for finding in findings if "--nope" in finding or finding.startswith("undefined CSS custom")]) == 1
    assert find_syntax_defects(html)
