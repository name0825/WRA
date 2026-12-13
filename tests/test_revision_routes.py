import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from support import sample_config_data
from test_hill_climbing import FULL, PHONE, _HtmlGenerator, _NoteDesigner, _ScriptedEvaluator, _config, _evaluation, _refining_engine, _result, _state
from wra.browser.models import BrowserEvaluationResult
from wra.core.iteration import IterationEngine, _focus_dimensions
from wra.core.models import FeatureModel, WRAConfig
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


def test_auto_redesigns_after_a_hard_regression_or_stalls_but_never_when_stalls_are_off():
    assert _route(_based({"readability": 3.0}, hard_regression="score_drop")) == "redesign"
    assert _route(_based({"readability": 3.0}, stalled=2)) == "redesign"
    assert _route(_based({"readability": 3.0}, stalled=1)) == "refine"
    assert _route(_based({"readability": 3.0}, stalled=5), redesign_after_stalls=0) == "refine"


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


def _run(tmp_path: Path, monkeypatch, mode: str, generator, refiner=None, evaluations=None, threshold: float = 99.0):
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
    designer = _NoteDesigner()
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=_ScriptedEvaluator(evaluations or [_evaluation(7.0), _evaluation(7.5)]), refiner=refiner)
    features = FeatureModel(business={"phone": [PHONE]})
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=True)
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
    route, designer = _run(tmp_path, monkeypatch, "auto", _HtmlGenerator([FULL]), refiner=_FailingRefiner(), evaluations=[_evaluation(7.5, visual_hierarchy=4.5), _evaluation(7.5)], threshold=8.0)
    assert route["path"] == "edit"
    assert designer.constraints[0]["focus_dimensions"] == [{"name": "visual_hierarchy", "score": 4.5}]


def test_an_edit_that_falls_back_to_redesign_drops_the_focus(tmp_path, monkeypatch):
    route, designer = _run(tmp_path, monkeypatch, "auto", _OverflowGenerator([FULL]), refiner=_FailingRefiner(), evaluations=[_evaluation(7.5, visual_hierarchy=4.5), _evaluation(7.5)], threshold=8.0)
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
