import pytest

from wra.core.models import BusinessInfo, FeatureModel
from wra.validator.facts import extract_brief_facts, find_missing_business_facts

BRIEF = """# T-Aaron 홈페이지 제작

우리 회사의 홈페이지를 제작해줘. 단일 랜딩페이지로 일단 만들어줘.
깔끔하고 전문적인 분위로 만들줘.

## 회사 정보

- 회사명: T-Aaron ((주)티아론)
- 업종: 산업자재 · 공구 유통
- 사업자등록번호: 480-88-03967
- 주소: 대구광역시 달성군 다사읍 세천로 128-1
- 이메일: taaron7498@gmail.com
- 전화: 053-242-7498
- 팩스: 053-242-7499
- 영업시간: 09:00 – 18:00
- 취급 품목: 절삭공구(인서트, 드릴, 앤드밀, 홀더), 산업윤활유, 원자재 수입
"""

FULL_PAGE = """<html><body>
<h1>T-Aaron</h1>
<p>사업자등록번호 480-88-03967</p>
<p>대구광역시 달성군 다사읍 세천로 128-1</p>
<p>영업시간 09:00 – 18:00</p>
<a href="tel:0532427498">053 242 7498</a>
<p>팩스 053-242-7499</p>
<a href="mailto:Taaron7498@gmail.com">문의</a>
</body></html>"""


def _features() -> FeatureModel:
    business = BusinessInfo()
    facts = extract_brief_facts(BRIEF)
    business.phone, business.email, business.address = facts["phone"], facts["email"], facts["address"]
    business.contact, business.business_information = facts["contact"], facts["business_information"]
    return FeatureModel(business=business)


def test_the_brief_facts_are_extracted() -> None:
    facts = extract_brief_facts(BRIEF)

    assert facts["phone"] == ["053-242-7498"]
    assert facts["email"] == ["taaron7498@gmail.com"]
    assert facts["address"] == "대구광역시 달성군 다사읍 세천로 128-1"
    assert "팩스: 053-242-7499" in facts["contact"]
    assert "팩스: 053-242-7499" in facts["business_information"]
    assert "사업자등록번호: 480-88-03967" in facts["business_information"]
    assert "영업시간: 09:00 – 18:00" in facts["business_information"]


def test_the_registration_number_is_not_read_as_a_phone_number() -> None:
    facts = extract_brief_facts("- 사업자등록번호: 480-88-03967\n480-88-03967\n- 팩스: 053-242-7499")

    assert facts["phone"] == []


def test_an_unlabeled_phone_number_is_found() -> None:
    assert extract_brief_facts("문의는 010-1234-5678 로 주세요.")["phone"] == ["010-1234-5678"]


def test_a_page_showing_every_fact_reports_nothing() -> None:
    assert find_missing_business_facts(FULL_PAGE, _features()) == []


def test_phone_forms_are_matched_by_digits() -> None:
    features = FeatureModel(business=BusinessInfo(phone=["053-242-7498"]))

    for shown in ("tel:0532427498", "+82 53-242-7498", "053.242.7498", "<span>053</span>-<span>242</span>-<span>7498</span>"):
        assert find_missing_business_facts(f"<p>{shown}</p>", features) == []


def test_a_page_without_the_facts_reports_all_six() -> None:
    findings = find_missing_business_facts("<html><body><h1>T-Aaron</h1><p>산업자재 전문</p></body></html>", _features())

    assert len(findings) == 6
    assert all(finding.startswith("brief fact missing from page: ") for finding in findings)
    assert any("053-242-7498" in finding for finding in findings)
    assert any("053-242-7499" in finding for finding in findings)


def test_the_fax_number_does_not_stand_in_for_the_phone_number() -> None:
    page = FULL_PAGE.replace("tel:0532427498", "#").replace("053 242 7498", "")

    findings = find_missing_business_facts(page, _features())

    assert findings == ["brief fact missing from page: 전화 053-242-7498"]


def test_a_wrong_time_or_street_is_reported() -> None:
    page = FULL_PAGE.replace("18:00", "17:00").replace("세천로 128-1", "세천로 129")

    findings = find_missing_business_facts(page, _features())

    assert sorted(finding.split()[5] for finding in findings) == ["영업시간", "주소"]


def test_a_shortened_address_with_the_street_segment_matches() -> None:
    page = FULL_PAGE.replace("대구광역시 달성군 다사읍 세천로 128-1", "대구 달성군 세천로128-1")

    assert find_missing_business_facts(page, _features()) == []


def test_a_feature_model_without_business_facts_reports_nothing() -> None:
    assert find_missing_business_facts("<html></html>", FeatureModel()) == []


def _hours_features() -> FeatureModel:
    return FeatureModel(business=BusinessInfo(business_information=["영업시간: 09:00 – 18:00"]))


def test_korean_hour_forms_match_the_briefed_hours() -> None:
    for shown in ("오전 9시 ~ 오후 6시", "9시-18시", "09:00~18:00"):
        assert find_missing_business_facts(f"<p>{shown}</p>", _hours_features()) == []


def test_hours_absent_from_the_page_are_reported() -> None:
    findings = find_missing_business_facts("<p>오전 10시 ~ 오후 5시</p>", _hours_features())

    assert findings == ["brief fact missing from page: 영업시간 09:00 – 18:00"]


def test_brief_fact_findings_apply_to_created_pages_only(tmp_path) -> None:
    from wra.core.iteration import _brief_fact_findings
    from wra.core.preparation import PreparedPage

    features = FeatureModel(business=BusinessInfo(phone=["053-242-7498"]))
    made = dict(slug="index", relative="index.html", html="", features=features, run_root=tmp_path, data_dir=tmp_path, is_entry=True)

    assert _brief_fact_findings(PreparedPage(**made), "<p>no phone</p>") == []
    assert len(_brief_fact_findings(PreparedPage(**made, created=True), "<p>no phone</p>")) == 1


def _hours_page_findings(brief_hours: str, shown: str) -> list[str]:
    features = FeatureModel(business=BusinessInfo(business_information=[f"영업시간: {brief_hours}"]))
    return find_missing_business_facts(f"<p>{shown}</p>", features)


def test_hours_with_a_changed_minute_are_reported() -> None:
    assert _hours_page_findings("09:30–18:30", "오전 9시–오후 6시") != []
    assert _hours_page_findings("09:30–18:30", "09:00–18:30") != []


def test_hours_with_swapped_meridiem_are_reported() -> None:
    assert _hours_page_findings("09:00–18:00", "오후 9시–오전 6시") != []


def test_hours_in_other_formats_of_the_same_times_pass() -> None:
    for shown in ("오전 9시 30분–오후 6시 30분", "09:30–18:30", "9시 30분–18시 30분", "9:30 AM–6:30 PM"):
        assert _hours_page_findings("09:30–18:30", shown) == []
    for shown in ("9am–6pm", "오전 9시–18시", "9시–오후 6시"):
        assert _hours_page_findings("09:00–18:00", shown) == []
    assert _hours_page_findings("오전 9시–오후 6시 30분", "09:00–18:30") == []


@pytest.mark.parametrize(
    ("brief_hours", "shown"),
    [
        ("09:00–18:00", "9시~6시"),
        ("09:00–18:00", "평일 9시부터 6시까지"),
        ("09:00–18:00", "오전 9시 ~ 6시"),
        ("09:00–18:00", "아침 9시부터 저녁 6시까지"),
        ("09:00–18:00", "9:00 - 6:00"),
        ("13:00–22:00", "오후 1시~10시"),
        ("10:00-22:00", "오전 10시 ~ 밤 10시"),
        ("09:00", "9시"),
        ("09:00", "오전 9시"),
        ("09:00", "9:00"),
        ("11:00-21:00", "낮 11시 ~ 밤 9시"),
        ("18:00-02:00", "저녁 6시 ~ 밤 2시"),
        ("17:00-01:00", "오후 5시 ~ 밤 1시"),
    ],
)
def test_ordinary_korean_hour_notation_passes(brief_hours: str, shown: str) -> None:
    assert _hours_page_findings(brief_hours, shown) == []


@pytest.mark.parametrize(
    ("brief_hours", "shown"),
    [
        ("09:00–18:00", "오후 9시–오전 6시"),
        ("09:30–18:30", "오전 9시–오후 6시"),
        ("09:00–18:00", "09:00–18:30"),
        ("09:00", "오후 9시"),
        ("09:00", "21:00"),
        ("11:00-21:00", "오후 11시 ~ 오후 9시"),
        ("11:00-21:00", "23:00 ~ 21:00"),
    ],
)
def test_contradicting_hours_are_reported(brief_hours: str, shown: str) -> None:
    assert _hours_page_findings(brief_hours, shown) != []


def test_label_matching_is_linear_on_adversarial_line():
    import time

    line = "주소: a" + " " * 40000 + "b"
    started = time.perf_counter()
    facts = extract_brief_facts(line)
    assert time.perf_counter() - started < 0.5
    assert facts["address"] == line[len("주소: "):]


def test_label_matching_still_strips_decoration():
    facts = extract_brief_facts("- **주소:** 서울시 강남구 테헤란로 1 **  ")
    assert facts["address"] == "서울시 강남구 테헤란로 1"


def test_a_relative_href_does_not_stand_in_for_the_briefs_absolute_link() -> None:
    from wra.validator.brief_facts import find_dropped_brief_facts

    brief = "docs: https://example.com/Docs"
    assert find_dropped_brief_facts('<a href="example.com/Docs">d</a>', brief)
    assert find_dropped_brief_facts('<a href="https://example.com/docs">d</a>', brief)
    assert not find_dropped_brief_facts('<a href="HTTPS://EXAMPLE.com/Docs">d</a>', brief)
    assert not find_dropped_brief_facts("<a href='https://example.com/Docs'>d</a>", brief)


@pytest.mark.parametrize(
    ("html", "brief", "dropped"),
    [
        ("<p>see https://example.com/Docs now</p>", "https://example.com/Docs", True),
        ('<img src="https://cdn.example.com/x.png">', "https://cdn.example.com/x.png", True),
        ('<a href="https://x.com/page?ref=a">p</a>', "https://x.com/page", False),
        ('<a href="https://x.com/page#top">p</a>', "https://x.com/page", False),
        ('<a href="https://x.com/page/?q=1">p</a>', "https://x.com/page", False),
        ('<a href="https://x.com/page/">p</a>', "https://x.com/page", False),
        ('<a href="https://x.com/page?q=2">p</a>', "https://x.com/page?q=1", True),
        ('<a href="https://x.com/page?q=1#a">p</a>', "https://x.com/page?q=1", False),
        ('<a href="//X.com/page">p</a>', "https://x.com/page", False),
        ('<a href="example.com/Docs">https://example.com/Docs</a>', "https://example.com/Docs", True),
        ('<a href="example.com/Docs">d</a><a href="https://example.com/Docs">d</a>', "https://example.com/Docs", False),
    ],
)
def test_brief_links_match_by_destination_not_by_substring(html: str, brief: str, dropped: bool) -> None:
    from wra.validator.brief_facts import find_dropped_brief_facts

    assert bool(find_dropped_brief_facts(html, brief)) is dropped


def test_find_invented_emails_flags_only_addresses_the_brief_does_not_give() -> None:
    from wra.validator.brief_facts import find_invented_emails

    brief = "- 이메일: Hello@Morirt.xyz\n- 보조: mail@Example.org"
    page = (
        '<a href="mailto:HELLO@morirt.xyz?subject=hi&amp;body=x">a</a><a href="mailto:hello%40morirt.xyz">b</a>'
        '<input placeholder="you@example.com"><script>var m="s@script.dev"</script><style>.a{content:"s@style.dev"}</style>'
        '<template><a href="mailto:t@template.dev">t</a></template><!-- c@comment.dev --><p>MAIL@example.org</p>'
    )
    assert find_invented_emails(page, brief) == []

    findings = find_invented_emails('<a href="mailto:fake%40gmail.com,hello@morirt.xyz">x</a><p>Reach me: other&#64;site.io.</p>', brief)
    assert len(findings) == 2
    assert any("fake@gmail.com" in finding and "Hello@Morirt.xyz" in finding and "mail@Example.org" in finding for finding in findings)
    assert any("other@site.io" in finding for finding in findings)


def test_find_invented_emails_needs_brief_text() -> None:
    from wra.validator.brief_facts import find_invented_emails

    assert find_invented_emails('<a href="mailto:a@b.co">a</a>', "") == []
    assert find_invented_emails('<a href="mailto:a@b.co">a</a>', "  \n") == []
    assert "none" in find_invented_emails('<a href="mailto:a@b.co">a</a>', "no address here")[0]


def test_find_invented_emails_ignores_git_remotes_and_package_versions_but_not_real_addresses() -> None:
    from wra.validator.brief_facts import find_invented_emails

    brief = "- 이메일: hello@morirt.xyz"
    page = "<pre>git clone git@github.com:u/dmw.git</pre><p>git@github.com:u/dmw.git</p><code>npm i react@18.2.0</code>"
    assert find_invented_emails(page, brief) == []

    findings = find_invented_emails("<p>Mail contact@example.com.</p><p>or sales@example.org: call us</p><p>x@host.dev</p>", brief)
    assert [address for address in ("contact@example.com", "sales@example.org", "x@host.dev") if any(f'"{address}"' in finding for finding in findings)] == ["contact@example.com", "sales@example.org", "x@host.dev"]


def test_find_overstated_role_flags_present_tense_claims_only() -> None:
    from wra.validator.brief_facts import find_overstated_role

    brief = "- 이름: 박민재\n- 소개: 백엔드 개발자를 목표로 공부하는 대학생입니다.\n- 진로 목표: 백엔드 개발자"
    page = "<p>재학 중인 <span>백엔드 개발자</span>입니다. 시스템을 구축하는 개발자입니다.</p><p>저는 백엔드 개발자 박민재입니다.</p>"
    findings = find_overstated_role(page, brief)
    assert len(findings) == 3
    assert all("목표" in finding for finding in findings)

    clean = (
        "<h1>백엔드 개발자</h1><p>Backend Developer</p><p>백엔드 개발자 지망생입니다. 개발자로 성장하는 개발자입니다.</p>"
        "<p>도구를 보여주는 개발자가 관리합니다.</p><title>박민재 - 백엔드 개발자 포트폴리오</title>"
    )
    assert find_overstated_role(clean, brief) == []
    assert find_overstated_role(page, "- 직무: 백엔드 개발자") == []
    assert find_overstated_role(page, brief + "\n- 저는 현직 개발자입니다.") == []


def test_find_invented_expansions_flags_spellings_the_brief_does_not_give() -> None:
    from wra.validator.brief_facts import find_invented_expansions

    brief = "### DMW\n\n- 설명: 장치 관리\n\n### WRA\n\n- 설명: 파이프라인"
    page = "<h3>DMW: Device Management Web</h3><article><h3>WRA</h3><p>설명</p><p>Web Replication Automation</p></article><p>Device</p><p>Management</p><p>Web</p>"
    findings = find_invented_expansions(page, brief)
    assert len(findings) == 2
    assert '"Device Management Web"' in findings[0] and '"Web Replication Automation"' in findings[1]
    assert find_invented_expansions(page, brief + "\nDevice Management Web, Web Replication Automation") == []
    assert find_invented_expansions("<p>Token Monitor, Windows Remote Access</p>", "## Token Monitor") == []


_GOAL_BRIEF = "- 이름: 박민재\n- 소개: 백엔드 개발자를 목표로 공부하는 대학생입니다.\n- 진로 목표: 백엔드 개발자"


@pytest.mark.parametrize("brief", [
    "- 소개: 5년차 백엔드 개발자\n- 성과: 개발자 채용 준비 과정 개선",
    "- 직무: 백엔드 개발자\n- 활동: 학생 개발자 모임 운영",
    "- 소개: 꾸준히 성장하는 백엔드 개발자입니다.",
    _GOAL_BRIEF + "\n- 현재: 스타트업에서 백엔드 개발자로 근무 중",
    _GOAL_BRIEF + "\n- 직무: 백엔드 개발자",
])
def test_find_overstated_role_stays_silent_when_the_brief_states_the_role(brief: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert find_overstated_role("<p>재학 중인 백엔드 개발자입니다.</p>", brief) == []


def test_find_overstated_role_needs_the_person_as_subject() -> None:
    from wra.validator.brief_facts import find_overstated_role

    others = "<p>멘토는 10년차 개발자입니다.</p><p>이 도구의 주 사용자는 개발자입니다.</p><p>예비 개발자입니다.</p><p>백엔드를 지향하는 개발자입니다.</p><p>배우는 개발자입니다.</p><p>개발자를 향해 가는 개발자입니다.</p>"
    assert find_overstated_role(others, _GOAL_BRIEF) == []
    own = "<p>저는 백엔드 개발자입니다.</p><p>박민재는 개발자입니다.</p>"
    assert len(find_overstated_role(own, _GOAL_BRIEF)) == 2


@pytest.mark.parametrize(("page", "brief"), [
    ("<nav><a>Work</a> <a>Resume</a> <a>About</a></nav><h3>WRA</h3>", "### WRA"),
    ("<p>WRA</p><p>Web React Angular</p>", "### WRA\n- 기술: Web, React, Angular"),
    ("<p>Device Management Web (DMW)</p>", "### DMW\n- Device-Management Web"),
    ("<p>Device Management Web (DMW)</p>", "### DMW\n- **D**evice **M**anagement **W**eb"),
    ("<h2>AI</h2><p>Apple Intelligence support</p>", "## AI"),
    ("<p>Apache Pulsar Integration</p>", "## API"),
])
def test_find_invented_expansions_ignores_runs_that_do_not_expand_the_acronym(page: str, brief: str) -> None:
    from wra.validator.brief_facts import find_invented_expansions

    assert find_invented_expansions(page, brief) == []


def test_find_invented_expansions_flags_a_two_letter_acronym_only_when_adjacent() -> None:
    from wra.validator.brief_facts import find_invented_expansions

    assert len(find_invented_expansions("<p>RT (Real Time)</p>", "## RT")) == 1


@pytest.mark.parametrize("brief", [
    "- 소개: 서버를 만드는 백엔드 개발자\n- 프로젝트 목표: 개발자 생산성 향상",
    "- 경력: ABC사 백엔드 개발자 (2023~현재)\n- 목표: 풀스택 개발자",
    "- Position: 백엔드 개발자\n- 목표: 시니어 개발자",
])
def test_find_overstated_role_needs_every_mention_of_the_role_to_be_a_goal(brief: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert find_overstated_role("<p>재학 중인 백엔드 개발자입니다.</p>", brief) == []


@pytest.mark.parametrize("sentence", [
    "클라이언트는 개발자입니다.",
    "테크 리드는 10년차 개발자입니다.",
    "아버지는 개발자입니다.",
    "누나는 개발자입니다.",
    "대상 사용자: 개발자입니다.",
    "팀원 모두 개발자입니다.",
])
def test_find_overstated_role_ignores_sentences_about_others(sentence: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert find_overstated_role(f"<p>{sentence}</p>", _GOAL_BRIEF) == []


@pytest.mark.parametrize("acronym", ["API", "SQL", "AWS", "LLM", "UX", "CV"])
def test_find_invented_expansions_exempts_common_technical_acronyms(acronym: str) -> None:
    from wra.validator.brief_facts import find_invented_expansions

    run = " ".join(f"{letter}xx" for letter in acronym)
    assert find_invented_expansions(f"<h3>{acronym}</h3><p>{run}</p><p>{acronym} ({run})</p>", f"### {acronym}") == []


@pytest.mark.parametrize("page", [
    "<h3>DMW</h3><p>Our Device Management Web runs here</p>",
    "<h3>DMW</h3><p>a</p><p>b</p><p>c</p><p>d</p><p>Device Management Web</p>",
    "<p>Device Management Web</p><h3>DMW</h3>",
])
def test_find_invented_expansions_ignores_runs_that_do_not_label_the_acronym(page: str) -> None:
    from wra.validator.brief_facts import find_invented_expansions

    assert find_invented_expansions(page, "### DMW") == []


@pytest.mark.parametrize("sentence", [
    "백엔드 개발자로서 견고한 시스템 아키텍처와 효율적인 데이터 처리를 목표로 합니다.",
    "백엔드 개발자로써 안정적인 서비스를 운영합니다.",
])
def test_find_overstated_role_flags_acting_as_the_role(sentence: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert len(find_overstated_role(f"<p>{sentence}</p>", _GOAL_BRIEF)) == 1


@pytest.mark.parametrize("sentence", [
    "개발자로서 성장하고 싶습니다.",
    "개발자로서의 꿈을 키웁니다.",
    "예비 개발자로서 기록합니다.",
    "개발자로서 첫걸음을 준비합니다.",
    "학생 개발자로서 활동합니다.",
    "개발자로서 일하는 것을 목표로 합니다.",
    "멘토는 개발자로서 조언합니다.",
])
def test_find_overstated_role_allows_wishes_and_others_acting_as_the_role(sentence: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert find_overstated_role(f"<p>{sentence}</p>", _GOAL_BRIEF) == []


@pytest.mark.parametrize("page", [
    "<p>백엔드 개발자를 목표로 공부합니다.</p>",
    "<dl><dt>진로 목표</dt><dd>백엔드 개발자</dd></dl>",
    "<p>희망 직무: 백엔드 개발자</p>",
    "<p>I build reliable backend services with Python and Django every day. 개발자</p>",
])
def test_find_unstated_goal_accepts_a_stated_goal_and_non_korean_pages(page: str) -> None:
    from wra.validator.brief_facts import find_unstated_goal

    assert find_unstated_goal(page, _GOAL_BRIEF) == []


@pytest.mark.parametrize("page", [
    "<h1>백엔드 개발자</h1><p>서버를 만드는 대학생입니다.</p>",
    "<p>백엔드 개발자로서 효율적인 데이터 처리를 목표로 합니다.</p>",
])
def test_find_unstated_goal_reports_a_page_that_never_states_it(page: str) -> None:
    from wra.validator.brief_facts import find_unstated_goal

    findings = find_unstated_goal(page, _GOAL_BRIEF)
    assert len(findings) == 1 and "개발자" in findings[0]
    assert find_unstated_goal(page, "- 직무: 백엔드 개발자") == []


@pytest.mark.parametrize("page", [
    "<p>백엔드 개발을 목표로 공부하는 대학생입니다.</p>",
    "<p>백엔드 개발 분야를 지망합니다.</p>",
])
def test_find_unstated_goal_accepts_the_field_as_the_aim(page: str) -> None:
    from wra.validator.brief_facts import find_unstated_goal

    assert find_unstated_goal(page, _GOAL_BRIEF) == []


@pytest.mark.parametrize("page", [
    "<p>개발자로서 효율적인 데이터 처리를 목표로 합니다.</p>",
    "<p>웹 개발 프로젝트를 준비했습니다.</p>",
])
def test_find_unstated_goal_needs_the_field_to_be_the_aim(page: str) -> None:
    from wra.validator.brief_facts import find_unstated_goal

    assert len(find_unstated_goal(page, _GOAL_BRIEF)) == 1


@pytest.mark.parametrize("page", [
    "<p>서버 개발자로 일하고자 합니다.</p>",
    "<p>백엔드 개발자로 취업하려고 합니다.</p>",
    "<p>백엔드 개발자를 향한 여정</p>",
    "<p>백엔드 엔지니어를 꿈꾸는 김하늘입니다.</p>",
    "<p>Backend Developer를 목표로 합니다.</p>",
    "<dl><dt>진로</dt><dd>백엔드 개발자</dd></dl>",
])
def test_find_unstated_goal_accepts_other_goal_wordings(page: str) -> None:
    from wra.validator.brief_facts import find_unstated_goal

    assert find_unstated_goal(page, "- 진로 목표: 백엔드 개발자") == []


@pytest.mark.parametrize("sentence", [
    "개발자로서 커리어를 시작하고자 합니다.",
    "백엔드 개발자로서 첫발을 내딛습니다.",
    "개발자로서 첫걸음을 내딛습니다.",
    "개발자로서 나아갈 방향을 고민합니다.",
    "개발자로서 갖춰야 할 기본기를 익힙니다.",
    "선배 개발자로서 조언해 주신 분께 감사합니다.",
    "동료 개발자로서 함께해 주셔서 감사합니다.",
    "멘토 개발자로서 도움을 주었습니다.",
])
def test_find_overstated_role_allows_aspirations_and_other_people(sentence: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert find_overstated_role(f"<p>{sentence}</p>", _GOAL_BRIEF) == []


@pytest.mark.parametrize("sentence", [
    "백엔드 개발자로서 팀과 함께 서비스를 운영합니다.",
    "백엔드 개발자로서 동료와 협업하며 서비스를 운영합니다.",
    "백엔드 개발자로서 확장성을 고민하며 시스템을 설계합니다.",
    "백엔드 개발자로서 2020년에 커리어를 시작해 서비스를 운영합니다.",
    "백엔드 개발자로서 서비스를 운영하고 나아가 인프라까지 담당합니다.",
    "백엔드 개발자로서 현장에서 익힌 기술로 서비스를 운영합니다.",
    "백엔드 개발자로서 필요한 역량을 갖춰 서비스를 운영합니다.",
    "백엔드 개발자로서 고객이 맡겨 주신 서비스를 운영합니다.",
])
def test_find_overstated_role_exemptions_stay_narrow(sentence: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert len(find_overstated_role(f"<p>{sentence}</p>", _GOAL_BRIEF)) == 1


def test_find_unstated_goal_needs_the_role_right_before_hyanghan() -> None:
    from wra.validator.brief_facts import find_unstated_goal

    assert len(find_unstated_goal("<p>사용자를 향한 마음을 가진 백엔드 개발자입니다.</p>", "- 진로 목표: 백엔드 개발자")) == 1


@pytest.mark.parametrize("sentence", [
    "개발자로서 나아가고 있습니다.",
    "개발자로서 첫 커리어를 시작하는 김하늘입니다.",
    "개발자로서 조언해 주신 선배께 감사합니다.",
])
def test_find_overstated_role_allows_beginnings_and_thanks(sentence: str) -> None:
    from wra.validator.brief_facts import find_overstated_role

    assert find_overstated_role(f"<p>{sentence}</p>", _GOAL_BRIEF) == []


def test_find_unstated_goal_accepts_moving_toward_the_role() -> None:
    from wra.validator.brief_facts import find_unstated_goal

    assert find_unstated_goal("<p>백엔드 개발자로 나아가는 김하늘입니다.</p>", "- 진로 목표: 백엔드 개발자") == []
