"""The search discipline around the iteration loop: never build on a worse page."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from wra.browser.models import BrowserEvaluationResult, BrowserViewportResult, MobileMenuProbe
from wra.core.iteration import IterationEngine, _PageRun
from wra.core.site_chrome import apply_site_chrome, extract_site_chrome
from wra.core.models import EvaluationResult, FeatureModel, WRAConfig
from wra.core.preparation import PreparedPage
from wra.llm.ollama import LLMTransportError
from wra.validator.html import HTMLValidationResult
from wra.validator.visual import MOBILE_MENU_PREFIX
from support import sample_config_data
from test_generator import make_spec
from test_site_chrome import LEAD, SIBLING


def _evaluation(score: float, **dimensions) -> EvaluationResult:
    payload = {
        name: {"score": dimensions.get(name, score), "feedback": ""}
        for name in ("design_completeness", "visual_hierarchy", "design_consistency", "content_preservation",
                     "ux", "readability", "responsive_design", "originality", "html_quality")
    }
    payload["overall_score"] = 0.0
    payload["summary"] = f"scored {score}"
    return EvaluationResult.model_validate(payload)


def _result(iteration: int, evaluation: EvaluationResult | None) -> SimpleNamespace:
    return SimpleNamespace(iteration=iteration, evaluation=evaluation, slug="index", html=f"<html>{iteration}</html>")


def _state() -> _PageRun:
    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(),
                        run_root=Path("."), data_dir=Path("."), is_entry=True)
    return _PageRun(page=page)


def test_the_first_result_becomes_the_base() -> None:
    state = _state()
    assert state.record(_result(1, _evaluation(7.0)))
    assert state.best.iteration == 1
    assert state.stalled == 0


def test_failed_visual_inspection_cannot_become_best_or_stop_at_the_threshold() -> None:
    engine = _engine(_config(patience=1))
    state = _state()
    result = _result(1, _evaluation(10))
    result.visual_check_failed = True
    assert not state.record(result)
    assert state.best is None
    assert state.results == {}
    assert not engine._should_terminate(1, state)


def test_failed_visual_inspection_setback_carries_no_score() -> None:
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    result = _result(2, _evaluation(9.5))
    result.visual_check_failed = True
    assert not state.record(result)
    assert state.best.iteration == 1
    assert state.base.iteration == 1
    assert state.hard_regression == "unpublishable"
    assert state.setback["score"] is None
    assert state.setback["visual_check_failed"] is True
    assert state.setback["best_score"] == pytest.approx(8.0)
    assert "regressed" not in state.setback


def test_a_better_result_replaces_the_base() -> None:
    state = _state()
    state.record(_result(1, _evaluation(7.0)))
    assert state.record(_result(2, _evaluation(8.5)))
    assert state.best.iteration == 2
    assert state.best_score == pytest.approx(8.5)


def test_a_worse_result_is_recorded_but_not_used_as_the_base() -> None:
    """The failure that let one bad iteration poison every iteration after it."""
    state = _state()
    state.record(_result(1, _evaluation(8.5)))
    assert not state.record(_result(2, _evaluation(4.0)))

    assert state.best.iteration == 1, "the next revision must start from the better page"
    assert state.last.iteration == 2, "the attempt is still recorded"
    assert state.stalled == 1


def test_an_unscorable_result_never_becomes_the_base() -> None:
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    assert not state.record(_result(2, None))
    assert state.best.iteration == 1


def test_a_first_result_that_cannot_be_scored_is_still_something_to_build_on() -> None:
    state = _state()
    assert state.record(_result(1, None))
    assert state.best.iteration == 1


def test_the_rejected_attempt_is_described_for_the_next_one() -> None:
    state = _state()
    state.record(_result(1, _evaluation(9.0)))
    state.record(_result(2, _evaluation(9.0, ux=4.0, readability=5.0)), regressions=["lost a section"])

    setback = state.setback
    assert setback is not None
    assert setback["iteration"] == 2
    assert setback["best_score"] == pytest.approx(9.0)
    assert "ux: 9 -> 4" in setback["regressed"]
    assert "readability: 9 -> 5" in setback["regressed"]
    assert "design_completeness" not in " ".join(setback["regressed"])


def test_an_improvement_clears_the_previous_setback() -> None:
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    state.record(_result(2, _evaluation(6.0)))
    assert state.setback is not None
    state.record(_result(3, _evaluation(9.0)))
    assert state.setback is None
    assert state.stalled == 0


# --- termination ------------------------------------------------------------

def _config(**termination) -> WRAConfig:
    data = sample_config_data()
    data["pipeline"] = {**data["pipeline"], "max_iterations": 99, "evaluation_threshold": 9.5,
                        "termination": {"enabled": True, **termination}}
    return WRAConfig.model_validate(data)


def _engine(config: WRAConfig) -> IterationEngine:
    return IterationEngine(config=config, designer=None, generator=None, evaluator=None)


def test_patience_stops_a_page_that_stopped_improving() -> None:
    engine = _engine(_config(patience=2))
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    assert not engine._should_terminate(1, state)
    state.record(_result(2, _evaluation(7.0)))
    assert not engine._should_terminate(2, state)
    state.record(_result(3, _evaluation(7.5)))
    assert engine._should_terminate(3, state), "two iterations without beating 8.0"


def test_patience_is_reset_by_any_improvement() -> None:
    engine = _engine(_config(patience=2))
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    state.record(_result(2, _evaluation(7.0)))
    state.record(_result(3, _evaluation(8.5)))
    assert not engine._should_terminate(3, state)


def test_patience_zero_leaves_the_run_to_max_iterations() -> None:
    engine = _engine(_config(patience=0))
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    for iteration in range(2, 6):
        state.record(_result(iteration, _evaluation(7.0)))
        assert not engine._should_terminate(iteration, state)


def test_the_threshold_is_judged_on_the_best_not_the_latest() -> None:
    """A page that already reached the bar is finished, even if one attempt fell."""
    engine = _engine(_config(patience=0))
    state = _state()
    state.record(_result(1, _evaluation(9.6)))
    state.record(_result(2, _evaluation(6.0)))
    assert engine._should_terminate(2, state)


def test_a_disabled_termination_ignores_patience() -> None:
    data = sample_config_data()
    data["pipeline"] = {**data["pipeline"], "termination": {"enabled": False, "patience": 1}}
    engine = _engine(WRAConfig.model_validate(data))
    state = _state()
    state.record(_result(1, _evaluation(8.0)))
    state.record(_result(2, _evaluation(5.0)))
    assert not engine._should_terminate(2, state)


def test_a_disabled_termination_still_stops_at_max_iterations() -> None:
    data = sample_config_data()
    data["pipeline"] = {**data["pipeline"], "max_iterations": 3, "termination": {"enabled": False, "patience": 0}}
    engine = _engine(WRAConfig.model_validate(data))
    state = _state()
    for iteration in (1, 2, 3):
        state.record(_result(iteration, _evaluation(5.0)))
    assert engine._should_terminate(3, state)


# --- the engine actually hands the reviser the better page -------------------

class _Designer:
    """Records which page each revision was asked to improve."""

    def __init__(self) -> None:
        self.revised_from: list[str] = []

    def plan(self, features, design_constraints, model, think=None, timeout=None, allow_forms=True):
        return make_spec()

    def revise(self, features, previous_design_spec, previous_html, evaluation, design_constraints, model, think=None, timeout=None, allow_forms=True):
        self.revised_from.append(previous_html)
        return make_spec()


class _Generator:
    def __init__(self) -> None:
        self.calls = 0

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, previous_html=None, spec_changes=None, defect_history=None):
        self.calls += 1
        return f"<html>v{self.calls}</html>"


class _Evaluator:
    """Scores 8.5, then 4.0, then 5.0: one good page followed by two bad ones."""

    def __init__(self, scores) -> None:
        self.scores = list(scores)
        self.calls = 0

    def evaluate(self, features, design_spec, html, browser_result, content_findings, ux_findings=None, visual_findings=None, model=None, think=None, timeout=None, fact_loss_findings=None, visual_check_failed=False):
        score = self.scores[min(self.calls, len(self.scores) - 1)]
        self.calls += 1
        return _evaluation(score)


class _RaisingEvaluator:
    """Fails every evaluation, the way an over-context Ollama call does."""

    def evaluate(self, features, design_spec, html, browser_result, content_findings, ux_findings=None, visual_findings=None, model=None, think=None, timeout=None, fact_loss_findings=None, visual_check_failed=False):
        raise RuntimeError("evaluator exploded")


class _Browser:
    def evaluate(self, html, output_dir, iteration, asset_root):
        return BrowserEvaluationResult(enabled=True)


class _LostInspector:
    """Loses the connection to the vision model partway through an iteration."""

    def inspect(self, browser_result, html, model=None, think=None, timeout=None):
        raise LLMTransportError("lost")


def test_a_failed_evaluation_still_saves_the_iteration_then_raises(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])

    designer, generator = _Designer(), _Generator()
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"output": config.pipeline.output.model_copy(update={"save_mode": "best"})})
    config = config.model_copy(update={"pipeline": pipeline})
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=_RaisingEvaluator())

    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(),
                        run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True)
    state = _PageRun(page=page)

    from wra.core.output import OutputManager
    output_manager = OutputManager(tmp_path, config.pipeline.output.save_mode)
    save_calls = []
    original_save = output_manager.save_iteration

    def spy_save(**kwargs):
        save_calls.append(kwargs)
        return original_save(**kwargs)

    monkeypatch.setattr(output_manager, "save_iteration", spy_save)

    with pytest.raises(RuntimeError, match="evaluator exploded"):
        engine._run_one_iteration(state, 1, None, output_manager, tmp_path / ".browser_tmp")

    assert len(save_calls) == 1
    assert save_calls[0]["evaluation"] is None
    assert save_calls[0]["score"] is None
    assert save_calls[0]["html"] == "<html>v1</html>"


def test_a_lost_visual_inspection_still_saves_the_iteration_then_raises(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])

    designer, generator = _Designer(), _Generator()
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"output": config.pipeline.output.model_copy(update={"save_mode": "best"})})
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": True})})
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=_Evaluator([8.0]),
                             browser_evaluator=_Browser(), visual_inspector=_LostInspector())

    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(),
                        run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True)
    state = _PageRun(page=page)

    from wra.core.output import OutputManager
    output_manager = OutputManager(tmp_path, config.pipeline.output.save_mode)
    save_calls = []
    original_save = output_manager.save_iteration

    def spy_save(**kwargs):
        save_calls.append(kwargs)
        return original_save(**kwargs)

    monkeypatch.setattr(output_manager, "save_iteration", spy_save)

    with pytest.raises(LLMTransportError, match="lost"):
        engine._run_one_iteration(state, 1, None, output_manager, tmp_path / ".browser_tmp")

    assert len(save_calls) == 1
    assert save_calls[0]["evaluation"] is None
    assert save_calls[0]["html"] == "<html>v1</html>"


UNOPENED_MENU = BrowserEvaluationResult(enabled=True, mobile_menu=MobileMenuProbe(toggle="a.nav-logo", width=390, opened=False, keyboard_opened=False, reason="links stay hidden"))
WORKING_MENU = BrowserEvaluationResult(enabled=True, mobile_menu=MobileMenuProbe(toggle="button", width=390, opened=True, closed=True, keyboard_opened=True))


class _UnopenedMenuBrowser(_Browser):
    def evaluate(self, html, output_dir, iteration, asset_root):
        return UNOPENED_MENU


def test_a_saved_page_whose_mobile_menu_does_not_open_carries_the_menu_floor_violation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])

    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"output": config.pipeline.output.model_copy(update={"save_mode": "best"})})
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": True})})
    engine = IterationEngine(config=config, designer=_Designer(), generator=_Generator(), evaluator=_Evaluator([8.0]), browser_evaluator=_UnopenedMenuBrowser())

    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(),
                        run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=True)
    state = _PageRun(page=page)

    from wra.core.output import OutputManager
    output_manager = OutputManager(tmp_path, config.pipeline.output.save_mode)
    save_calls = []
    original_save = output_manager.save_iteration

    def spy_save(**kwargs):
        save_calls.append(kwargs)
        return original_save(**kwargs)

    monkeypatch.setattr(output_manager, "save_iteration", spy_save)
    engine._run_one_iteration(state, 1, None, output_manager, tmp_path / ".browser_tmp")

    assert any(item.startswith(MOBILE_MENU_PREFIX) for item in save_calls[0]["floor_violations"])


class _SitePageGenerator:
    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, previous_html=None, spec_changes=None, defect_history=None):
        return LEAD if features.metadata.title == "lead" else SIBLING


class _SiteBrowser:
    def __init__(self, lead_results) -> None:
        self.lead_results = list(lead_results)

    def evaluate(self, html, output_dir, iteration, asset_root):
        if "Lead body" not in html:
            return WORKING_MENU
        return self.lead_results.pop(0)


def _run_site(tmp_path: Path, monkeypatch, lead_results, iterations: int, created: bool = True) -> tuple[list[str], list[str]]:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    applied: list[str] = []
    extracted: list[str] = []

    def spy_apply(html, chrome, name, accept):
        applied.append(name)
        return apply_site_chrome(html, chrome, name, accept)

    def spy_extract(html):
        extracted.append(html)
        return extract_site_chrome(html)

    monkeypatch.setattr("wra.core.iteration.apply_site_chrome", spy_apply)
    monkeypatch.setattr("wra.core.iteration.extract_site_chrome", spy_extract)
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": iterations, "evaluation_threshold": 99.0,
        "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "best"}),
    })
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": True})})
    engine = IterationEngine(config=config, designer=_NoteDesigner(), generator=_SitePageGenerator(),
                             evaluator=_ScriptedEvaluator([_evaluation(score) for score in (8.0, 8.0, 9.0, 9.0, 9.5, 9.5)]),
                             browser_evaluator=_SiteBrowser(lead_results))
    lead_features, sibling_features = FeatureModel(), FeatureModel()
    lead_features.metadata.title = "lead"
    sibling_features.metadata.title = "about"
    pages = [
        PreparedPage(slug="index", relative="index.html", html="", features=lead_features, run_root=tmp_path,
                     data_dir=tmp_path / "data" / "index", is_entry=True, created=created),
        PreparedPage(slug="about", relative="about.html", html="", features=sibling_features, run_root=tmp_path,
                     data_dir=tmp_path / "data" / "about", is_entry=False, created=created),
    ]
    engine.run_pages(pages)
    return applied, extracted


def test_a_lead_whose_mobile_menu_never_opens_stays_unchromed_while_its_siblings_get_the_chrome(tmp_path: Path, monkeypatch) -> None:
    applied, _ = _run_site(tmp_path, monkeypatch, [UNOPENED_MENU, UNOPENED_MENU], iterations=2)

    assert applied == ["about.html", "about.html"]


def test_a_lead_that_repairs_its_menu_keeps_it_and_the_shared_chrome_stays_frozen(tmp_path: Path, monkeypatch) -> None:
    applied, extracted = _run_site(tmp_path, monkeypatch, [UNOPENED_MENU, WORKING_MENU, WORKING_MENU], iterations=3)

    assert len(extracted) == 1
    assert applied == ["about.html", "about.html", "about.html"]


def test_a_lead_whose_mobile_menu_covers_its_target_is_not_given_its_own_chrome_back(tmp_path: Path, monkeypatch) -> None:
    menu = UNOPENED_MENU.mobile_menu.model_copy(update={"opened": True, "keyboard_opened": True, "covered_heading": "Target"})
    covered = UNOPENED_MENU.model_copy(update={"mobile_menu": menu})

    applied, _ = _run_site(tmp_path, monkeypatch, [covered, covered], iterations=2)

    assert applied == ["about.html", "about.html"]


@pytest.mark.parametrize("created", [True, False])
def test_320px_overflow_reaches_scoring_only_for_created_pages(tmp_path: Path, monkeypatch, created: bool) -> None:
    seen: list[str] = []
    evaluate = _ScriptedEvaluator.evaluate

    def spy(self, *args, **kwargs):
        seen.extend(kwargs["visual_findings"])
        return evaluate(self, *args, **kwargs)

    monkeypatch.setattr(_ScriptedEvaluator, "evaluate", spy)
    narrow = WORKING_MENU.model_copy(update={"narrow_scroll_width": 387})
    monkeypatch.setattr(_ScriptedBrowser, "measure_narrow_width", lambda self, html, asset_root=None: 387)

    _run_site(tmp_path, monkeypatch, [narrow], iterations=1, created=created)

    assert any("320px" in finding for finding in seen) is created


def test_the_engine_revises_the_best_page_not_the_last(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])

    designer, generator = _Designer(), _Generator()
    config = _config(patience=0)
    # save_mode "best" keeps the run from serialising the stub DesignSpec.
    pipeline = config.pipeline.model_copy(update={"max_iterations": 3, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})})
    config = config.model_copy(update={"pipeline": pipeline})
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=_Evaluator([8.5, 4.0, 5.0]))

    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(),
                        run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True)
    results = engine.run_pages([page])

    # v1 scored 8.5, v2 scored 4.0. Both later revisions must start from v1.
    assert designer.revised_from == ["<html>v1</html>", "<html>v1</html>"]
    assert results[0].html == "<html>v1</html>", "the best page is what gets finalized"


def test_the_engine_revises_from_best_after_a_noise_level_dip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])

    designer, generator = _Designer(), _Generator()
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"max_iterations": 3, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})})
    config = config.model_copy(update={"pipeline": pipeline})
    engine = IterationEngine(config=config, designer=designer, generator=generator, evaluator=_Evaluator([8.0, 7.3, 7.3]))

    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(),
                        run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True)
    engine.run_pages([page])

    assert designer.revised_from == ["<html>v1</html>", "<html>v1</html>"]


def _spec(primary: str) -> "DesignSpec":
    from test_generator import make_spec

    spec = make_spec()
    spec.design.color_system.primary = primary
    return spec


def test_siblings_follow_the_entry_pages_best_design_not_its_latest() -> None:
    """A rejected entry-page attempt must not set the palette the site is built on."""
    lead, sibling = _state(), _state()
    lead.record(SimpleNamespace(**{**vars(_result(1, _evaluation(8.5))), "design_spec": _spec("#good")}))
    lead.record(SimpleNamespace(**{**vars(_result(2, _evaluation(4.0))), "design_spec": _spec("#bad")}))
    assert lead.best.design_spec.design.color_system.primary == "#good"

    system = IterationEngine._design_system([lead, sibling], sibling)

    assert system is not None
    assert system["color_system"]["primary"] == "#good"


def test_no_design_system_before_the_entry_page_has_run() -> None:
    lead, sibling = _state(), _state()
    assert IterationEngine._design_system([lead, sibling], sibling) is None


# --- a higher score does not adopt a page that lost something the best had ---

PHONE = "02-1234-5678"
FULL = f'<html><body><section><p>전화 {PHONE}</p><a href="mailto:a@b.com">메일</a><img src="assets/a.jpg"><img src="assets/b.jpg"></section></body></html>'
NO_PHONE = FULL.replace(PHONE, "")
RESTRUCTURED = f'<html><body><footer><a href="mailto:a@b.com">메일</a></footer><main><p>전화 {PHONE}</p><img src="assets/a.jpg"></main></body></html>'


class _NoteDesigner(_Designer):
    def __init__(self) -> None:
        super().__init__()
        self.constraints: list[dict] = []

    def revise(self, features, previous_design_spec, previous_html, evaluation, design_constraints, model, think=None, timeout=None, allow_forms=True):
        self.constraints.append(design_constraints)
        return super().revise(features, previous_design_spec, previous_html, evaluation, design_constraints, model, think, timeout)


class _HtmlGenerator:
    def __init__(self, pages) -> None:
        self.pages = list(pages)
        self.calls = 0

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, previous_html=None, spec_changes=None, defect_history=None):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return page


class _ScriptedEvaluator:
    def __init__(self, evaluations) -> None:
        self.evaluations = list(evaluations)
        self.calls = 0

    def evaluate(self, features, design_spec, html, browser_result, content_findings, ux_findings=None, visual_findings=None, model=None, think=None, timeout=None, fact_loss_findings=None, visual_check_failed=False):
        evaluation = self.evaluations[min(self.calls, len(self.evaluations) - 1)]
        self.calls += 1
        return evaluation


class _ScriptedBrowser:
    def __init__(self, results, source_width=None) -> None:
        self.results = list(results)
        self.calls = 0
        self.source_width = source_width
        self.source_calls = 0

    def measure_narrow_width(self, html, asset_root=None):
        self.source_calls += 1
        return self.source_width

    def evaluate(self, html, output_dir, iteration, asset_root):
        result = self.results[min(self.calls, len(self.results) - 1)]
        self.calls += 1
        return result


class _NoteRefiner:
    def __init__(self, pages) -> None:
        self.pages = list(pages)
        self.regressions: list = []

    def refine(self, features, html, evaluation, design_spec=None, content_findings=None, ux_findings=None, visual_findings=None, model=None, think=None, timeout=None, asset_root=None, regressions=None, defect_history=None):
        self.regressions.append(regressions)
        return self.pages[min(len(self.regressions) - 1, len(self.pages) - 1)]


def _run_engine(tmp_path: Path, monkeypatch, pages, evaluations, max_iterations=3, refiner=None, browsers=None, designer=None):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": max_iterations, "evaluation_threshold": 99.0,
        "revision": config.pipeline.revision.model_copy(update={"mode": "refine" if refiner is not None else "redesign", "redesign_after_stalls": 0}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "best"}),
    })
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": browsers is not None})})
    designer = designer or _NoteDesigner()
    engine = IterationEngine(config=config, designer=designer, generator=_HtmlGenerator(pages), evaluator=_ScriptedEvaluator(evaluations),
                             browser_evaluator=_ScriptedBrowser(browsers) if browsers is not None else None, refiner=refiner)
    features = FeatureModel(
        business={"phone": [PHONE]},
        content={"links": [{"text": "메일", "href": "mailto:a@b.com"}]},
        media={"images": [{"src": "assets/a.jpg"}, {"src": "assets/b.jpg"}]},
    )
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=tmp_path,
                        data_dir=tmp_path / "data" / "index", is_entry=True, created=True)
    return engine.run_pages([page]), designer


def _assert_published_v1(tmp_path: Path) -> None:
    import json

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == FULL
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["pages"]["index"]["best_iteration"] == 1


def test_a_redesign_that_drops_a_brief_fact_is_not_adopted_despite_a_higher_score(tmp_path: Path, monkeypatch) -> None:
    results, designer = _run_engine(tmp_path, monkeypatch, [FULL, NO_PHONE, FULL], [_evaluation(6.0), _evaluation(9.0), _evaluation(5.0)])

    assert results[0].html == FULL
    _assert_published_v1(tmp_path)
    assert designer.revised_from == [FULL, FULL]
    rejected = designer.constraints[1]["rejected_attempt"]
    assert any(PHONE in item for item in rejected["regressions"])
    assert "lost something" in rejected["instruction"]


def test_a_refinement_that_drops_a_brief_fact_is_not_adopted_and_the_loss_reaches_the_next_refinement(tmp_path: Path, monkeypatch) -> None:
    refiner = _NoteRefiner([NO_PHONE, FULL])
    results, _ = _run_engine(tmp_path, monkeypatch, [FULL], [_evaluation(7.0, readability=3.0), _evaluation(9.0), _evaluation(5.0)], refiner=refiner)

    assert results[0].html == FULL
    _assert_published_v1(tmp_path)
    assert len(refiner.regressions) == 2
    assert not refiner.regressions[0]
    assert any(PHONE in item for item in refiner.regressions[1])


def test_a_higher_scoring_restructure_that_keeps_facts_and_links_is_adopted(tmp_path: Path, monkeypatch) -> None:
    results, _ = _run_engine(tmp_path, monkeypatch, [FULL, RESTRUCTURED], [_evaluation(6.0), _evaluation(9.0)], max_iterations=2)
    assert results[0].html == RESTRUCTURED


def test_an_equal_score_still_keeps_the_first_page(tmp_path: Path, monkeypatch) -> None:
    results, _ = _run_engine(tmp_path, monkeypatch, [FULL, RESTRUCTURED], [_evaluation(8.0), _evaluation(8.0)], max_iterations=2)
    assert results[0].html == FULL


def test_a_higher_scoring_page_with_a_new_broken_image_is_not_adopted(tmp_path: Path, monkeypatch) -> None:
    def browser(broken=()):
        return BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="desktop", width=1280, height=800, viewport_width=1280, scroll_width=1280, broken_images=list(broken))])

    results, _ = _run_engine(tmp_path, monkeypatch, [FULL, RESTRUCTURED], [_evaluation(6.0), _evaluation(9.0)], max_iterations=2, browsers=[browser(), browser(["assets/a.jpg"])])
    assert results[0].html == FULL
    _assert_published_v1(tmp_path)


# --- refining a page whose content is stuck invisible ------------------------

def _refining_engine(**refine) -> IterationEngine:
    data = sample_config_data()
    data["pipeline"] = {**data["pipeline"], "revision": {"mode": "auto", **refine}}
    return IterationEngine(config=WRAConfig.model_validate(data), designer=None, generator=None, evaluator=None, refiner=object())


def _stuck_state(forced_visible: int, stalled: int = 0) -> _PageRun:
    browser = BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="desktop", width=1280, height=800, forced_visible=forced_visible)])
    state = _state()
    state.stalled = stalled
    evaluation = _evaluation(9.0, visual_hierarchy=6.0, readability=6.0)
    state.best = state.base = SimpleNamespace(evaluation=evaluation, browser=browser, html="<html></html>", design_spec=None, iteration=1)
    return state


def test_a_stuck_reveal_is_refined_even_when_a_structural_dimension_is_weakest() -> None:
    assert _refining_engine()._choose_route(_stuck_state(forced_visible=28))[0] == "refine"


def test_a_stuck_reveal_is_redesigned_when_the_mode_is_redesign() -> None:
    assert _refining_engine(mode="redesign")._choose_route(_stuck_state(forced_visible=28))[0] == "redesign"


def test_a_stuck_reveal_is_redesigned_once_the_page_has_stalled() -> None:
    assert _refining_engine(redesign_after_stalls=2)._choose_route(_stuck_state(forced_visible=28, stalled=2))[0] == "redesign"


def test_a_stuck_reveal_is_not_refined_after_a_failed_attempt_even_when_stall_redesign_is_disabled() -> None:
    assert _refining_engine(redesign_after_stalls=0)._choose_route(_stuck_state(forced_visible=28, stalled=1))[0] == "edit"


def test_a_structural_weakness_without_a_stuck_reveal_is_edited_not_refined() -> None:
    assert _refining_engine()._choose_route(_stuck_state(forced_visible=0))[0] == "edit"


# --- the floor gate -----------------------------------------------------------

def _floored(iteration: int, score: float | None, violations: list[str]) -> SimpleNamespace:
    result = _result(iteration, _evaluation(score) if score is not None else None)
    result.floor_violations = violations
    return result


def test_a_higher_scoring_result_failing_the_floor_is_not_adopted_and_counts_as_a_stall() -> None:
    state = _state()
    state.record(_floored(1, 6.0, []))
    assert not state.record(_floored(2, 9.0, ["brief fact missing from page: item A"]))

    assert state.best.iteration == 1
    assert state.stalled == 1
    assert state.setback["floor_violations"] == ["brief fact missing from page: item A"]
    assert "acceptance floor" in state.setback["instruction"]


def test_a_lower_scoring_result_passing_the_floor_replaces_a_failing_best() -> None:
    state = _state()
    state.record(_floored(1, 9.0, ["x"]))
    state.record(_floored(2, 9.5, ["x", "y"]))
    assert state.best.iteration == 1
    assert state.stalled == 1
    assert state.record(_floored(3, 6.0, []))
    assert state.best.iteration == 3
    assert state.stalled == 0
    assert state.setback is None


def test_when_every_result_fails_the_floor_the_fewest_violations_are_the_base() -> None:
    state = _state()
    state.record(_floored(1, 9.0, ["a", "b", "c"]))
    assert state.record(_floored(2, 5.0, ["a", "b"]))
    assert not state.record(_floored(3, 9.9, ["a", "b", "c"]))
    assert state.record(_floored(4, 6.0, ["a"]))
    assert state.best.iteration == 4


def test_the_setback_lists_at_most_ten_floor_violations() -> None:
    state = _state()
    state.record(_floored(1, 6.0, []))
    state.record(_floored(2, 5.0, [f"v{index}" for index in range(15)]))
    assert state.setback["floor_violations"] == [f"v{index}" for index in range(10)]


def test_regressions_block_adoption_unless_the_best_fails_the_floor_and_the_candidate_passes() -> None:
    state = _state()
    state.record(_floored(1, 6.0, []))
    assert not state.adopts(0, ["lost phone"])
    assert state.adopts(0, [])

    state = _state()
    state.record(_floored(1, 6.0, ["x"]))
    assert state.adopts(0, ["lost phone"])
    assert not state.adopts(1, ["lost phone"])
    assert not state.record(_floored(2, 7.0, ["y"]), ["lost phone"])
    assert state.record(_floored(3, 5.0, []), ["lost phone"])
    assert state.best.iteration == 3


def test_the_threshold_does_not_stop_a_page_whose_best_fails_the_floor() -> None:
    engine = _engine(_config(patience=0))
    state = _state()
    state.record(_floored(1, 9.8, ["x"]))
    assert not engine._should_terminate(1, state)

    state.record(_floored(2, 9.6, []))
    assert engine._should_terminate(2, state)


def test_patience_counts_a_higher_scoring_failing_result_as_a_stall() -> None:
    engine = _engine(_config(patience=2))
    state = _state()
    state.record(_floored(1, 6.0, []))
    state.record(_floored(2, 8.0, ["x"]))
    assert not engine._should_terminate(2, state)
    state.record(_floored(3, 9.0, ["x"]))
    assert engine._should_terminate(3, state)


FLOOR_BRIEF = "## 서비스\n- Alpha Zeta\n- Bravo Yankee\n- Charlie Xray\n"


def _floor_page(items: tuple[str, ...]) -> str:
    return "<html><body>" + "".join(f"<p>{item}</p>" for item in items) + "</body></html>"


ALL_ITEMS = _floor_page(("Alpha Zeta", "Bravo Yankee", "Charlie Xray"))
TWO_ITEMS = _floor_page(("Alpha Zeta", "Bravo Yankee"))
ONE_ITEM = _floor_page(("Alpha Zeta",))


class _FloorGenerator(_HtmlGenerator):
    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, **missing):
        return super().generate(features, design_spec, generation_rules, model)


def _run_floor_engine(tmp_path: Path, monkeypatch, pages, evaluations, created=True):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": len(pages), "evaluation_threshold": 99.0,
        "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "best"}),
    })
    config = config.model_copy(update={"pipeline": pipeline, "content": config.content.model_copy(update={"freedom": "high"}), "browser": config.browser.model_copy(update={"enabled": False})})
    engine = IterationEngine(config=config, designer=_NoteDesigner(), generator=_FloorGenerator(pages), evaluator=_ScriptedEvaluator(evaluations))
    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(), run_root=tmp_path, data_dir=tmp_path / "data" / "index",
                        is_entry=True, created=created, brief=FLOOR_BRIEF if created else None)
    return engine.run_pages([page])


def _floor_result_json(tmp_path: Path) -> dict:
    import json

    return json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))


def test_a_higher_scoring_page_that_drops_brief_items_is_not_published(tmp_path: Path, monkeypatch) -> None:
    results = _run_floor_engine(tmp_path, monkeypatch, [ALL_ITEMS, ONE_ITEM], [_evaluation(6.0), _evaluation(9.0)])

    assert results[0].html == ALL_ITEMS
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == ALL_ITEMS
    result = _floor_result_json(tmp_path)
    assert result["pages"]["index"]["best_iteration"] == 1
    assert result["pages"]["index"]["floor_met"] is True
    assert result["floor_met"] is True


def test_when_every_page_drops_brief_items_the_fewest_drops_are_published_and_the_miss_is_logged(tmp_path: Path, monkeypatch, caplog) -> None:
    with caplog.at_level("WARNING", logger="wra.core.iteration"):
        results = _run_floor_engine(tmp_path, monkeypatch, [ONE_ITEM, TWO_ITEMS], [_evaluation(8.0), _evaluation(5.0)])

    assert results[0].html == TWO_ITEMS
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == TWO_ITEMS
    result = _floor_result_json(tmp_path)
    assert result["pages"]["index"]["floor_met"] is False
    assert len(result["pages"]["index"]["floor_violations"]) == 1
    assert results[0].floor_violations == result["pages"]["index"]["floor_violations"]
    assert any("floor not met" in record.message for record in caplog.records)


def test_a_redesign_page_is_selected_by_score_alone(tmp_path: Path, monkeypatch) -> None:
    results = _run_floor_engine(tmp_path, monkeypatch, [ALL_ITEMS, ONE_ITEM], [_evaluation(6.0), _evaluation(9.0)], created=False)

    assert results[0].html == ONE_ITEM
    result = _floor_result_json(tmp_path)
    assert result["pages"]["index"]["best_iteration"] == 2
    assert result["pages"]["index"]["floor_met"] is True


# --- every page is published from one site iteration -------------------------

def test_a_page_run_keeps_every_result_by_iteration() -> None:
    state = _state()
    state.record(_result(1, _evaluation(7.0)))
    state.record(_result(2, _evaluation(4.0)))
    assert sorted(state.results) == [1, 2]
    assert state.results[2].iteration == 2


def test_a_multi_page_run_publishes_every_page_from_one_iteration(tmp_path: Path, monkeypatch) -> None:
    import json

    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": 3, "evaluation_threshold": 99.0,
        "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "best"}),
    })
    config = config.model_copy(update={"pipeline": pipeline})
    designer = _Designer()
    designer.plan = lambda features, design_constraints, model, think=None, timeout=None, allow_forms=True: _spec("#abc")
    designer.revise = lambda features, previous_design_spec, previous_html, evaluation, design_constraints, model, think=None, timeout=None, allow_forms=True: _spec("#abc")
    engine = IterationEngine(config=config, designer=designer, generator=_Generator(), evaluator=_Evaluator([6.0, 6.0, 9.0, 3.0, 7.0, 9.0]))
    pages = [PreparedPage(slug=slug, relative=f"{slug}.html", html="", features=FeatureModel(), run_root=tmp_path,
                          data_dir=tmp_path / "data" / slug, is_entry=slug == "index") for slug in ("index", "about")]

    results = engine.run_pages(pages)

    assert [result.iteration for result in results] == [3, 3]
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>v5</html>"
    assert (tmp_path / "about.html").read_text(encoding="utf-8") == "<html>v6</html>"
    published = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert {page["best_iteration"] for page in published["pages"].values()} == {3}
    assert published["best_iteration"] == 3


def test_an_unscored_result_is_not_kept_for_the_site_choice() -> None:
    state = _state()
    state.record(_result(1, _evaluation(7.0)))
    state.record(_result(2, None))
    assert list(state.results) == [1]


def test_the_warning_for_a_run_without_a_site_iteration_names_its_cause(caplog) -> None:
    from wra.core.output import OutputManager

    engine = _engine(_config(patience=0))
    manager = OutputManager(Path("."), "best")
    manager._order = ["index", "about"]

    with caplog.at_level("WARNING", logger="wra.core.iteration"):
        engine._finalize_pages([_state(), _state()], manager)
        manager.complete_iteration(1)
        engine._finalize_pages([_state(), _state()], manager)

    messages = [record.getMessage() for record in caplog.records if "site iteration" in record.getMessage()]
    assert "stopped before any iteration completed" in messages[0]
    assert "No completed iteration has every page scored" in messages[1]


# --- adopting a result that repairs a stuck reveal ----------------------------

def _browser(forced_visible: int) -> BrowserEvaluationResult:
    return BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="desktop", width=1280, height=800, forced_visible=forced_visible)])


def _stuck_best(score: float = 7.625) -> _PageRun:
    state = _state()
    first = _result(1, _evaluation(score))
    first.browser = _browser(1)
    state.record(first)
    return state


def _candidate(score: float, forced_visible: int = 0) -> SimpleNamespace:
    result = _result(2, _evaluation(score))
    result.browser = _browser(forced_visible)
    return result


def test_a_result_repairing_a_stuck_reveal_is_adopted_at_a_slightly_lower_score() -> None:
    state = _stuck_best()
    candidate = _candidate(7.25)

    assert state.record(candidate)
    assert state.best is candidate
    assert state.base is candidate
    assert state.stalled == 0


def test_a_result_repairing_a_stuck_reveal_is_adopted_at_an_equal_score() -> None:
    state = _stuck_best(7.25)

    assert state.record(_candidate(7.25))
    assert state.best.iteration == 2


def test_a_result_repairing_a_stuck_reveal_is_not_adopted_beyond_the_tolerance() -> None:
    state = _stuck_best()

    assert not state.record(_candidate(7.0))
    assert state.best.iteration == 1
    assert state.stalled == 1


def test_a_result_that_is_still_stuck_is_not_adopted_at_an_equal_score() -> None:
    state = _stuck_best(7.25)

    assert not state.record(_candidate(7.25, forced_visible=2))
    assert state.best.iteration == 1


def test_a_result_repairing_a_stuck_reveal_is_not_adopted_with_regressions() -> None:
    state = _stuck_best()

    assert not state.record(_candidate(7.25), regressions=["lost item A"])
    assert state.best.iteration == 1


def _clean_best(score: float = 7.25) -> _PageRun:
    state = _state()
    first = _result(1, _evaluation(score))
    first.browser = _browser(0)
    state.record(first)
    return state


def test_a_stuck_result_within_the_tolerance_does_not_replace_a_clean_best() -> None:
    state = _clean_best()

    assert not state.record(_candidate(7.5, forced_visible=1))
    assert state.best.iteration == 1
    assert state.stalled == 1


def test_a_stuck_result_beyond_the_tolerance_replaces_a_clean_best() -> None:
    state = _clean_best()

    assert state.record(_candidate(7.8, forced_visible=1))
    assert state.best.iteration == 2


SOURCE_LINK = "https://github.com/name0825/Token-Monitor"


def _link_state(best_score: float, best_violations: list[str] | None = None) -> _PageRun:
    page = PreparedPage(slug="index", relative="index.html", html="", run_root=Path("."), data_dir=Path("."), is_entry=True,
                        features=FeatureModel(content={"links": [{"text": "source", "href": SOURCE_LINK}]}))
    state = _PageRun(page=page)
    best = _result(1, _evaluation(best_score))
    best.floor_violations = best_violations or []
    state.record(best)
    return state


def _with_link(iteration: int, score: float, violations: list[str] | None = None) -> SimpleNamespace:
    result = _result(iteration, _evaluation(score))
    result.html = f'<a href="{SOURCE_LINK}">source</a>'
    result.floor_violations = violations or []
    return result


def test_a_candidate_restoring_a_lost_source_link_within_tolerance_becomes_the_best() -> None:
    state = _link_state(9.25)
    candidate = _with_link(2, 9.0)

    assert state.record(candidate)
    assert state.best is candidate


def test_a_candidate_restoring_a_lost_source_link_beyond_tolerance_is_not_adopted() -> None:
    state = _link_state(9.25)

    assert not state.record(_with_link(2, 8.5))
    assert state.best.iteration == 1


def test_successive_link_restorations_cannot_drift_below_the_tolerance_of_the_peak() -> None:
    other_link = "https://github.com/name0825/WRA"
    page = PreparedPage(slug="index", relative="index.html", html="", run_root=Path("."), data_dir=Path("."), is_entry=True,
                        features=FeatureModel(content={"links": [{"text": "source", "href": SOURCE_LINK}, {"text": "wra", "href": other_link}]}))
    state = _PageRun(page=page)
    state.record(_result(1, _evaluation(9.25)))
    first = _result(2, _evaluation(8.9))
    first.html = f'<a href="{SOURCE_LINK}">source</a>'
    second = _result(3, _evaluation(8.6))
    second.html = f'<a href="{SOURCE_LINK}">source</a><a href="{other_link}">wra</a>'

    assert state.record(first)
    assert not state.record(second)
    assert state.best is first


def test_a_reveal_repair_cannot_stack_its_tolerance_on_a_link_restoration_below_the_peak() -> None:
    state = _link_state(9.25)
    state.best.browser = _browser(1)
    restored = _with_link(2, 8.75)
    restored.browser = _browser(1)
    repaired = _with_link(3, 8.25)
    repaired.browser = _browser(0)

    assert state.record(restored)
    assert not state.record(repaired)
    assert state.best is restored


def test_link_restoration_is_never_adopted_with_regressions_or_more_floor_violations() -> None:
    state = _link_state(9.25)
    assert not state.record(_with_link(2, 9.0), ["regression: x"])
    assert not state.record(_with_link(3, 9.0, ["brief fact missing from page: A"]))
    assert state.best.iteration == 1


def test_a_candidate_that_fixes_an_inherited_link_misplacement_is_adopted_within_tolerance() -> None:
    features = FeatureModel(content={"links": [
        {"text": "a", "href": "https://x.io/dmw", "section": "DMW"}, {"text": "a", "href": "https://x.io/wra", "section": "WRA"}]})
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=Path("."), data_dir=Path("."), is_entry=True)
    state = _PageRun(page=page)
    shifted = '<h3>DMW</h3><a href="https://x.io/wra">a</a><h3>WRA</h3><a href="https://x.io/dmw">a</a>'
    correct = '<h3>DMW</h3><a href="https://x.io/dmw">a</a><h3>WRA</h3><a href="https://x.io/wra">a</a>'
    best = _result(1, _evaluation(8.0))
    best.html = shifted
    state.record(best)
    fixed = _result(2, _evaluation(7.8))
    fixed.html = correct

    assert state.restores_source_links(fixed.html, 7.8, 0, [])
    assert not state.restores_source_links(best.html, 7.8, 0, [])


def test_a_candidate_that_only_renames_the_heading_does_not_restore_a_misplaced_link() -> None:
    features = FeatureModel(content={"links": [
        {"text": "a", "href": "https://x.io/dmw", "section": "DMW"}, {"text": "a", "href": "https://x.io/wra", "section": "WRA"}]})
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=Path("."), data_dir=Path("."), is_entry=True)
    state = _PageRun(page=page)
    best = _result(1, _evaluation(8.0))
    best.html = '<h3>DMW</h3><a href="https://x.io/wra">a</a><h3>WRA</h3><a href="https://x.io/dmw">a</a>'
    state.record(best)
    renamed = _result(2, _evaluation(7.8))
    renamed.html = '<h3>Data</h3><a href="https://x.io/dmw">a</a><h3>Web</h3><a href="https://x.io/wra">a</a>'

    assert not state.restores_source_links(renamed.html, 7.8, 0, [])


class _FixedGenerator:
    def __init__(self, html: str) -> None:
        self.html = html

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, previous_html=None, spec_changes=None, defect_history=None):
        return self.html


def _engine_and_manager(tmp_path: Path, monkeypatch, html: str, scores):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})})
    config = config.model_copy(update={"pipeline": pipeline})
    engine = IterationEngine(config=config, designer=_Designer(), generator=_FixedGenerator(html), evaluator=_Evaluator(scores))
    from wra.core.output import OutputManager
    output_manager = OutputManager(tmp_path, "best")
    saved = []
    original_save = output_manager.save_iteration

    def spy_save(**kwargs):
        saved.append(kwargs)
        return original_save(**kwargs)

    monkeypatch.setattr(output_manager, "save_iteration", spy_save)
    return engine, output_manager, saved


def test_the_lead_page_keeps_its_own_header_when_the_cached_one_would_break_its_anchors(tmp_path: Path, monkeypatch) -> None:
    from dataclasses import replace
    from wra.validator.anchors import find_broken_anchors

    old = '<html><body><header><nav><a href="#education-awards">E</a><a href="projects.html">P</a></nav></header><main><section id="education-awards">x</section></main><footer>old footer</footer></body></html>'
    redesigned = '<html><body><header><nav><a href="#education">E</a></nav></header><main><section id="education">x</section></main><footer>new footer</footer></body></html>'
    engine, output_manager, saved = _engine_and_manager(tmp_path, monkeypatch, redesigned, [8.0])
    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(), run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True)
    state = _PageRun(page=page)
    state.chrome = replace(extract_site_chrome(old), file="index.html")

    engine._run_one_iteration(state, 1, None, output_manager, tmp_path / ".browser_tmp")

    assert find_broken_anchors(saved[0]["html"]) == []
    assert 'href="#education"' in saved[0]["html"] and 'href="#education-awards"' not in saved[0]["html"]
    assert "old footer" in saved[0]["html"]


def test_a_candidate_that_restores_source_links_is_saved_as_a_repair(tmp_path: Path, monkeypatch) -> None:
    features = FeatureModel(content={"links": [
        {"text": "a", "href": "https://x.io/dmw", "section": "DMW"}, {"text": "a", "href": "https://x.io/wra", "section": "WRA"}]})
    shifted = '<h3>DMW</h3><a href="https://x.io/wra">a</a><h3>WRA</h3><a href="https://x.io/dmw">a</a>'
    correct = '<h3>DMW</h3><a href="https://x.io/dmw">a</a><h3>WRA</h3><a href="https://x.io/wra">a</a>'
    engine, output_manager, saved = _engine_and_manager(tmp_path, monkeypatch, correct, [7.8])
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True)
    state = _PageRun(page=page)
    best = _result(1, _evaluation(8.0))
    best.html, best.design_spec = shifted, make_spec()
    best.validation = None
    state.record(best)
    output_manager.save_iteration(iteration=1, slug="index", html=shifted, score=8.0)

    engine._run_one_iteration(state, 2, None, output_manager, tmp_path / ".browser_tmp")

    assert saved[-1]["repairs"] is True
    assert output_manager._best["index"].html == correct


@pytest.mark.parametrize("fixed_header, calls", [(False, 1), (True, 0)])
def test_the_menu_repair_is_redone_only_after_the_header_was_really_swapped(tmp_path: Path, monkeypatch, fixed_header: bool, calls: int) -> None:
    from dataclasses import replace

    lead = '<html><body><header><nav><a href="projects.html">P</a></nav></header><main>x</main><footer>old footer</footer></body></html>'
    redesigned = '<html><body><header><nav><a href="projects.html">Q</a></nav></header><main>x</main><footer>new footer</footer></body></html>'
    engine, output_manager, _ = _engine_and_manager(tmp_path, monkeypatch, redesigned, [8.0])
    page = PreparedPage(slug="about", relative="about.html", html="", features=FeatureModel(), run_root=tmp_path, data_dir=tmp_path / "data" / "about", is_entry=False)
    state = _PageRun(page=page)
    state.chrome = replace(extract_site_chrome(lead), file="index.html", fixed_header=fixed_header)
    reapplied = []
    for name in ("reapply_menu_position", "reapply_menu_toggle", "reapply_anchor_offset", "repair_invisible_focus"):
        monkeypatch.setattr(f"wra.core.iteration.{name}", lambda html, asset_root=None, name=name: reapplied.append(name) or (html, []))

    engine._run_one_iteration(state, 1, None, output_manager, tmp_path / ".browser_tmp")

    assert reapplied == ["reapply_menu_position", "reapply_menu_toggle", "reapply_anchor_offset"] * calls + ["repair_invisible_focus"]


def test_a_source_page_fails_the_floor_on_defects_the_redesign_introduced() -> None:
    from wra.browser.models import ClippedTextElement
    from wra.core.iteration import collect_floor_violations

    page = replace(_state().page, html="<html><body><p>Body</p></body></html>")
    mislabeled = '<html><body><a href="https://github.com/name0825">GitHub 저장소 보기</a></body></html>'
    clipped = BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="mobile", width=390, height=844, clipped_text_elements=[ClippedTextElement(container="div.card", container_width=300, clipped_px=60, text="cut")])])

    assert any("does not match" in item for item in collect_floor_violations(page, mislabeled, "low"))
    assert any(item.startswith(MOBILE_MENU_PREFIX) for item in collect_floor_violations(page, page.html, "low", UNOPENED_MENU))
    assert collect_floor_violations(page, page.html, "low", clipped)


@pytest.mark.parametrize("created", [True, False])
def test_a_small_table_with_a_hidden_column_fails_the_floor(created: bool) -> None:
    from wra.browser.models import ClippedTable
    from wra.core.iteration import collect_floor_violations

    page = replace(_state().page, html="<html><body><p>Body</p></body></html>", created=created)
    table = ClippedTable(selector="table.x", container="div.y", overflow_x="auto", table_width=600, container_width=342, columns=3, hidden_columns=["Email"])
    hidden = BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="mobile", width=390, height=844, clipped_tables=[table])])

    assert any(item.startswith("Hidden table column:") for item in collect_floor_violations(page, page.html, "low", hidden))


def test_a_source_page_does_not_fail_the_floor_on_what_it_inherited_or_cannot_judge() -> None:
    from wra.core.iteration import collect_floor_violations

    page = _state().page
    page = replace(page, html='<html><body><a href="#">GitHub 저장소 보기</a><a href="https://github.com/name0825">GitHub 저장소 보기</a><a href="#gone">x</a></body></html>')
    nav_missing = BrowserEvaluationResult(enabled=True, mobile_menu=MobileMenuProbe(toggle=None, width=390, opened=False, keyboard_opened=False, nav_missing=True, sections=4))
    narrow = BrowserEvaluationResult(enabled=True, narrow_scroll_width=500)
    page = replace(page, source_narrow_width=500)

    assert collect_floor_violations(page, page.html, "low") == []
    assert collect_floor_violations(page, page.html, "low", nav_missing) == []
    assert collect_floor_violations(page, page.html, "low", narrow) == []
    page = replace(page, created=True)
    assert any(item.startswith(MOBILE_MENU_PREFIX) for item in collect_floor_violations(page, "<p>x</p>", "low", nav_missing))


def test_a_script_built_source_page_is_compared_with_its_rendered_dom() -> None:
    from wra.core.iteration import collect_floor_violations

    kept = '<html><body><a href="#">GitHub 저장소 보기</a><a href="#gone">x</a></body></html>'
    page = replace(_state().page, html='<html><body><div id="app"></div></body></html>', fact_source_html=kept)

    assert collect_floor_violations(page, kept, "low") == []


@pytest.mark.parametrize("created,source_width,candidate_width,violated,measured", [
    (True, 500, 387, True, 0),
    (False, 320, 387, True, 1),
    (False, None, 387, True, 1),
    (False, 500, 387, False, 1),
    (False, 320, 325, False, 0),
])
def test_only_an_overflow_the_redesign_introduced_blocks_a_source_page(tmp_path: Path, monkeypatch, created, source_width, candidate_width, violated, measured) -> None:
    engine, output_manager, _ = _engine_and_manager(tmp_path, monkeypatch, "<html><body><main>x</main></body></html>", [8.0, 8.0])
    engine._config = engine._config.model_copy(update={"browser": engine._config.browser.model_copy(update={"enabled": True})})
    browser = _ScriptedBrowser([BrowserEvaluationResult(enabled=True, narrow_scroll_width=candidate_width)], source_width=source_width)
    engine._browser_evaluator = browser
    seen: list[str] = []
    evaluate = engine._evaluator.evaluate

    def spy(*args, **kwargs):
        seen.extend(kwargs["visual_findings"])
        return evaluate(*args, **kwargs)

    engine._evaluator.evaluate = spy
    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(), run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=created)
    state = _PageRun(page=page)

    results = [engine._run_one_iteration(state, iteration, None, output_manager, tmp_path / ".browser_tmp") for iteration in (1, 2)]

    assert all(any("320px" in item for item in result.floor_violations) is violated for result in results)
    assert browser.source_calls == measured
    if violated:
        assert any("320px" in item for item in seen)


def test_hangul_tracking_is_repaired_again_after_the_site_chrome_and_before_focus(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []

    def spy(name):
        def repair(html, asset_root=None):
            calls.append(name)
            return html, []

        return repair

    monkeypatch.setattr("wra.core.iteration.repair_small_hangul_tracking", spy("tracking"))
    monkeypatch.setattr("wra.core.iteration.repair_invisible_focus", spy("focus"))

    _run_site(tmp_path, monkeypatch, [WORKING_MENU, WORKING_MENU], iterations=2)

    assert calls and calls == ["tracking", "focus"] * (len(calls) // 2)
