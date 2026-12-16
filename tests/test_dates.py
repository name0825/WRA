from pathlib import Path
from types import SimpleNamespace

import pytest

from wra.core.iteration import _dropped_date_findings
from wra.evaluator.llm import _enforce_factual_caps
from wra.validator.dates import DROPPED_DATE_PREFIX, MISPAIRED_DATE_PREFIX, date_keys, find_dropped_dates


def _page(html: str, created: bool = False) -> SimpleNamespace:
    return SimpleNamespace(html=html, created=created)


def test_parses_numeric_korean_and_english_dates_to_the_same_keys():
    assert date_keys("2026.08") == [(2026, 8, None)]
    assert date_keys("2026-08-15 and 2026/8/5") == [(2026, 8, 15), (2026, 8, 5)]
    assert date_keys("2026년 8월 15일") == [(2026, 8, 15)]
    assert date_keys("2026년 8월") == [(2026, 8, None)]
    assert date_keys("Aug 2026") == [(2026, 8, None)]
    assert date_keys("August 12, 2026") == [(2026, 8, 12)]
    assert date_keys("Sept. 3rd, 2026") == [(2026, 9, 3)]
    assert date_keys("12 Aug 2026") == [(2026, 8, 12)]


def test_year_alone_versions_and_invalid_months_are_not_dates():
    assert date_keys("Founded in 2026") == []
    assert date_keys("v2026.1 and 2026.08.15.1 and 010-2026-08-15") == []
    assert date_keys("2026.13 and 2026.08.40") == []


def test_reformatted_date_is_not_flagged():
    assert find_dropped_dates("<p>2026년 8월</p>", "<p>2026.08</p>") == []


def test_month_only_source_is_satisfied_by_a_full_date():
    assert find_dropped_dates("<p>2026-08-15</p>", "<p>2026.08</p>") == []


def test_full_date_source_is_not_satisfied_by_a_month_only_page():
    findings = find_dropped_dates("<p>2026.08</p>", "<p>2026.08.15</p>")

    assert len(findings) == 1
    assert findings[0].startswith(DROPPED_DATE_PREFIX)
    assert "'2026.08.15'" in findings[0]


def test_a_date_repeated_in_the_source_needs_to_appear_only_once():
    assert find_dropped_dates("<p>2026.08 launch</p>", "<p>2026.08 launch</p><p>2026.08 review</p>") == []


def test_each_distinct_source_date_must_be_on_the_page():
    findings = find_dropped_dates("<p>2026.08.15</p>", "<p>2026.08</p><p>2026.08.15</p><p>2025.02</p>")

    assert findings == ["dropped source date: '2025.02' is in the source but not on the page"]


def test_spaced_dotted_korean_form_is_a_date():
    assert date_keys("2026. 8. 15.") == [(2026, 8, 15)]
    assert find_dropped_dates("<p>2026. 8. 15.</p>", "<p>2026.08.15</p>") == []
    assert date_keys("Total 2026. 12 students") == []


def test_date_ranges_yield_both_dates():
    for separator in ("-", "–", "~", " - "):
        assert date_keys(f"2025.03{separator}2026.08") == [(2025, 3, None), (2026, 8, None)]
    assert date_keys("2025.03.01-2026.08.31") == [(2025, 3, 1), (2026, 8, 31)]
    assert date_keys("010-2026-1234 and 82-2026-08") == []


def test_empty_source_and_script_dates_are_ignored():
    assert find_dropped_dates("<p>x</p>", "  ") == []
    assert find_dropped_dates("<p>x</p>", "<script>var d='2026.08.15'</script><p>hi</p>") == []
    assert find_dropped_dates("<script>var d='2026.08'</script>", "<p>2026.08</p>") != []


def test_created_pages_are_not_checked():
    assert _dropped_date_findings(_page("", created=True), "<p>x</p>") == []
    assert len(_dropped_date_findings(_page("<p>2026.08</p>"), "<p>x</p>")) == 1


_SOURCE_TIMELINE = """
<section>
<div class="timeline-item"><div class="timeline-date">2021.11</div><div class="timeline-title">제3회 청소년 ICT창업가 캠프 동상</div></div>
<div class="timeline-item"><div class="timeline-date">2022.11</div><div class="timeline-title">제4회 청소년 ICT창업가 캠프 동상</div></div>
<div class="timeline-item"><div class="timeline-date">2022.12</div><div class="timeline-title">SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장관상</div></div>
<p>제3회·제4회 청소년 ICT창업가 캠프 동상, SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장상을 수상했습니다.</p>
</section>
"""
_SUMMARY = "<p>제3회·제4회 청소년 ICT창업가 캠프 동상, SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장상을 수상했습니다.</p>"
_MISPAIRED_A = f"""
<div class="info-card"><ul>
<li><strong>2021.11</strong> 제3회·제4회 청소년 ICT창업가 캠프 동상</li>
<li><strong>2022.11</strong> SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장상을 수상했습니다.</li>
<li><strong>2022.12</strong> (수상 내역 요약)</li>
</ul>{_SUMMARY}</div>
"""
_MISPAIRED_B = f"""
<ul class="awards-list">
<li><strong>2021.11</strong> 제3회·제4회 청소년 ICT창업가 캠프 동상</li>
<li><strong>2022.11</strong> SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장관상</li>
<li><strong>2022.12</strong> 제3회·제4회 청소년 ICT창업가 캠프 동상</li>
</ul>{_SUMMARY}
"""
_CORRECT = f"""
<ul>
<li><strong>2021.11</strong> 제3회 청소년 ICT창업가 캠프 동상</li>
<li><strong>2022.11</strong> 제4회 청소년 ICT창업가 캠프 동상</li>
<li><strong>2022.12</strong> SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장상을 수상했습니다.</li>
</ul>{_SUMMARY}
"""
_MERGED_CORRECT = f"""
<ul>
<li><strong>2021.11</strong> 제3회·제4회 청소년 ICT창업가 캠프 동상</li>
<li><strong>2022.11</strong> 제4회 청소년 ICT창업가 캠프 동상</li>
<li><strong>2022.12</strong> SW미래채움 고등부 인공지능 자율주행부문 과학기술정보통신부장관상</li>
</ul>{_SUMMARY}
"""


def _assert_two_mispairs(findings):
    assert len(findings) == 2
    assert all(finding.startswith(MISPAIRED_DATE_PREFIX) for finding in findings)
    assert "'2022.11' should go with '제4회" in findings[0]
    assert "'2022.12' should go with 'SW미래채움" in findings[1]


def test_dates_moved_to_another_entry_are_flagged():
    _assert_two_mispairs(find_dropped_dates(_MISPAIRED_A, _SOURCE_TIMELINE))
    _assert_two_mispairs(find_dropped_dates(_MISPAIRED_B, _SOURCE_TIMELINE))


def test_correct_reworded_and_merged_pairings_are_not_flagged():
    assert find_dropped_dates(_CORRECT, _SOURCE_TIMELINE) == []
    assert find_dropped_dates(_MERGED_CORRECT, _SOURCE_TIMELINE) == []
    assert find_dropped_dates(_SOURCE_TIMELINE, _SOURCE_TIMELINE) == []


def test_pairing_check_can_be_switched_off():
    assert find_dropped_dates(_MISPAIRED_A, _SOURCE_TIMELINE, check_pairs=False) == []


def test_unpaired_prose_dates_are_not_flagged():
    source = "<p>행사는 2022.11 서울에서 열렸다</p>"
    assert find_dropped_dates("<p>서울에서 개최된 행사 일정은 2022.11 입니다</p>", source) == []


def test_date_range_kept_in_the_same_entry_is_not_flagged():
    source = '<div class="item"><span>2021.03 ~ 2022.02</span><span>회사 직책 개발자</span></div>'
    assert find_dropped_dates("<ul><li>2021.03 ~ 2022.02 회사 직책 개발자</li></ul>", source) == []


def test_dropped_item_is_a_drop_not_a_mispair():
    source = '<div class="item"><span>2021.03</span><span>회사 직책 개발자</span></div><div class="item"><span>2022.02</span><span>학교 졸업 증명</span></div>'
    page = "<ul><li>2021.03 회사 직책 개발자</li><li>2022.02 완전히 다른 내용 입니다</li></ul>"
    assert find_dropped_dates(page, source) == []


def test_page_with_only_dates_has_no_entries():
    assert find_dropped_dates("<ul><li>2021.11</li><li>2022.11</li><li>2022.12</li></ul>", _SOURCE_TIMELINE) == []


_CARD_SOURCE = """
<div class="item"><span>2022.11</span><span>제4회 OO 경진대회 대상 수상</span></div>
<div class="item"><span>2023.03</span><span>제5회 XX 해커톤 우수상 수상</span></div>
<div class="item"><span>2023.09</span><span>제6회 YY 공모전 최우수상 수상</span></div>
"""


def test_title_in_a_sibling_element_of_a_single_date_card_is_not_flagged():
    page = """
    <article><h3>제4회 OO 경진대회 대상 수상</h3><p class="meta">2022.11 서울 코엑스</p></article>
    <article><h3>제5회 XX 해커톤 우수상 수상</h3><p class="meta">2023.03 부산 벡스코</p></article>
    <article><h3>제6회 YY 공모전 최우수상 수상</h3><p class="meta">2023.09 대전 컨벤션</p></article>
    """
    assert find_dropped_dates(page, _CARD_SOURCE) == []


def test_badge_date_with_title_in_the_same_card_is_not_flagged():
    page = """
    <div class="card"><span class="badge">대상 수상 · 2022.11</span><h3>제4회 OO 경진대회</h3></div>
    <div class="card"><span class="badge">우수상 수상 · 2023.03</span><h3>제5회 XX 해커톤</h3></div>
    <div class="card"><span class="badge">최우수상 수상 · 2023.09</span><h3>제6회 YY 공모전</h3></div>
    """
    assert find_dropped_dates(page, _CARD_SOURCE) == []


def test_malformed_html_does_not_crash():
    findings = find_dropped_dates("<ul><li>2021.11 <b>제3회 캠프<li>2022.11 제4회 캠프</ul></b></p><br/><img src=x>", _SOURCE_TIMELINE)
    assert not any(finding.startswith(MISPAIRED_DATE_PREFIX) for finding in findings)


def test_mispaired_finding_caps_content_preservation():
    parsed = {"content_preservation": {"score": 10, "feedback": ""}}
    findings = find_dropped_dates(_MISPAIRED_A, _SOURCE_TIMELINE)
    _enforce_factual_caps(parsed, findings)
    assert parsed["content_preservation"]["score"] < 10
    assert MISPAIRED_DATE_PREFIX in parsed["content_preservation"]["feedback"]


_RESULT_ROOT = Path(".wra_result_20261214_3/output")


@pytest.mark.skipif(not _RESULT_ROOT.exists(), reason="real run output not present")
@pytest.mark.parametrize("run, iteration", [("run_20261214_170608", "iter10"), ("run_20261214_184934", "iter5")])
def test_real_run_pages_with_swapped_dates_are_flagged(run, iteration):
    source = (_RESULT_ROOT / run / "data/index/original.html").read_text(encoding="utf-8")
    page = (_RESULT_ROOT / run / "iterations" / iteration / "index.html").read_text(encoding="utf-8")
    _assert_two_mispairs(find_dropped_dates(page, source))
    assert find_dropped_dates(source, source) == []


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2021.11: 제3회 청소년 ICT창업가 캠프 동상", ("2021.11", "제3회 청소년 ICT창업가 캠프 동상")),
        ("2023.03 입학, 재학 중", ("2023.03", "입학, 재학 중")),
        ("2018.03 - 2022.02: OO대학교 졸업", ("2018.03 - 2022.02", "OO대학교 졸업")),
        ("2021.03 ~ 2023.02", None),
        ("2020.03 ~ 현재 OO회사 개발팀", ("2020.03 ~ 현재", "OO회사 개발팀")),
        ("기간: 2021.03 - 현재", None),
        ("2021.03 - 현재", None),
        ("2021.11 – present, ACME", ("2021.11 – present", "ACME")),
        ("2021.11. ~ 2022.02. OO회사 인턴", ("2021.11. ~ 2022.02.", "OO회사 인턴")),
        ("2021.11, 동상", ("2021.11", "동상")),
        ("2023.03 | 동상", ("2023.03", "동상")),
        ("2021.03 .NET 개발", ("2021.03", ".NET 개발")),
        ("2021.11 - 현재진행 프로젝트", ("2021.11", "현재진행 프로젝트")),
        ("제3회 2021.11 대회", None),
        ("2022. 10 동상: 공모전", None),
        ("C#, .NET 10, WPF", None),
    ],
)
def test_split_leading_date_takes_the_date_or_range_a_line_starts_with(text, expected):
    from wra.validator.dates import split_leading_date

    assert split_leading_date(text) == expected
