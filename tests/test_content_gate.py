"""How content_preservation reaches the overall score at each freedom level."""

import pytest

from wra.core.models import CONTENT_GATE_THRESHOLD, EvaluationResult, content_preservation_is_a_gate
from wra.evaluator.llm import LLMEvaluator, _verify_content_gate
from wra.validator.tokens import normalize_for_match

DESIGN_DIMENSIONS = (
    "design_completeness", "visual_hierarchy", "design_consistency",
    "ux", "readability", "responsive_design", "originality", "html_quality",
)


def _result(freedom: str, content_preservation: float, design: float = 9.0) -> EvaluationResult:
    payload = {name: {"score": design, "feedback": ""} for name in DESIGN_DIMENSIONS}
    payload["content_preservation"] = {"score": content_preservation, "feedback": ""}
    payload["overall_score"] = 0.0
    payload["content_freedom"] = freedom
    return EvaluationResult.model_validate(payload)


@pytest.mark.parametrize("freedom", ["low", "medium", "high"])
def test_lower_freedom_still_averages_all_nine(freedom: str) -> None:
    assert not content_preservation_is_a_gate(freedom)
    assert _result(freedom, 10.0).overall_score == pytest.approx((9.0 * 8 + 10.0) / 9)
    assert _result(freedom, 4.0).overall_score == pytest.approx((9.0 * 8 + 4.0) / 9)


@pytest.mark.parametrize("freedom", ["ultra", "madmax"])
def test_a_compliant_page_is_scored_on_its_design_alone(freedom: str) -> None:
    """No free top mark for content the page was told it could rewrite."""
    assert content_preservation_is_a_gate(freedom)
    assert _result(freedom, 10.0).overall_score == pytest.approx(9.0)
    # The old rule handed it 9.11 for doing nothing.
    assert _result(freedom, 10.0).overall_score < (9.0 * 8 + 10.0) / 9


@pytest.mark.parametrize("freedom", ["ultra", "madmax"])
def test_a_factual_defect_caps_the_whole_score(freedom: str) -> None:
    """Strong visuals must not carry a page that misstates the source."""
    assert _result(freedom, 4.0).overall_score == pytest.approx(4.0)


@pytest.mark.parametrize("freedom", ["ultra", "madmax"])
def test_the_cap_only_bites_below_the_threshold(freedom: str) -> None:
    assert _result(freedom, CONTENT_GATE_THRESHOLD).overall_score == pytest.approx(9.0)
    assert _result(freedom, CONTENT_GATE_THRESHOLD - 0.5).overall_score == pytest.approx(CONTENT_GATE_THRESHOLD - 0.5)


def test_the_cap_never_raises_a_weak_page(tmp_path=None) -> None:
    """A passing content score cannot lift a badly designed page."""
    assert _result("madmax", 10.0, design=5.0).overall_score == pytest.approx(5.0)


def test_the_default_level_keeps_the_old_behaviour() -> None:
    """An evaluation parsed without a level is scored the way it always was."""
    payload = {name: {"score": 9.0, "feedback": ""} for name in DESIGN_DIMENSIONS}
    payload["content_preservation"] = {"score": 4.0, "feedback": ""}
    payload["overall_score"] = 0.0
    result = EvaluationResult.model_validate(payload)
    assert result.content_freedom == "low"
    assert result.overall_score == pytest.approx((9.0 * 8 + 4.0) / 9)


def test_the_evaluator_tells_a_gated_run_that_the_score_is_a_ceiling() -> None:
    gated = LLMEvaluator(llm_client=None, model="x", content_freedom="madmax")._content_freedom_instruction()
    ungated = LLMEvaluator(llm_client=None, model="x", content_freedom="high")._content_freedom_instruction()
    assert "caps it" in gated
    assert "caps it" not in ungated


def test_the_evaluator_caps_only_factual_findings_and_weighs_the_rest() -> None:
    instruction = LLMEvaluator(llm_client=None, model="x", content_freedom="madmax")._content_freedom_instruction()
    assert "Apply the cap above only to an entry whose quoted source text is a date, number, proper noun" in instruction
    assert "it does not by itself cap this dimension at 4" in instruction
    assert "Treat every entry as a defect you have observed, apply the cap above" not in instruction


def test_the_gate_logs_when_it_lowers_the_overall_score(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="wra.core.models"):
        _result("madmax", 4.0)
    messages = [record.getMessage() for record in caplog.records if record.name == "wra.core.models"]
    assert len(messages) == 1
    assert "Content gate applied: overall=9.00->4.00" in messages[0]


@pytest.mark.parametrize("freedom, content_preservation", [("madmax", 7.0), ("madmax", 9.0), ("high", 4.0)])
def test_the_gate_stays_silent_when_it_does_not_lower_the_score(caplog: pytest.LogCaptureFixture, freedom, content_preservation) -> None:
    with caplog.at_level("INFO", logger="wra.core.models"):
        _result(freedom, content_preservation)
    assert not [record for record in caplog.records if "Content gate applied" in record.getMessage()]


_HERO_SOURCE = "백엔드 개발자를 목표로 공부하는 대학생입니다. 영남대학교 정보통신공학과에 재학 중이며, 서버와 웹 애플리케이션을 중심으로 실력을 키워가고 있습니다."
_HERO_RENDERED = (
    "서버와 웹 애플리케이션을 중심으로 실력을 쌓아가는 백엔드 지망생입니다. 영남대학교 정보통신공학과에 재학 중이며, "
    "네트워크 관리 도구부터 LLM 파이프라인, Windows 유틸리티까지 다양한 결의 프로젝트를 직접 만들어 왔습니다."
)


def _gated(source_text: str, rendered_text: str, haystack: str) -> dict:
    parsed = {
        "content_preservation": {"score": 4.0, "feedback": ""},
        "content_defects": [{"kind": "altered", "source_text": source_text, "rendered_text": rendered_text}],
    }
    _verify_content_gate(parsed, f"<p>{rendered_text}</p>", [], "madmax", normalize_for_match(haystack))
    return parsed


def test_altered_link_defects_whose_urls_live_in_hrefs_do_not_lift_the_gate() -> None:
    defects = [
        {"kind": "altered", "source_text": "WRA project link", "rendered_text": "https://github.com/name0825/dmw"},
        {"kind": "altered", "source_text": "Token Monitor project link", "rendered_text": "https://github.com/name0825/WRA"},
    ]
    parsed = {"content_preservation": {"score": 4.0, "feedback": ""}, "content_defects": defects}
    html = '<a href="https://github.com/name0825/dmw">WRA</a><a href="https://github.com/name0825/WRA">Token Monitor</a>'
    _verify_content_gate(parsed, html, [], "madmax", normalize_for_match("WRA project link Token Monitor project link"))
    assert parsed["content_preservation"]["score"] == 4.0
    assert len(parsed["content_defects"]) == 2


@pytest.mark.parametrize("source_text", ["Tel: 02-1234-5678", "tel: 02-1234-5678"])
def test_an_altered_phone_label_is_not_treated_as_a_link_and_is_lifted_when_the_rendered_text_is_absent(source_text: str) -> None:
    parsed = {
        "content_preservation": {"score": 4.0, "feedback": ""},
        "content_defects": [{"kind": "altered", "source_text": source_text, "rendered_text": "연락처 02-1234-5678"}],
    }
    _verify_content_gate(parsed, "<p>전화 02-1234-5678</p>", [], "madmax", normalize_for_match(source_text))
    assert parsed["content_preservation"]["score"] > CONTENT_GATE_THRESHOLD
    assert parsed["content_defects"] == []


def test_a_bare_tel_uri_is_treated_as_a_link_and_does_not_lift_the_gate() -> None:
    parsed = {
        "content_preservation": {"score": 4.0, "feedback": ""},
        "content_defects": [{"kind": "altered", "source_text": "TEL:+8221234", "rendered_text": "연락처 02-1234"}],
    }
    _verify_content_gate(parsed, "<p>전화 02-1234</p>", [], "madmax", normalize_for_match("TEL:+8221234"))
    assert parsed["content_preservation"]["score"] == 4.0
    assert len(parsed["content_defects"]) == 1


def test_a_rewording_that_names_terms_from_elsewhere_in_the_source_is_lifted() -> None:
    parsed = _gated(_HERO_SOURCE, _HERO_RENDERED, "화면 분석 후 llm으로 새 HTML을 만든다 Windows 오버레이 앱")
    assert parsed["content_preservation"]["score"] > CONTENT_GATE_THRESHOLD
    assert parsed["content_defects"] == []


def test_a_rewording_that_names_terms_missing_from_the_source_is_not_lifted() -> None:
    parsed = _gated(_HERO_SOURCE, _HERO_RENDERED, "화면 분석 후 새 HTML을 만든다")
    assert parsed["content_preservation"]["score"] == 4.0


def test_a_source_sentence_with_a_digit_is_not_lifted() -> None:
    source = _HERO_SOURCE.replace("대학생입니다", "대학생 3학년입니다")
    parsed = _gated(source, _HERO_RENDERED, "LLM Windows 3")
    assert parsed["content_preservation"]["score"] == 4.0


def test_a_short_number_is_not_lifted_by_a_longer_number_in_the_source() -> None:
    rendered = _HERO_RENDERED.replace("Windows 유틸리티", "Windows 유틸리티 3년 차")
    parsed = _gated(_HERO_SOURCE, rendered, "화면 분석 후 llm으로 새 HTML을 만든다 Windows 오버레이 앱 2023년 개관")
    assert parsed["content_preservation"]["score"] == 4.0


@pytest.mark.parametrize("carrier", ["２０２４", "①"])
def test_a_wide_digit_rendering_with_an_empty_source_haystack_is_not_lifted(carrier: str) -> None:
    rendered = _HERO_RENDERED.replace("LLM 파이프라인", f"{carrier} 파이프라인").replace("Windows 유틸리티", "유틸리티")
    parsed = _gated(_HERO_SOURCE, rendered, "")
    assert parsed["content_preservation"]["score"] == 4.0
