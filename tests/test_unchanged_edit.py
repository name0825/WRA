import json
from pathlib import Path

import pytest

from test_generator import make_spec
from test_hill_climbing import FULL, PHONE, RESTRUCTURED, _HtmlGenerator, _NoteDesigner, _ScriptedBrowser, _ScriptedEvaluator, _config, _evaluation
from wra.browser.models import BrowserEvaluationResult
from wra.core.iteration import IterationEngine
from wra.core.models import FeatureModel
from wra.core.preparation import PreparedPage
from wra.validator.html import HTMLValidationResult


class _ChangingDesigner(_NoteDesigner):
    def revise(self, *args, **kwargs):
        super().revise(*args, **kwargs)
        spec = make_spec()
        spec.design.concept = "Changed"
        return spec


class _Refiner:
    def __init__(self, html=RESTRUCTURED):
        self.html = html
        self.bases: list[str] = []
        self.last_prompt = "refiner prompt"

    def refine(self, features, html, *args, **kwargs):
        self.bases.append(html)
        return self.html


class _FailingRefiner:
    last_prompt = "failing refiner prompt"

    def refine(self, *args, **kwargs):
        raise RuntimeError("refiner failed")


class _Generator(_HtmlGenerator):
    last_prompt = "generator prompt"


def _run(tmp_path: Path, monkeypatch, mode: str, pages, refiner=None, designer=None, evaluations=None, browsers=None):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": 2, "evaluation_threshold": 8.0,
        "revision": config.pipeline.revision.model_copy(update={"mode": mode, "redesign_after_stalls": 0}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "all"}),
    })
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": browsers is not None})})
    designer = designer or _NoteDesigner()
    generator = _Generator(pages)
    evaluator = _ScriptedEvaluator(evaluations or [_evaluation(7.0, design_completeness=5.0), _evaluation(7.5)])
    browser = _ScriptedBrowser(browsers) if browsers is not None else None
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=evaluator, browser_evaluator=browser, refiner=refiner)
    states = []
    start_page = engine._start_page
    engine._start_page = lambda page: states.append(start_page(page)) or states[-1]
    features = FeatureModel(business={"phone": [PHONE]})
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=True)
    engine.run_pages([page])
    iter2 = tmp_path / "iterations" / "iter2"
    route = json.loads((iter2 / "data" / "index" / "route.json").read_text(encoding="utf-8"))
    return route, states[0], generator, evaluator, browser, iter2


def test_empty_spec_changes_go_to_the_refiner_and_the_generator_is_not_called(tmp_path, monkeypatch):
    refiner = _Refiner()
    route, state, generator, evaluator, _, iter2 = _run(tmp_path, monkeypatch, "auto", [FULL], refiner=refiner)
    assert (route["path"], route["fallback"], route["refine_failed"], route["base_iteration"]) == ("refine", "empty_spec_changes", False, 1)
    assert generator.calls == 1
    assert refiner.bases == [FULL]
    assert evaluator.calls == 2
    assert "<footer>" in (iter2 / "index.html").read_text(encoding="utf-8")
    prompts = {path.stem for path in (iter2 / "data" / "index" / "prompts").iterdir()}
    assert prompts == {"refiner"}


def test_an_edit_that_returns_the_base_page_goes_to_the_refiner(tmp_path, monkeypatch):
    refiner = _Refiner()
    route, state, generator, evaluator, _, iter2 = _run(tmp_path, monkeypatch, "auto", [FULL], refiner=refiner, designer=_ChangingDesigner())
    assert (route["path"], route["fallback"], route["refine_failed"]) == ("refine", "edit_unchanged", False)
    assert generator.calls == 2
    assert refiner.bases == [FULL]
    assert evaluator.calls == 2
    assert "<footer>" in (iter2 / "index.html").read_text(encoding="utf-8")
    assert json.loads((iter2 / "data" / "index" / "design.json").read_text(encoding="utf-8"))["design"]["concept"] == "Test"
    prompts = {path.stem for path in (iter2 / "data" / "index" / "prompts").iterdir()}
    assert prompts == {"generator", "refiner"}


def test_an_edit_that_changes_the_page_is_not_refined(tmp_path, monkeypatch):
    refiner = _Refiner()
    route, _, generator, evaluator, _, _ = _run(tmp_path, monkeypatch, "auto", [FULL, RESTRUCTURED], refiner=refiner, designer=_ChangingDesigner())
    assert (route["path"], route["fallback"]) == ("edit", None)
    assert refiner.bases == []
    assert generator.calls == 2


def test_an_unchanged_page_reuses_the_base_evaluation_and_browser_and_counts_as_stalled(tmp_path, monkeypatch):
    browser = BrowserEvaluationResult(enabled=False)
    refiner = _Refiner(html=FULL)
    route, state, generator, evaluator, scripted_browser, iter2 = _run(tmp_path, monkeypatch, "auto", [FULL], refiner=refiner, browsers=[browser, browser])
    assert route["path"] == "refine"
    assert evaluator.calls == 1
    assert scripted_browser.calls == 1
    assert state.stalled == 1
    assert state.best.iteration == 1
    assert state.last.iteration == 2
    assert state.last.evaluation is state.best.evaluation
    assert state.last.evaluation.overall_score == state.best.evaluation.overall_score
    assert (iter2 / "index.html").exists()
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["pages"]["index"]["best_iteration"] == 1


def test_a_failing_refiner_keeps_the_base_page_without_a_redesign(tmp_path, monkeypatch, caplog):
    route, state, generator, evaluator, _, iter2 = _run(tmp_path, monkeypatch, "auto", [FULL], refiner=_FailingRefiner())
    assert (route["path"], route["fallback"], route["refine_failed"]) == ("refine", "empty_spec_changes", True)
    assert generator.calls == 1
    assert evaluator.calls == 1
    assert state.stalled == 1 and state.best.iteration == 1
    assert "<footer>" not in (iter2 / "index.html").read_text(encoding="utf-8")
    assert any(record.levelname == "WARNING" and "keeping the base page" in record.getMessage() for record in caplog.records)


def test_a_fixed_edit_mode_keeps_generating_and_never_refines(tmp_path, monkeypatch):
    refiner = _Refiner()
    route, state, generator, evaluator, _, _ = _run(tmp_path, monkeypatch, "edit", [FULL, RESTRUCTURED], refiner=refiner)
    assert (route["path"], route["fallback"]) == ("edit", None)
    assert refiner.bases == []
    assert generator.calls == 2
    assert evaluator.calls == 2


def test_a_fixed_edit_mode_that_returns_the_base_page_only_skips_the_rescore(tmp_path, monkeypatch):
    refiner = _Refiner()
    route, state, generator, evaluator, _, _ = _run(tmp_path, monkeypatch, "edit", [FULL], refiner=refiner)
    assert (route["path"], route["fallback"]) == ("edit", None)
    assert refiner.bases == []
    assert generator.calls == 2
    assert evaluator.calls == 1
    assert state.stalled == 1 and state.best.iteration == 1


def test_without_a_refiner_an_unchanged_edit_keeps_todays_calls_apart_from_the_rescore(tmp_path, monkeypatch):
    route, state, generator, evaluator, _, _ = _run(tmp_path, monkeypatch, "auto", [FULL], refiner=None, designer=_ChangingDesigner())
    assert (route["path"], route["fallback"]) == ("edit", None)
    assert generator.calls == 2
    assert evaluator.calls == 1
    assert state.stalled == 1 and state.best.iteration == 1
