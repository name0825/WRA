import json
import logging
from types import SimpleNamespace

import pytest

from support import sample_config_data
from test_generator import make_spec
from test_hill_climbing import FULL, PHONE, _HtmlGenerator, _NoteDesigner, _ScriptedEvaluator, _config, _evaluation, _refining_engine
from test_revision_routes import _ChangingDesigner, _FailingRefiner, _OverflowGenerator, _run
from wra.browser.models import BrowserEvaluationResult, BrowserViewportResult, ContrastFailure
from wra.core.iteration import IterationEngine, _colour_or_type_defect
from wra.core.models import FeatureModel, WRAConfig
from wra.core.output import OutputManager
from wra.core.preparation import PreparedPage
from wra.validator.adherence import DIRECTIVE_PREFIX, FRAMEWORK_THEME_PREFIX, ROLE_PREFIX
from wra.validator.html import HTMLValidationResult
from wra.validator.visual import HOVER_CONTRAST_PREFIX, LOW_CONTRAST_PREFIX, MOBILE_MENU_PREFIX


def _base(evaluation=None, **fields):
    return SimpleNamespace(evaluation=evaluation or _evaluation(8.0), browser=BrowserEvaluationResult(enabled=False), **fields)


def _policy(lock: bool = True, route: str = "redesign", **kwargs):
    constraints = _refining_engine(lock_tokens=lock)._build_design_constraints(2, route=route, **kwargs)
    return constraints.get("variation_policy")


def test_the_lock_is_off_by_default():
    assert WRAConfig.model_validate(sample_config_data()).pipeline.revision.lock_tokens is False
    assert _policy(False, base_spec=make_spec())["type"] == "soft_guidance"


def test_the_lock_carries_the_base_tokens_and_one_structural_axis():
    spec = make_spec()
    policy = _policy(base_spec=spec)

    assert policy["lock_tokens"] is True
    assert policy["color_system"] == spec.design.color_system.model_dump()
    assert policy["typography"] == spec.design.typography.model_dump()
    assert policy["axis"] == "structure"


def test_consecutive_locked_redesigns_rotate_the_axis():
    assert [_policy(base_spec=make_spec(), lock_turn=turn)["axis"] for turn in range(4)] == ["structure", "density", "emphasis", "structure"]


@pytest.mark.parametrize("route", ["initial", "edit"])
def test_other_routes_keep_the_old_policy(route):
    assert _policy(route=route, base_spec=make_spec()) == _policy(False, route=route)


@pytest.mark.parametrize("kwargs,reason", [({}, "no base DesignSpec"), ({"base_spec": make_spec(), "colour_defect": "open defect: x"}, "open defect: x")])
def test_an_unlocked_redesign_says_why(caplog, kwargs, reason):
    caplog.set_level(logging.INFO)

    assert _policy(**kwargs)["type"] == "soft_guidance"
    assert f"Token lock not applied: {reason}" in caplog.text


_HOVER = BrowserViewportResult(name="mobile", width=390, height=844, hover_contrast_failures=[ContrastFailure(text="Go", ratio=1.2, foreground="#111111", background="#222222")])


@pytest.mark.parametrize("base", [
    _base(findings=[f"{LOW_CONTRAST_PREFIX} 1 element"]),
    _base(findings=[f"{HOVER_CONTRAST_PREFIX} 1 element"]),
    _base(findings=[f"{FRAMEWORK_THEME_PREFIX}: the page's own CSS overrides every design token"]),
    _base(findings=[f"{ROLE_PREFIX}: `body` computes to #fff, not a designed colour"]),
    _base(floor_violations=[f"{DIRECTIVE_PREFIX}: palette colours not used in the page CSS: #123456"]),
    _base(findings=[f"{DIRECTIVE_PREFIX}: fonts not referenced in the page CSS: Pretendard"]),
    _base(findings=['malformed CSS colour value "#zzz" is not a valid hex colour']),
    _base(findings=["[undeclared-css-var] at `--color-muted`: used 1 time(s)"]),
    _base(findings=['undefined CSS custom property referenced with no fallback: 1 found, e.g. "---font-body"']),
    _base(findings=[f"{MOBILE_MENU_PREFIX} the menu button `b` cannot be seen at 390px, its icon has the same colour as its background."]),
    _base(visual_inspection_findings=["headline colour is washed out"]),
    _base(visual_inspection_findings=["본문 글꼴이 깨져 보임"]),
    SimpleNamespace(evaluation=_evaluation(8.0), browser=BrowserEvaluationResult(enabled=True, viewports=[_HOVER])),
])
def test_a_colour_or_type_defect_unlocks(base):
    assert _colour_or_type_defect(base, 8.0)


@pytest.mark.parametrize("finding", [
    "Clipped text: hero",
    "[undeclared-css-var] at `--space-4`: used 1 time(s) (first in .btn--primary)",
    'undefined CSS custom property referenced with no fallback: 1 found, e.g. "--space-4"',
    "[undeclared-css-var] at `--border-radius`: used 1 time(s)",
    'malformed CSS numeric value "1-5rem" uses a hyphen where a decimal point belongs',
])
def test_an_unrelated_defect_does_not_unlock(finding):
    assert _colour_or_type_defect(_base(findings=[finding]), 8.0) is None


def _low(name: str, feedback: str):
    evaluation = _evaluation(8.0, **{name: 6.0})
    getattr(evaluation, name).feedback = feedback
    return _base(evaluation)


@pytest.mark.parametrize("name,feedback", [
    ("readability", "The palette is muddy."),
    ("readability", "색상 대비가 약하다."),
    ("readability", "Strong: clear headings. Weak: the contrast is thin."),
    ("visual_hierarchy", "Weak: the hero copy has low contrast."),
    ("originality", "Weak: a default palette."),
    ("originality", "Weak: generic typography."),
    ("visual_hierarchy", "Weak: the contrast is too low."),
    ("visual_hierarchy", "Weak: the lead lacks contrast against the background."),
    ("visual_hierarchy", "본문 대비가 낮다."),
    ("readability", "Strong: good. 약점: 대비가 낮다."),
    ("readability", "Strong: good. weak: contrast is thin."),
])
def test_colour_wording_unlocks_only_on_a_low_scoring_dimension(name, feedback):
    high = _evaluation(8.0)
    getattr(high, name).feedback = feedback

    assert _colour_or_type_defect(_low(name, feedback), 8.0)
    assert _colour_or_type_defect(_base(high), 8.0) is None


@pytest.mark.parametrize("name,feedback", [
    ("readability", "Weak: the paragraphs are long. Strong: the palette, font and contrast are excellent."),
    ("readability", "Strong: a cohesive color system."),
    ("readability", "강점: 색상과 글꼴이 좋다. 약점: 문단이 길다."),
    ("visual_hierarchy", "Weak: the CTA needs more contrast with the typographic scale of the headline."),
    ("originality", "Weak: nothing distinctive beyond the color choice."),
])
def test_praise_and_hierarchy_wording_do_not_unlock(name, feedback):
    assert _colour_or_type_defect(_low(name, feedback), 8.0) is None


@pytest.mark.parametrize("route", ["initial", "edit", "redesign"])
def test_the_flag_off_constraints_ignore_every_lock_argument(route):
    engine = _refining_engine()
    plain = engine._build_design_constraints(2, route=route)

    assert engine._build_design_constraints(2, route=route, base_spec=make_spec(), colour_defect="open defect: x", lock_turn=1) == plain


def _locking_config(monkeypatch):
    data = sample_config_data()
    data["pipeline"]["revision"] = {"mode": "auto", "lock_tokens": True}
    monkeypatch.setattr("test_hill_climbing.sample_config_data", lambda: data)


class _AxisDesigner(_NoteDesigner):
    def __init__(self):
        super().__init__()
        self.axes: dict[str, list] = {}

    def revise(self, features, previous_design_spec, previous_html, evaluation, design_constraints, *args, **kwargs):
        self.axes.setdefault(features.business.company_name, []).append(design_constraints["variation_policy"].get("axis"))
        return super().revise(features, previous_design_spec, previous_html, evaluation, design_constraints, *args, **kwargs)


class _NumberedGenerator:
    calls = 0

    def generate(self, *args, **kwargs):
        self.calls += 1
        return FULL.replace("</body>", f"<!-- {self.calls} --></body>")


def test_locked_redesigns_rotate_per_page_around_an_unlocked_one(tmp_path, monkeypatch):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    monkeypatch.setattr(OutputManager, "_write_json", lambda self, path, value: path.write_text(json.dumps(value, ensure_ascii=False, default=lambda item: getattr(item, "__dict__", str(item))), encoding="utf-8"))
    evaluations = []
    for score, feedback in ((7.0, ""), (7.2, "Weak: the palette is muddy."), (7.4, ""), (7.6, ""), (7.8, "")):
        evaluation = _evaluation(score)
        evaluation.readability.score, evaluation.readability.feedback = (6.0, feedback) if feedback else (score, "")
        evaluations += [evaluation, evaluation]
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={"max_iterations": 5, "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign", "lock_tokens": True})})
    config = config.model_copy(update={"pipeline": pipeline, "browser": config.browser.model_copy(update={"enabled": False})})
    designer = _AxisDesigner()
    engine = IterationEngine(config=config, designer=designer, generator=_NumberedGenerator(), evaluator=_ScriptedEvaluator(evaluations))
    pages = [PreparedPage(slug=slug, relative=f"{slug}.html", html="", features=FeatureModel(business={"company_name": slug, "phone": [PHONE]}), run_root=tmp_path, data_dir=tmp_path / "data" / slug, is_entry=slug == "index", created=True) for slug in ("index", "about")]

    engine.run_pages(pages)

    assert designer.axes == {slug: ["structure", None, "density", "emphasis"] for slug in ("index", "about")}


def test_a_failed_refiner_falls_back_to_a_locked_redesign(tmp_path, monkeypatch):
    _locking_config(monkeypatch)

    _, designer = _run(tmp_path, monkeypatch, "refine", _HtmlGenerator([FULL]), refiner=_FailingRefiner())

    assert designer.constraints[0]["variation_policy"]["axis"] == "structure"


def test_an_edit_overflow_falls_back_to_a_locked_redesign(tmp_path, monkeypatch):
    _locking_config(monkeypatch)

    _, designer = _run(tmp_path, monkeypatch, "edit", _OverflowGenerator([FULL]))

    assert "variation_policy" not in designer.constraints[0]
    assert designer.constraints[1]["variation_policy"]["axis"] == "structure"


def test_a_locked_redesign_reaches_the_designer_and_logs_the_tokens_it_changed(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)

    class _SpecDesigner(_ChangingDesigner):
        def plan(self, *args, **kwargs):
            return make_spec()

        def revise(self, *args, **kwargs):
            spec = super().revise(*args, **kwargs)
            spec.design.color_system.primary = "#f00"
            return spec

    _locking_config(monkeypatch)

    _, designer = _run(tmp_path, monkeypatch, "redesign", _HtmlGenerator([FULL]), designer=_SpecDesigner())

    assert designer.constraints[0]["variation_policy"]["lock_tokens"] is True
    assert "Locked tokens the designer changed anyway: color_system.primary" in caplog.text
