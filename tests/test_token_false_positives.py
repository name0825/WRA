import pytest

from wra.core.models import Content, FeatureModel, Heading, Requirements
from wra.validator.tokens import find_corrupted_tokens, repair_particle_swaps


def _findings(source: str, rendered: str, freedom: str = "low") -> list[str]:
    features = FeatureModel(content=Content(headings=[Heading(level=1, text=source)]))
    return find_corrupted_tokens(f"<html><body><p>{rendered}</p></body></html>", features, content_freedom=freedom)


@pytest.mark.parametrize("source, rendered", [
    ("우리는 정밀가공 전문기업인 대성정밀", "정밀가공 전문기업의 대성정밀"),
    ("친환경적인 공정", "친환경적 공정"),
])
def test_a_copula_tail_is_korean_inflection(source, rendered) -> None:
    assert _findings(source, rendered, "high") == []


def test_japanese_middle_dot_and_long_vowel_mark_are_not_foreign_script() -> None:
    assert _findings("설계 제작 시공 전문", "설계・제작・시공 전문") == []
    assert _findings("설계 제작 시공 전문", "설계ー제작 전문") == []


def test_a_common_unit_suffix_is_not_a_mangled_number() -> None:
    assert _findings("매출 5000억 달성", "500t press line") == []


def test_a_verb_adnominal_tense_change_is_not_a_particle_swap() -> None:
    features = FeatureModel(content=Content(text=["고객에게 사랑받은 제품"]))

    findings = find_corrupted_tokens("<p>고객에게 사랑받는 제품</p>", features)

    assert not any("사랑받" in finding for finding in findings)


def test_a_verb_adnominal_is_not_repaired_as_a_particle_swap() -> None:
    features = FeatureModel(content=Content(text=["인증을 받은 제품"]))
    html = "<p>인증을 받는 중</p>"

    repaired, applied = repair_particle_swaps(html, features)

    assert repaired == html
    assert applied == []


@pytest.mark.parametrize("rendered", ["Join our Academy today", "Visit the University campus", "High School program"])
def test_a_determiner_before_an_institution_keyword_is_not_an_institution(rendered) -> None:
    features = FeatureModel(
        content=Content(text=["Yeungnam University(Information and Communication Engineering)"]),
        requirements=Requirements(optional=["Yeungnam University(Information and Communication Engineering)"]),
    )

    findings = find_corrupted_tokens(f"<p>{rendered}</p>", features)

    assert not any("Institution" in finding for finding in findings)


def test_an_identifier_restated_with_a_separator_is_not_corruption() -> None:
    assert _findings("ISO9001 인증 획득", "ISO-9001 인증 획득") == []


@pytest.mark.parametrize("freedom", ["high", "ultra", "madmax"])
@pytest.mark.parametrize("source, rendered", [
    ("Since 1998, we have grown", "Since we have grown"),
    ("Our 3 core values", "Our core values"),
])
def test_a_dropped_numeral_in_rewritten_prose_is_excused_at_high_freedom(freedom, source, rendered) -> None:
    assert not any("corrupted source token" in finding for finding in _findings(source, rendered, freedom))


def test_a_dropped_numeral_is_still_reported_at_low_freedom() -> None:
    assert any("'Our 3 core'" in finding for finding in _findings("Our 3 core values", "Our core values", "low"))
