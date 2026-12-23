import pytest

from wra.validator.figures import find_invented_figures

BRIEF = "백엔드 개발자를 목표로 공부합니다.\n- 2024.12 ~ 2025.02 프로젝트, 사용자 1,000명, 응답 7.50초, 매출 3억 원\n- https://example.com/a%20b?v=50"


def test_mock_dashboard_figures_are_flagged_with_their_labels():
    html = "<div><p>CPU Usage</p><p>12<span>%</span></p></div><div><span>Memory</span> <span>2.4 GB</span></div>"

    assert find_invented_figures(html, BRIEF) == [
        'invented figure: "12%" (CPU Usage) is not in the brief; remove it or replace it with something the brief states',
        'invented figure: "2.4 GB" (Memory) is not in the brief; remove it or replace it with something the brief states',
    ]


@pytest.mark.parametrize("text", ["응답 속도 300배 향상", "12%", "2.4 GB", "사용자 1만 2천 명","지연 120ms", "60 fps", "누적 5만 명", "처리 300건", "성장 10-20%"])
def test_invented_units_are_flagged(text):
    assert find_invented_figures(f"<p>{text}</p>", BRIEF)


@pytest.mark.parametrize(
    "text",
    [
        "사용자 1000명",
        "응답 7.5 %",
        "매출 3억 원",
        "2024년 12월, v1.2.3, 3번째, 6개월, 프로젝트 3개",
        "010-1234-5678",
        "https://example.com/100%",
        "build-12ms_x #50% w=80%",
        "7 배포 환경",
        "8 KBS",
    ],
)
def test_known_values_and_non_figures_pass(text):
    assert find_invented_figures(f"<p>{text}</p>", BRIEF) == []


@pytest.mark.parametrize(
    "html",
    [
        "<p>100% 책임집니다</p><p>100% 반응형 웹</p>",
        "<code>width: 50%</code><pre>9GB</pre><kbd>7%</kbd><samp>8%</samp>",
        "<p>수상 2건, 팀원 3명, 2배, 99명</p>",
    ],
)
def test_idioms_code_and_small_counts_pass(html):
    assert find_invented_figures(html, BRIEF) == []


@pytest.mark.parametrize(
    ("page", "brief"),
    [
        ("5천만 원", "예산 5,000만 원"),
        ("5,000만 원", "예산 5천만 원"),
        ("1만 2천 명", "방문자 12,000명"),
        ("12,000명", "방문자 1만 2천 명"),
        ("800ms", "응답 0.8초"),
        ("1200ms", "응답 1.2s"),
        ("800ms", "응답 0.8 sec"),
        ("500만 원", "예산 5백만 원"),
        ("300명", "방문자 3백 명"),
        ("3%", "React 3 백엔드"),
        ('<span data-target="95">0</span>%', "정확도 95%"),
    ],
)
def test_equivalent_spellings_match_the_brief(page, brief):
    assert find_invented_figures(f"<p>{page}</p>", brief) == []


def test_hidden_content_and_attributes_are_ignored():
    html = '<style>a{width:50%}</style><script>x="9GB"</script><template>7%</template><svg><text>8%</text></svg><div style="width: 90%" title="40%"></div>'

    assert find_invented_figures(html, BRIEF) == []


def test_each_figure_is_reported_once_and_capped():
    html = "".join(f"<p>{number}%</p><p>{number}%</p>" for number in range(11, 41))

    assert len(find_invented_figures(html, BRIEF)) == 12


def test_no_brief_no_findings():
    assert find_invented_figures("<p>99%</p>", "") == []
