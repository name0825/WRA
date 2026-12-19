from dataclasses import replace
from pathlib import Path

from test_generator import make_spec
from test_hill_climbing import _config, _evaluation, _HtmlGenerator
from test_iteration_brief import _RecordingEvaluator, _SpecDesigner, _page
from test_refiner import BETTER, PAGE, ReplyClient, _evaluation as _refiner_evaluation, _refiner
from wra.core.iteration import IterationEngine, collect_fact_loss_findings, collect_missing_brief_facts
from wra.core.models import FeatureModel
from wra.generator.generator import HTMLGenerator
from wra.validator.brief_facts import MISSING_BRIEF_FACT_PREFIX, find_dropped_brief_facts, locate_brief_facts
from wra.validator.html import HTMLValidationResult

BRIEF = """sections:
  - id: education
    items:
      - date: 2026.03 ~
        title: 영남대학교 정보통신공학과 복학
      - date: 2023.03
        title: 영남대학교 정보통신공학과 입학
  - id: projects
    items:
      - name: Home Lab
        stack: [Proxmox, Tailscale]
        link: https://github.com/name0825/homelab
"""
EMPTY_PAGE = "<html><body><main><p>nothing here</p></main></body></html>"
ENTRY = "- date: 2026.03 ~ | title: 영남대학교 정보통신공학과 복학"


def test_a_dropped_date_carries_the_whole_brief_entry_it_came_from() -> None:
    located = locate_brief_facts(BRIEF, find_dropped_brief_facts(EMPTY_PAGE, BRIEF))

    by_fact = {item["fact"]: item["source_line"] for item in located}
    assert by_fact["2026.03"] == ENTRY
    assert by_fact["2023.03"] == "- date: 2023.03 | title: 영남대학교 정보통신공학과 입학"
    assert "https://github.com/name0825/homelab" in by_fact["https://github.com/name0825/homelab"]
    assert "Proxmox" in by_fact["Proxmox"]
    assert "Home Lab" in by_fact["Proxmox"]


def test_a_brief_url_requires_its_destination_fragment() -> None:
    brief = "Hours https://example.org/guide#hours"
    wrong = '<a href="https://example.org/guide#faq">Hours</a>'
    correct = '<a href="https://example.org/guide#hours">Hours</a>'
    assert any("guide#hours" in finding for finding in find_dropped_brief_facts(wrong, brief))
    assert find_dropped_brief_facts(correct, brief) == []


def test_a_spaced_date_in_the_brief_is_located() -> None:
    brief = "## 경력\n- 2022. 03 입사\n"

    located = locate_brief_facts(brief, [f"{MISSING_BRIEF_FACT_PREFIX}: date 2022.03"])

    assert located == [{"fact": "2022.03", "source_line": "- 2022. 03 입사"}]


def test_findings_that_are_not_brief_facts_are_ignored() -> None:
    assert locate_brief_facts(BRIEF, ["corrupted source token: 'A' rendered as 'B'"]) == []


def test_the_scoring_list_is_still_capped_while_the_refiner_list_is_not(tmp_path: Path) -> None:
    brief = "\n".join(f"- Item{chr(97 + index)}{chr(97 + index)}x" for index in range(20))

    assert len(find_dropped_brief_facts(EMPTY_PAGE, brief)) == 12
    assert len(find_dropped_brief_facts(EMPTY_PAGE, brief, limit=40)) == 20
    page = _page(tmp_path, brief=brief)
    assert len(collect_fact_loss_findings(page, EMPTY_PAGE, "madmax")) == 12
    assert len(collect_missing_brief_facts(page, EMPTY_PAGE, "madmax")) == 20


def test_no_facts_are_collected_where_coverage_is_enforced_or_the_page_is_not_a_brief_entry(tmp_path: Path) -> None:
    assert collect_missing_brief_facts(_page(tmp_path, brief=BRIEF), EMPTY_PAGE, "low") == []
    assert collect_missing_brief_facts(_page(tmp_path, brief=BRIEF, is_entry=False), EMPTY_PAGE, "madmax") == []
    assert collect_missing_brief_facts(_page(tmp_path, brief=BRIEF, created=False), EMPTY_PAGE, "madmax") == []


def test_the_refiner_prompt_carries_the_verbatim_source_lines() -> None:
    client = ReplyClient(BETTER)
    facts = locate_brief_facts(BRIEF, find_dropped_brief_facts(EMPTY_PAGE, BRIEF))

    _refiner(client).refine(FeatureModel(), PAGE, _refiner_evaluation(), missing_brief_facts=facts)

    prompt = client.prompts[0]
    assert "missing_brief_facts:" in prompt
    assert ENTRY in prompt
    assert "`missing_brief_facts`" in prompt


def test_the_refiner_prompt_has_no_block_without_missing_facts() -> None:
    client = ReplyClient(BETTER)

    _refiner(client).refine(FeatureModel(), PAGE, _refiner_evaluation())

    assert "missing_brief_facts:\n" not in client.prompts[0]


def test_the_generator_prompt_carries_the_verbatim_source_lines() -> None:
    facts = locate_brief_facts(BRIEF, find_dropped_brief_facts(EMPTY_PAGE, BRIEF))

    prompt = HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True, facts)

    assert "restore every one verbatim" in prompt
    assert ENTRY in prompt
    assert "restore every one verbatim" not in HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True, None)


class _SpyGenerator(_HtmlGenerator):
    def __init__(self, pages) -> None:
        super().__init__(pages)
        self.facts: list = []

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, missing_brief_facts=None, defect_history=None):
        self.facts.append(missing_brief_facts)
        return super().generate(features, design_spec, generation_rules, model, think, timeout, asset_root, preserve_facts)


def test_a_redesign_hands_the_generator_what_the_best_page_dropped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    config = config.model_copy(update={
        "pipeline": config.pipeline.model_copy(update={"max_iterations": 2, "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})}),
        "content": config.content.model_copy(update={"freedom": "madmax"}),
    })
    generator = _SpyGenerator([EMPTY_PAGE])
    engine = IterationEngine(config=config, designer=_SpecDesigner(), generator=generator, evaluator=_RecordingEvaluator([_evaluation(7.0), _evaluation(7.0)]))

    engine.run_pages([_page(tmp_path, brief=BRIEF)])

    assert generator.facts[0] is None
    assert any(item["source_line"] == ENTRY for item in generator.facts[1])


def test_a_spaced_full_date_is_compared_to_the_day() -> None:
    assert find_dropped_brief_facts("<p>2024. 1. 5.</p>", "2024.1.5") == []
    assert find_dropped_brief_facts("<p>2024.1.9</p>", "2024. 1. 5.") != []
    assert find_dropped_brief_facts("<p>2024. 1. 5.</p>", "2024. 1. 5.") == []


def test_a_short_latin_token_is_not_matched_inside_another_word() -> None:
    assert find_dropped_brief_facts("<p>email google</p>", "- AI\n- Go\n") != []
    assert find_dropped_brief_facts("<p>AI and Go</p>", "- AI\n- Go\n") == []


SOURCE_PAGE = "<html><body><main><dl><div><dt>Brightness</dt><dd>800 lm</dd></div></dl></main></body></html>"


def _source_page(tmp_path: Path, html: str = SOURCE_PAGE):
    return replace(_page(tmp_path, created=False, brief=""), html=html)


class _SourceSpyGenerator(_HtmlGenerator):
    def __init__(self, pages) -> None:
        super().__init__(pages)
        self.findings: list = []

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, missing_brief_facts=None, source_fact_findings=None, defect_history=None):
        self.findings.append(source_fact_findings)
        return super().generate(features, design_spec, generation_rules, model, think, timeout, asset_root, preserve_facts)


def _two_iteration_config(freedom: str):
    config = _config(patience=0)
    return config.model_copy(update={
        "pipeline": config.pipeline.model_copy(update={"max_iterations": 2, "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})}),
        "content": config.content.model_copy(update={"freedom": freedom}),
    })


def _run_source_page(tmp_path: Path, monkeypatch, freedom: str, page) -> _SourceSpyGenerator:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    generator = _SourceSpyGenerator([EMPTY_PAGE])
    engine = IterationEngine(config=_two_iteration_config(freedom), designer=_SpecDesigner(), generator=generator, evaluator=_RecordingEvaluator([_evaluation(7.0), _evaluation(7.0)]))
    engine.run_pages([page])
    return generator


def test_a_redesign_hands_the_generator_the_source_facts_a_source_page_dropped(tmp_path: Path, monkeypatch) -> None:
    generator = _run_source_page(tmp_path, monkeypatch, "madmax", _source_page(tmp_path))

    assert generator.findings[0] is None
    assert any("800" in finding for finding in generator.findings[1])


def test_source_fact_findings_are_not_sent_for_created_pages_or_enforced_coverage(tmp_path: Path, monkeypatch) -> None:
    created = _run_source_page(tmp_path, monkeypatch, "madmax", _page(tmp_path))
    enforced = _run_source_page(tmp_path, monkeypatch, "low", _source_page(tmp_path))

    assert created.findings == [None, None]
    assert enforced.findings == [None, None]


def test_source_fact_findings_are_capped(tmp_path: Path) -> None:
    from wra.core.iteration import _MAX_MISSING_BRIEF_FACTS, _source_fact_kwargs

    rows = "".join(f"<p>{index + 100} kg</p>" for index in range(_MAX_MISSING_BRIEF_FACTS + 10))
    page = _source_page(tmp_path, f"<html><body><main>{rows}</main></body></html>")

    assert len(collect_fact_loss_findings(page, EMPTY_PAGE, "madmax")) > _MAX_MISSING_BRIEF_FACTS
    assert len(_source_fact_kwargs(page, EMPTY_PAGE, "madmax")["source_fact_findings"]) == _MAX_MISSING_BRIEF_FACTS


def test_the_generator_prompt_lists_source_fact_findings_only_when_given() -> None:
    findings = ["dropped quantity: '800 lm' is in the source but not on the page"]

    prompt = HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True, None, findings)

    assert "Source facts the previous page dropped" in prompt
    assert "- dropped quantity: '800 lm'" in prompt
    assert "Source facts the previous page dropped" not in HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True, None, None)


FULL_PAGE = '<html><body><main><p>영남대학교 정보통신공학과 복학 2026.03 ~</p><p>영남대학교 정보통신공학과 입학 2023.03</p><a href="https://github.com/name0825/homelab">Home Lab</a><p>Proxmox Tailscale</p></main></body></html>'
WITHOUT_RESUME = FULL_PAGE.replace("2026.03", "")
WITHOUT_ADMISSION = FULL_PAGE.replace("2023.03", "")


class _KwargGenerator(_HtmlGenerator):
    def __init__(self, pages) -> None:
        super().__init__(pages)
        self.received: list[dict] = []

    def generate(self, features, design_spec, generation_rules, model, think=None, timeout=None, asset_root=None, preserve_facts=False, **kwargs):
        self.received.append(kwargs)
        return super().generate(features, design_spec, generation_rules, model, think, timeout, asset_root, preserve_facts)


def _run_rejections(tmp_path: Path, monkeypatch, pages, scores) -> _KwargGenerator:
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    config = config.model_copy(update={
        "pipeline": config.pipeline.model_copy(update={"max_iterations": len(pages), "evaluation_threshold": 99.0, "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}), "output": config.pipeline.output.model_copy(update={"save_mode": "best"})}),
        "content": config.content.model_copy(update={"freedom": "madmax"}),
    })
    generator = _KwargGenerator(pages)
    engine = IterationEngine(config=config, designer=_SpecDesigner(), generator=generator, evaluator=_RecordingEvaluator([_evaluation(score) for score in scores]))
    engine.run_pages([_page(tmp_path, brief=BRIEF)])
    return generator


def test_facts_dropped_by_successive_rejected_attempts_reach_the_generator_until_one_is_adopted(tmp_path: Path, monkeypatch) -> None:
    generator = _run_rejections(tmp_path, monkeypatch, [FULL_PAGE, WITHOUT_RESUME, WITHOUT_ADMISSION, FULL_PAGE + "\n", FULL_PAGE], [7.0, 6.0, 6.0, 8.0, 6.0])

    received = generator.received
    assert all("at_risk_facts" not in kwargs for kwargs in (received[0], received[1], received[4]))
    assert [fact["fact"] for fact in received[2]["at_risk_facts"]] == ["2026.03"]
    assert [fact["fact"] for fact in received[3]["at_risk_facts"]] == ["2026.03", "2023.03"]
    assert "missing_brief_facts" not in received[3]


def test_at_risk_facts_leave_out_what_the_base_already_lacks(tmp_path: Path) -> None:
    from wra.core.iteration import _generation_fact_kwargs
    from wra.core.iteration import _PageRun

    state = _PageRun(page=_page(tmp_path, brief=BRIEF))
    missing = collect_missing_brief_facts(state.page, EMPTY_PAGE, "madmax")
    state.lost_facts = [missing[0], {"fact": "Elsewhere", "source_line": "- Elsewhere"}]

    kwargs = _generation_fact_kwargs(state, EMPTY_PAGE, "madmax")

    assert kwargs["missing_brief_facts"] == missing
    assert kwargs["at_risk_facts"] == [{"fact": "Elsewhere", "source_line": "- Elsewhere"}]
    assert "at_risk_facts" not in _generation_fact_kwargs(replace(state, lost_facts=[missing[0]]), EMPTY_PAGE, "madmax")


def test_facts_the_base_already_lacks_do_not_take_room_among_the_lost_ones(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from wra.core.iteration import _PageRun, _remember_lost_facts

    state = _PageRun(page=_page(tmp_path, brief=BRIEF), base=SimpleNamespace(html=WITHOUT_RESUME))
    _remember_lost_facts(state, FULL_PAGE.replace("2026.03", "").replace("2023.03", ""), "madmax")

    assert [fact["fact"] for fact in state.lost_facts] == ["2023.03"]
