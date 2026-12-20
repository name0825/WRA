from dataclasses import replace
from pathlib import Path

import pytest

from test_generator import make_spec
from test_hill_climbing import _config, _evaluation, _HtmlGenerator
from test_iteration_brief import _RecordingEvaluator, _SpecDesigner, _page
from test_refiner import BETTER, PAGE, ReplyClient, _evaluation as _refiner_evaluation, _refiner
from wra.core.iteration import IterationEngine, collect_fact_loss_findings, collect_missing_brief_facts
from wra.core.models import FeatureModel
from wra.generator.generator import HTMLGenerator
from wra.validator.brief_facts import MISSING_BRIEF_FACT_PREFIX, brief_fact_sections, find_dropped_brief_facts, locate_brief_facts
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


ITEMS_BRIEF = """# Profile

## Projects

### DMW

* 설명: 집 안의 여러 컴퓨터를 한 화면에서 켜고 끄고 상태를 확인하는 장치 관리 도구입니다.
* 주요 기능: 장치 등록과 관리, Wake-on-LAN, 에이전트 기반 모니터링, 임계치 알림

### Token Monitor

* 설명: 사용량 한도와 남은 시간을 보여주는 오버레이입니다.
* 주요 기능: 사용량 표시, 임계치 알림
"""


def _items_page(dmw: str, monitor: str = "<li>사용량 표시</li><li>임계치 알림</li>") -> str:
    return (
        "<html><body><main>"
        f"<section><h3>DMW</h3><p>집 안의 여러 컴퓨터를 한 화면에서 한꺼번에 켜고 끄고 상태까지 확인하는 장치 관리 도구입니다.</p><ul>{dmw}</ul></section>"
        f"<section><h3>Token Monitor</h3><p>사용량 한도와 남은 시간을 보여주는 오버레이입니다.</p><ul>{monitor}</ul></section>"
        "</main></body></html>"
    )


DMW_FEATURES = "<li>Wake-on-LAN</li><li>에이전트 기반 모니터링</li>"


def _misplaced(html: str, brief: str = ITEMS_BRIEF) -> list[str]:
    return [finding for finding in find_dropped_brief_facts(html, brief, limit=1000) if "(missing under" in finding]


def test_a_member_present_only_under_another_item_is_reported_for_its_own_item() -> None:
    findings = find_dropped_brief_facts(_items_page(DMW_FEATURES), ITEMS_BRIEF, limit=1000)

    assert findings == [
        f'{MISSING_BRIEF_FACT_PREFIX}: item 장치 등록과 관리 (missing under "DMW")',
        f'{MISSING_BRIEF_FACT_PREFIX}: item 임계치 알림 (missing under "DMW")',
    ]


def test_the_misplaced_findings_come_last_and_the_limit_still_applies_after_them() -> None:
    brief = ITEMS_BRIEF + "\n## Skills\n\n- Rust\n"
    page = _items_page(DMW_FEATURES)
    page_wide = f"{MISSING_BRIEF_FACT_PREFIX}: item Rust"

    assert find_dropped_brief_facts(page, brief, limit=1000)[0] == page_wide
    assert find_dropped_brief_facts(page, brief, limit=1) == [page_wide]
    assert find_dropped_brief_facts(page, brief, limit=1000)[1:] == [
        f'{MISSING_BRIEF_FACT_PREFIX}: item 장치 등록과 관리 (missing under "DMW")',
        f'{MISSING_BRIEF_FACT_PREFIX}: item 임계치 알림 (missing under "DMW")',
    ]


def test_a_member_is_not_reported_twice_when_it_is_missing_page_wide() -> None:
    findings = find_dropped_brief_facts("<html><body><h3>DMW</h3><p>x</p><h3>Token Monitor</h3><p>y</p></body></html>", ITEMS_BRIEF, limit=1000)

    assert not _misplaced("<html><body><h3>DMW</h3><p>x</p><h3>Token Monitor</h3><p>y</p></body></html>")
    assert f"{MISSING_BRIEF_FACT_PREFIX}: item 임계치 알림" in findings


@pytest.mark.parametrize("dmw", [
    DMW_FEATURES + "<li>장치 등록과 관리</li><li>임계치 알림</li>",
    "<li>장치 등록과 관리</li><li>Wake-on-LAN</li><li>에이전트로 상태 모니터링</li><li>임계값 초과 시 알림</li>",
    "<li>Wake-on-LAN</li><li>에이전트 기반 모니터링</li><li>장치 등록과 관리</li><li>임계치가 넘으면 알림을 보냅니다</li>",
])
def test_a_member_told_under_its_own_item_in_any_wording_is_not_reported(dmw: str) -> None:
    assert not _misplaced(_items_page(dmw))


def test_a_feature_told_in_prose_in_its_own_card_is_not_reported() -> None:
    page = _items_page(DMW_FEATURES + "<li>장치 등록과 관리</li>").replace("장치 관리 도구입니다.", "장치 관리 도구입니다. 임계치 알림도 보냅니다.")

    assert not _misplaced(page)


def test_a_page_without_the_item_headings_reports_nothing_misplaced() -> None:
    page = "<html><body><main><h2>작업물</h2><p>DMW 장치 관리</p><p>임계치 알림 Wake-on-LAN 에이전트 모니터링</p></main></body></html>"

    assert not _misplaced(page)


def test_a_single_item_heading_found_covers_the_whole_page() -> None:
    page = '<html><body><main><section><h3>DMW</h3><p>장치 관리 도구</p></section><section><h3>그 밖의 것</h3><p>장치 등록과 관리 Wake-on-LAN 에이전트 모니터링 임계치 알림</p></section></main></body></html>'

    assert not _misplaced(page)


def test_text_before_the_heading_in_the_same_card_belongs_to_the_item() -> None:
    page = (
        "<html><body><main>"
        f'<div class="card"><p>장치 등록과 관리 임계치 알림</p><h3>DMW</h3><ul>{DMW_FEATURES}</ul></div>'
        '<div class="card"><h3>Token Monitor</h3><ul><li>사용량 표시</li><li>임계치 알림</li></ul></div>'
        "</main></body></html>"
    )

    assert not _misplaced(page)


def test_headings_without_wrapper_elements_cannot_tell_whose_text_follows() -> None:
    flat = "<html><body><h3>DMW</h3><p>{dmw}</p><h3>Token Monitor</h3><p>{monitor}</p></body></html>"

    assert not _misplaced(flat.format(dmw="장치 등록과 관리 Wake-on-LAN 에이전트 기반 모니터링", monitor="사용량 표시 임계치 알림"))


STACK_BRIEF = """# 박민재
## 프로젝트
### DMW
- 설명: 사내 장비를 한곳에서 다루는 웹 서비스
- 주요 기능: 장치 등록과 관리, 임계치 알림, 상태 모니터링, WebSocket 실시간 통신
- 기술: React, TypeScript, Docker
### Token Monitor
- 설명: 토큰 사용량을 추적하는 도구
- 주요 기능: 임계치 알림, 사용량 그래프, WebSocket 실시간 통신
- 기술: React, Python, Docker
"""
_D = "<p>사내 장비를 한곳에서 다루는 웹 서비스</p>"
_DF = "<ul><li>장치 등록과 관리</li><li>임계치 알림</li><li>상태 모니터링</li><li>WebSocket 실시간 통신</li></ul>"
_DT = "<p>React TypeScript Docker</p>"
_T = "<p>토큰 사용량을 추적하는 도구</p>"
_TF = "<ul><li>임계치 알림</li><li>사용량 그래프</li><li>WebSocket 실시간 통신</li></ul>"
_TT = "<p>React Python Docker</p>"


def _div(*parts: str) -> str:
    return "<div>" + "".join(parts) + "</div>"


def _head(text: str, level: int = 3) -> str:
    return f"<h{level}>{text}</h{level}>"


_STACK_LAYOUTS = {
    "sticky two columns": _div(_div(_div(_head("DMW"), _D, _DT), _div(_head("Token Monitor"), _T, _TT)), _div(_div(_DF), _div(_TF))),
    "table with items as columns": f"<table><tr><th>{_head('DMW') + _D + _DT}</th><th>{_head('Token Monitor') + _T + _TT}</th></tr><tr><td>{_DF}</td><td>{_TF}</td></tr></table>",
    "cards and untitled dialogs": _div(_div(_head("DMW"), _D, _DT), _div(_head("Token Monitor"), _T, _TT))
    + f"<dialog aria-label='DMW 상세'><p>DMW</p>{_DF}</dialog><dialog aria-label='Token Monitor 상세'><p>Token Monitor</p>{_TF}</dialog>",
    "flat headings with a feature heading": _div(_head("DMW"), _D, _DT, _head("주요 기능"), _DF, _head("Token Monitor"), _T, _TT, _head("주요 기능"), _TF),
    "tags before the heading in a flat list": _div(_DT, _head("DMW"), _D, _DF, _TT, _head("Token Monitor"), _T, _TF),
    "shared line above the cards": "<p>공통: React, Docker, WebSocket 실시간 통신</p>"
    + _div(_head("DMW"), _D, "<ul><li>장치 등록과 관리<li>임계치 알림<li>상태 모니터링</ul><p>TypeScript</p>")
    + _div(_head("Token Monitor"), _T, "<ul><li>임계치 알림<li>사용량 그래프</ul><p>Python</p>"),
    "title in a paragraph and a retrospective heading": _div("<p class=title>DMW</p>", _D, _DF, _DT)
    + _div(_head("Token Monitor"), _T, _TF, _TT)
    + _div(_head("DMW 회고"), "<p>React TypeScript 장치 등록 임계치 실시간 WebSocket</p>"),
    "joined site with a detail page of another title": "<html><body>" + _div(_div(_head("DMW"), _D, _DT), _div(_head("Token Monitor"), _T, _TT)) + "</body></html>\n"
    + "<html><body>" + _head("장비를 한눈에", 1) + _DF + "</body></html>\n<html><body>" + _head("토큰을 한눈에", 1) + _TF + "</body></html>",
    "skills section holding the stack": _div("<h2>기술</h2><p>TypeScript React Docker Python</p>") + _div(_head("DMW"), _D, _DF) + _div(_head("Token Monitor"), _T, _TF),
}


@pytest.mark.parametrize("html", _STACK_LAYOUTS.values(), ids=_STACK_LAYOUTS.keys())
def test_a_page_telling_each_item_in_its_own_layout_reports_nothing(html: str) -> None:
    assert find_dropped_brief_facts(html, STACK_BRIEF, limit=1000) == []


def test_experience_cards_grouped_under_a_role_heading_report_nothing() -> None:
    brief = "# K\n## 경력\n### 한빛소프트\n- 역할: 백엔드 개발자\n- 업무: 결제 API 개발, 배포 자동화\n- 기술: Java, Spring Boot\n### 누리랩\n- 역할: 백엔드 개발자\n- 업무: 검색 API 개발, 배포 자동화\n- 기술: Java, Kafka\n"
    page = "<h2>백엔드 개발자</h2>" + _div(_div(_head("한빛소프트"), "<p>결제 API, 배포 자동화</p><p>Java Spring Boot</p>"), _div(_head("누리랩"), "<p>검색 API, CI/CD 자동화</p><p>Java Kafka</p>"))

    assert find_dropped_brief_facts(page, brief, limit=1000) == []


def test_a_feature_inside_the_other_items_card_only_is_still_reported() -> None:
    page = _div(_head("DMW"), _D, "<ul><li>장치 등록과 관리</li><li>상태 모니터링</li><li>WebSocket 실시간 통신</li></ul>", _DT) + _div(_head("Token Monitor"), _T, _TF, _TT)

    assert _misplaced(page, STACK_BRIEF) == [f'{MISSING_BRIEF_FACT_PREFIX}: item 임계치 알림 (missing under "DMW")']


def test_an_item_split_over_two_places_is_read_as_one() -> None:
    page = (
        "<html><body><main>"
        "<section><h3>DMW</h3><p>장치 관리 도구</p></section>"
        "<section><h3>Token Monitor</h3><ul><li>사용량 표시</li><li>임계치 알림</li></ul></section>"
        f"<section><h3>DMW 상세</h3><ul>{DMW_FEATURES}<li>장치 등록과 관리</li><li>임계치 알림</li></ul></section>"
        "</main></body></html>"
    )

    assert not _misplaced(page)


def test_two_joined_pages_read_each_item_across_both() -> None:
    first = _items_page(DMW_FEATURES)
    second = _items_page(DMW_FEATURES + "<li>장치 등록과 관리</li><li>임계치 알림</li>")

    assert _misplaced(first)
    assert not _misplaced(first + "\n" + second)


def test_skill_categories_with_bare_bullets_are_not_items() -> None:
    brief = "# Profile\n\n## Skills\n\n### 백엔드\n\n- Python\n- Django\n\n### 프론트\n\n- React\n- Vite\n"
    page = "<html><body><section><h3>백엔드</h3><p>React Vite</p></section><section><h3>프론트</h3><p>Python Django</p></section></body></html>"

    assert find_dropped_brief_facts(page, brief, limit=1000) == []


def test_items_under_a_directive_section_are_not_checked() -> None:
    brief = "# Profile\n\n## 디자인 요구사항\n\n### A\n\n* 톤: 차분하게, 조용한 분위기\n\n### B\n\n* 색: 파랑 계열\n"
    page = "<html><body><section><h3>A</h3><p>x</p></section><section><h3>B</h3><p>차분하게 조용한 파랑</p></section></body></html>"

    assert not _misplaced(page, brief)


def test_a_transliterated_member_under_its_own_item_is_not_reported() -> None:
    brief = ITEMS_BRIEF.replace("Wake-on-LAN", "Docker")
    page = _items_page("<li>장치 등록과 관리</li><li>도커</li><li>에이전트 기반 모니터링</li><li>임계치 알림</li>")

    assert not _misplaced(page, brief)


def test_a_misplaced_fact_is_located_inside_its_own_item() -> None:
    findings = find_dropped_brief_facts(_items_page(DMW_FEATURES), ITEMS_BRIEF, limit=1000)
    located = locate_brief_facts(ITEMS_BRIEF, findings)

    assert [fact["fact"] for fact in located] == ["장치 등록과 관리", "임계치 알림"]
    assert {fact["section"] for fact in located} == {"DMW"}
    assert located[1]["source_line"].startswith("* 주요 기능: 장치 등록과 관리, Wake-on-LAN")
    assert brief_fact_sections(ITEMS_BRIEF, findings) == ["DMW", "DMW"]


def test_a_fact_without_a_section_keeps_its_exact_keys() -> None:
    located = locate_brief_facts(ITEMS_BRIEF, [f"{MISSING_BRIEF_FACT_PREFIX}: item 임계치 알림"])

    assert list(located[0]) == ["fact", "source_line"]
    assert located[0]["source_line"].startswith("* 주요 기능: 장치 등록과 관리")


def test_the_same_fact_lost_in_two_items_keeps_both_entries(tmp_path: Path) -> None:
    from wra.core.iteration import _generation_fact_kwargs, _PageRun, _remember_lost_facts

    brief = "# Profile\n\n## Projects\n\n### DMW\n\n* 주요 기능: 장치 등록, React\n\n### Token Monitor\n\n* 주요 기능: 사용량 표시, React\n\n### Home Lab\n\n* 주요 기능: 가상화, React\n"
    page = (
        "<html><body><main>"
        "<section><h3>DMW</h3><ul><li>장치 등록</li></ul></section>"
        "<section><h3>Token Monitor</h3><ul><li>사용량 표시</li></ul></section>"
        "<section><h3>Home Lab</h3><ul><li>가상화</li><li>React</li></ul></section>"
        "</main></body></html>"
    )
    state = _PageRun(page=_page(tmp_path, brief=brief))

    _remember_lost_facts(state, page, "madmax")

    assert [(fact["fact"], fact["section"]) for fact in state.lost_facts] == [("React", "DMW"), ("React", "Token Monitor")]
    kwargs = _generation_fact_kwargs(state, page, "madmax")
    assert [(fact["fact"], fact["section"]) for fact in kwargs["missing_brief_facts"]] == [("React", "DMW"), ("React", "Token Monitor")]
    assert "at_risk_facts" not in kwargs


def test_the_prompts_tell_the_model_to_place_a_sectioned_fact_under_its_heading() -> None:
    facts = [{"fact": "임계치 알림", "section": "DMW", "source_line": "* 주요 기능: 임계치 알림"}]

    assert "an entry with a section belongs under that heading" in HTMLGenerator._missing_brief_facts_block(facts)
    assert "an entry with a section belongs under that heading" in HTMLGenerator._at_risk_facts_block(facts)
    assert "An entry with a `section` belongs under that heading" in (Path(__file__).parent.parent / "prompts" / "refiner" / "system.md").read_text(encoding="utf-8")


def test_a_rival_box_does_not_grow_over_a_higher_ranked_untitled_heading() -> None:
    brief = STACK_BRIEF.replace("React, TypeScript, Docker", "React, Docker")
    page = _div(_div(_head("DMW"), _D, _DF), _div(_head("그 외", 2), _div(_head("Token Monitor"), _T, _TF, _TT), "<p>전체 공통: React, Docker</p>"))

    assert find_dropped_brief_facts(page, brief, limit=1000) == []


def test_a_sub_box_named_after_another_item_inside_the_items_own_card_counts_as_its_own() -> None:
    page = _div(_div(_head("DMW"), _D, _DT, _div(_head("Token Monitor 연동", 4), _DF)), _div(_head("Token Monitor"), _T, _TF, _TT))

    assert find_dropped_brief_facts(page, STACK_BRIEF, limit=1000) == []
