from wra.validator.brief_facts import MISSING_BRIEF_FACT_PREFIX, find_dropped_brief_facts, locate_brief_facts

BRIEF = """# 포트폴리오

## 기술 스택
- Node.js, TS, PHP
- Fastify 기반 API 서버
- Wake-on-LAN 매직 패킷으로 원격 전원 켜기
- xUnit 테스트
- 영남대학교 정보통신공학과 복학

## 수상
- 2022. 12. SW미래채움 과학기술정보통신부장관상
"""

PAGE = """<html><body>
<p>Node.js PHP 개발, 영남대 정보통신공학과 복학</p>
<p>2022년 12월 SW미래채움 수상</p>
</body></html>"""


def test_a_reworded_item_that_keeps_a_key_token_is_not_flagged() -> None:
    findings = find_dropped_brief_facts(PAGE, BRIEF)

    assert not any("영남대학교" in finding or "Node.js" in finding for finding in findings)


def test_items_with_no_surviving_token_are_flagged() -> None:
    findings = find_dropped_brief_facts(PAGE, BRIEF)

    assert f"{MISSING_BRIEF_FACT_PREFIX}: item Fastify 기반 API 서버" in findings
    assert f"{MISSING_BRIEF_FACT_PREFIX}: item xUnit 테스트" in findings
    assert any(finding.endswith("item Wake-on-LAN 매직 패킷으로 원격 전원 켜기") for finding in findings)


def test_a_reformatted_date_is_not_flagged() -> None:
    assert not any(" date " in finding for finding in find_dropped_brief_facts(PAGE, BRIEF))


def test_a_dropped_date_is_flagged() -> None:
    findings = find_dropped_brief_facts("<p>Node.js</p>", BRIEF)

    assert any(" date " in finding for finding in findings)


def test_a_url_without_scheme_or_www_counts_as_present() -> None:
    brief = "- 링크: https://www.github.com/name0825/Repo/\n"

    assert find_dropped_brief_facts('<a href="https://github.com/name0825/Repo">x</a>', brief) == []


def test_a_missing_url_is_flagged() -> None:
    brief = "소스: https://github.com/name0825/repo"

    assert find_dropped_brief_facts("<p>x</p>", brief) == [f"{MISSING_BRIEF_FACT_PREFIX}: url https://github.com/name0825/repo"]


def test_design_directive_lists_are_not_facts() -> None:
    brief = "design:\n  tone: [minimal, technical]\n  must:\n    - 다크 모드 기본\nnav: [About, Skills]\n"

    assert find_dropped_brief_facts("<p>nothing</p>", brief) == []


def test_contacts_and_quantities_are_left_to_the_contact_check() -> None:
    brief = "## 연락\n- Phone: 010-4353-7498\n- Email: admin@morirt.xyz\n- 1,200\n"

    assert find_dropped_brief_facts("<p>x</p>", brief) == []


def test_flow_list_members_are_checked_individually() -> None:
    brief = "## 스킬\nitems: [Python, Fastify]\n"

    assert find_dropped_brief_facts("<p>Python</p>", brief) == [f"{MISSING_BRIEF_FACT_PREFIX}: item Fastify"]


def test_an_empty_brief_yields_nothing() -> None:
    assert find_dropped_brief_facts("<p>x</p>", "") == []
    assert find_dropped_brief_facts("<p>x</p>", "   \n") == []


def test_findings_are_capped_and_deduplicated() -> None:
    brief = "## 목록\n" + "\n".join(f"- Tool{chr(97 + index)}{chr(97 + index)}x" for index in range(20)) + "\n- Toolaax\n"

    findings = find_dropped_brief_facts("<p>x</p>", brief)

    assert len(findings) == 12
    assert len(set(findings)) == 12


def test_a_group_name_with_an_items_sibling_is_not_checked_but_a_project_name_is() -> None:
    brief = (
        "sections:\n"
        "  - id: skills\n"
        "    groups:\n"
        "      - name: Back-end\n"
        "        items: [Python]\n"
        "  - id: projects\n"
        "    items:\n"
        "      - name: Fastify Dashboard\n"
        "        stack: [Python]\n"
        "        summary: x\n"
    )

    assert find_dropped_brief_facts("<p>Python</p>", brief) == [f"{MISSING_BRIEF_FACT_PREFIX}: item Fastify Dashboard"]


def test_urls_are_cut_at_non_ascii_markup_and_trailing_punctuation() -> None:
    page = '<a href="https://github.com/foo">a</a><a href="https://x.com/me">b</a>'

    assert find_dropped_brief_facts(page, "https://github.com/foo에서 만든 것") == []
    assert find_dropped_brief_facts(page, "**https://github.com/foo**") == []
    assert find_dropped_brief_facts(page, "연락: https://x.com/me:") == []
    assert find_dropped_brief_facts(page, "(https://github.com/foo)") == []


def test_url_host_case_query_entities_and_percent_encoding_are_tolerated() -> None:
    page = '<a href="https://example.com/search?a=1&amp;b=2">a</a><a href="https://example.com/%EA%B0%80%EB%82%98">b</a>'

    assert find_dropped_brief_facts(page, "https://Example.COM/search?a=1&b=2") == []
    assert find_dropped_brief_facts(page, "https://example.com/%EA%B0%80%EB%82%98") == []
    assert find_dropped_brief_facts('<a href="https://example.com/가나">b</a>', "https://example.com/%EA%B0%80%EB%82%98") == []


def test_a_fact_present_only_in_an_attribute_counts_as_present() -> None:
    brief = "## 스킬\n- Fastify\n- Vite\n- Docker\n- Redis\n"
    page = '<img alt="Fastify"><span title="Vite"></span><button aria-label="Docker">x</button>'

    assert find_dropped_brief_facts(page, brief) == [f"{MISSING_BRIEF_FACT_PREFIX}: item Redis"]


def test_a_year_led_line_is_not_a_numbered_list_item() -> None:
    assert find_dropped_brief_facts("<p>x</p>", "## 경력\n2022. 입사 확정\n") == []


def test_flow_list_under_directive_heading_is_ignored() -> None:
    brief = "## Design Guidelines\nfonts: [Pretendard, Inter]\n## Stack\n- Python\n"

    assert find_dropped_brief_facts("<p>Python</p>", brief) == []


def test_a_labelled_comma_list_is_checked_member_by_member() -> None:
    brief = "## 프로젝트\n### DMW\n* 기술: Fastify, React, Vite\n"

    findings = find_dropped_brief_facts("<html><body><p>React</p></body></html>", brief)

    assert f"{MISSING_BRIEF_FACT_PREFIX}: item Fastify" in findings
    assert f"{MISSING_BRIEF_FACT_PREFIX}: item Vite" in findings
    assert not any(finding.endswith("item React") for finding in findings)


def test_a_prose_item_with_commas_stays_one_item() -> None:
    brief = "## 프로젝트\n- 로컬 네트워크의 장치를 관리하고, 상태를 보여주는 웹 애플리케이션입니다.\n"

    assert find_dropped_brief_facts("<html><body><p>장치 관리</p></body></html>", brief) == []


def test_a_thousands_separator_does_not_split_an_item() -> None:
    brief = "## 성과\n- 매출 1,200만원 달성\n"

    assert find_dropped_brief_facts("<html><body><p>없음</p></body></html>", brief) == [
        f"{MISSING_BRIEF_FACT_PREFIX}: item 매출 1,200만원 달성"
    ]


def test_clause_joined_prose_is_not_split() -> None:
    brief = "## 프로젝트\n- React로 UI를 만들고, Redux로 상태 관리\n"

    assert find_dropped_brief_facts("<html><body><p>React UI</p></body></html>", brief) == []


def test_a_short_ascii_fact_is_located_on_its_own_line() -> None:
    brief = "## 기술\n- Google Cloud 운영\n- 기술: Go, Rust\n"

    located = locate_brief_facts(brief, [f"{MISSING_BRIEF_FACT_PREFIX}: item Go"])

    assert located == [{"fact": "Go", "source_line": "- 기술: Go, Rust"}]


def test_a_url_finding_carries_a_restore_snippet_and_an_item_finding_does_not() -> None:
    located = locate_brief_facts(URL_BRIEF, [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"])

    assert located[0]["restore_as"] == '<a href="https://github.com/name0825/dmw">'

    brief = "## 기술\n- Google Cloud 운영\n- 기술: Go, Rust\n"
    located = locate_brief_facts(brief, [f"{MISSING_BRIEF_FACT_PREFIX}: item Go"])

    assert "restore_as" not in located[0]


def test_a_member_repeated_across_projects_is_reported_once() -> None:
    brief = "## 프로젝트\n### A\n* 기술: React, Vite\n### B\n* 기술: React, Zod\n"

    findings = find_dropped_brief_facts("<html><body><p>없음</p></body></html>", brief)

    assert sum(finding.endswith("item React") for finding in findings) == 1


URL = "https://github.com/name0825/dmw"
URL_BRIEF = f"## 프로젝트\n* 저장소: {URL}\n"


def test_a_url_shown_only_as_the_text_of_a_placeholder_anchor_is_flagged() -> None:
    for href in ('href="#"', 'href=""', 'href="javascript:void(0)"', ""):
        page = f'<html><body><a {href} data-wra-field="저장소">{URL}</a></body></html>'

        assert find_dropped_brief_facts(page, URL_BRIEF) == [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]


def test_a_url_in_plain_text_outside_any_anchor_is_flagged() -> None:
    page = f"<html><body><p>{URL}</p><a href=\"#\">{URL}</a></body></html>"

    assert find_dropped_brief_facts(page, URL_BRIEF) == [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]


def test_a_url_shown_in_a_span_without_an_href_is_flagged_until_linked() -> None:
    page = f"<html><body><span>{URL}</span></body></html>"

    assert find_dropped_brief_facts(page, URL_BRIEF) == [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]

    linked = f'<html><body><span>{URL}</span><a href="{URL}">코드</a></body></html>'

    assert find_dropped_brief_facts(linked, URL_BRIEF) == []


def test_a_url_with_a_working_link_elsewhere_is_not_hidden_by_a_placeholder_anchor() -> None:
    page = f'<html><body><a href="#">{URL}</a><a href="{URL}">코드</a></body></html>'

    assert find_dropped_brief_facts(page, URL_BRIEF) == []


def test_a_fact_label_is_checked_while_generic_labels_are_not() -> None:
    brief = "## 학력\n* 영남대학교 정보통신공학과: 입학\n* 데이터베이스: 입학\n* 진로 목표: 입학\n"
    page = "<html><body><p>입학</p><p data-wra-field=\"영남대학교 정보통신공학과\">입학</p></body></html>"

    assert find_dropped_brief_facts(page, brief) == [f"{MISSING_BRIEF_FACT_PREFIX}: item 영남대학교 정보통신공학과"]
    assert find_dropped_brief_facts(page.replace("<p>입학</p>", "<p>영남대학교 입학</p>"), brief) == []


def test_generic_english_labels_are_not_checked_as_facts() -> None:
    brief = "## 프로젝트\n* Description: 원격 제어\n* Main features: 전원 관리\n* Repository URL: 소스 공개\n* Responsibilities: 서버 개발\n"
    page = "<html><body><p>원격 제어</p><p>전원 관리</p><p>소스 공개</p><p>서버 개발</p></body></html>"

    assert find_dropped_brief_facts(page, brief) == []


def test_a_url_only_in_a_link_nested_inside_another_link_is_flagged() -> None:
    page = f'<html><body><a href="#"><a href="{URL}">코드</a></a></body></html>'

    assert find_dropped_brief_facts(page, URL_BRIEF) == [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]
    assert find_dropped_brief_facts(f'<html><body><a href="{URL}"><span>코드</span></a><a href="#">x</a></body></html>', URL_BRIEF) == []


def test_a_url_in_src_or_a_link_tag_does_not_count_as_a_clicked_link() -> None:
    page = f'<html><head><link rel="canonical" href="{URL}"></head><body><img src="{URL}"></body></html>'

    assert find_dropped_brief_facts(page, URL_BRIEF) == [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]
    assert find_dropped_brief_facts(f'<html><body><map><area href="{URL}"></map></body></html>', URL_BRIEF) == []


def test_an_unclosed_link_does_not_hide_the_links_after_it() -> None:
    other = "https://github.com/name0825/other"
    page = f'<html><body><a href="#">x<p><a href="{URL}">r</a></p><a href="{other}">s</a></body></html>'
    brief = f"## 프로젝트\n* 저장소: {URL}\n* 다른: {other}\n"

    assert find_dropped_brief_facts(page, brief) == [f"{MISSING_BRIEF_FACT_PREFIX}: url {URL}"]


def _items(findings: list[str]) -> list[str]:
    return [finding.removeprefix(f"{MISSING_BRIEF_FACT_PREFIX}: item ") for finding in findings if " item " in finding]


def test_a_mixed_hangul_latin_list_member_needs_its_latin_identifier() -> None:
    brief = "## 기능\n- 주요 기능: 장치 등록, WebSocket 실시간 갱신, SSH 원격 명령\n"

    assert _items(find_dropped_brief_facts("<p>장치 등록, 실시간 알림, SSH 접속</p>", brief)) == ["WebSocket 실시간 갱신"]
    assert find_dropped_brief_facts("<p>장치 등록, websocket 기반 실시간 갱신, SSH 접속</p>", brief) == []


def test_a_mixed_member_outside_a_list_keeps_the_any_token_rule() -> None:
    brief = "## 기능\n- WebSocket 실시간 갱신\n"

    assert find_dropped_brief_facts("<p>실시간 알림</p>", brief) == []


QUANTITY_BRIEF = "## 프로젝트\n- 설명: 사용량 한도(5시간·주간) 사용률을 보여줍니다.\n"


def test_a_quantity_enumeration_merged_into_a_rate_is_flagged() -> None:
    assert _items(find_dropped_brief_facts("<p>주당 5시간 사용량 한도</p>", QUANTITY_BRIEF)) == ["5시간·주간"]
    assert _items(find_dropped_brief_facts("<p>사용량 한도: 주간 5시간 사용률</p>", QUANTITY_BRIEF)) == ["5시간·주간"]
    assert _items(find_dropped_brief_facts("<p>사용량 한도 5시간 사용률</p>", QUANTITY_BRIEF)) == ["5시간·주간"]


def test_a_quantity_enumeration_kept_apart_passes() -> None:
    for page in ("<p>사용량 한도(5시간·주간) 사용률</p>", "<p>사용량 한도 5시간/주간 사용률</p>", "<p>사용량 한도 5시간 및 주간 사용률</p>"):
        assert find_dropped_brief_facts(page, QUANTITY_BRIEF) == []


def test_a_single_parenthetical_is_not_an_enumeration() -> None:
    assert find_dropped_brief_facts("<p>언어 사용</p>", "## 기술\n- 언어 사용(C#)\n") == []


REMAINING_BRIEF = "## 프로젝트\n- 설명: 사용률과 리셋까지 남은 시간을 보여줍니다.\n"


def test_a_remaining_time_without_its_subject_is_flagged() -> None:
    assert _items(find_dropped_brief_facts("<p>사용률 표시, 남은 시간 표시</p>", REMAINING_BRIEF)) == ["리셋까지 남은 시간"]


def test_a_remaining_time_with_a_synonym_subject_passes() -> None:
    assert find_dropped_brief_facts("<p>사용률과 초기화 시점까지의 시간</p>", REMAINING_BRIEF) == []
    assert find_dropped_brief_facts("<p>사용률, 리셋 시각까지 남은 시간</p>", REMAINING_BRIEF) == []


EDUCATION_BRIEF = "# 이력\n\n## 소개\n- 현재: 영남대학교 정보통신공학과에 재학 중입니다.\n\n## 학력\n- 영남대학교 정보통신공학과: 2023.03 입학, 재학 중\n"
EDUCATION_ITEM = "영남대학교 정보통신공학과: 2023.03 입학, 재학 중"


def test_a_dated_entry_without_its_label_beside_the_date_is_flagged() -> None:
    page = "<h1>영남대학교 정보통신공학과 재학</h1>" + "<p>소개 문장</p>" * 30 + "<li>2023.03 입학, 재학 중</li>"

    assert _items(find_dropped_brief_facts(page, EDUCATION_BRIEF)) == [EDUCATION_ITEM]


def test_a_dated_entry_with_its_label_beside_the_date_passes() -> None:
    page = "<h1>영남대학교 정보통신공학과 재학</h1>" + "<p>소개 문장</p>" * 30 + "<li>영남대학교 정보통신공학과 2023.03 입학, 재학 중</li>"

    assert find_dropped_brief_facts(page, EDUCATION_BRIEF) == []


def test_a_dated_entry_whose_date_is_absent_is_left_to_the_date_check() -> None:
    findings = find_dropped_brief_facts("<p>영남대학교 정보통신공학과 재학</p>", EDUCATION_BRIEF)

    assert EDUCATION_ITEM not in _items(findings)
    assert any(" date " in finding for finding in findings)


def test_a_dated_entry_finding_locates_the_education_line_not_the_intro() -> None:
    located = locate_brief_facts(EDUCATION_BRIEF, [f"{MISSING_BRIEF_FACT_PREFIX}: item {EDUCATION_ITEM}"])

    assert EDUCATION_ITEM in located[0]["source_line"]
    assert "현재" not in located[0]["source_line"]


def test_only_duration_and_period_enumerations_are_checked() -> None:
    for inner in ("11시/14시", "2인, 35000원", "3개월, 4명", "10인, 프로젝터 포함", "2시간/주 3회", "11 am, 9 pm", "5 courses, wine pairing"):
        assert inner not in _items(find_dropped_brief_facts("<p>모집 안내 공지</p>", f"## 정보\n- 모집 안내({inner}) 공지\n")), inner
    assert _items(find_dropped_brief_facts("<p>학습 시간 공지</p>", "## 정보\n- 학습 시간(2시간, 매주) 공지\n")) == ["2시간, 매주"]


def test_a_merged_rate_the_brief_states_or_that_spans_elements_is_not_flagged() -> None:
    stated = "## 정보\n- 학습 안내(2시간·매일) 공지\n- 학습량 하루 2시간 권장\n"
    assert find_dropped_brief_facts("<p>2시간 매일 학습</p><p>학습량 하루 2시간</p>", stated) == []
    assert _items(find_dropped_brief_facts("<p>2시간 매일 학습</p><p>학습량 하루 2시간</p>", stated.replace("- 학습량 하루 2시간 권장\n", ""))) == ["2시간·매일"]
    assert find_dropped_brief_facts("<p>사용량 한도 5시간/주간</p><span>주간</span><span>5시간</span>", QUANTITY_BRIEF) == []
    assert find_dropped_brief_facts("<span>주간</span><span>5시간</span><p>사용량 한도 5시간/주간</p>", QUANTITY_BRIEF) == []
    assert _items(find_dropped_brief_facts("<p>5시간/주간 사용량 한도</p><p>주당 5시간</p>", QUANTITY_BRIEF)) == ["5시간·주간"]
    assert _items(find_dropped_brief_facts("<p>사용량 한도 5시간/주간 주당\n5시간</p>", QUANTITY_BRIEF)) == ["5시간·주간"]


def test_a_hangul_transliteration_satisfies_a_latin_identifier_but_not_a_longer_one() -> None:
    brief = "## 기술\n- 구성: 도구 모음, Java 서버 개발, Docker 컨테이너 배포\n"

    assert find_dropped_brief_facts("<p>도구 모음, 도커 컨테이너 배포, 자바 서버 개발</p>", brief) == []
    assert _items(find_dropped_brief_facts("<p>도구 모음, 도커 컨테이너 배포, 자바스크립트 서버 개발</p>", brief)) == ["Java 서버 개발"]
    assert _items(find_dropped_brief_facts("<p>도구 모음, 자바 서버 개발, 컨테이너 배포</p>", brief)) == ["Docker 컨테이너 배포"]


LONG_BRIEF = """## 프로젝트
### WRA
* 설명: 기존 HTML 사이트를 분석해 새 HTML을 생성하는 파이프라인입니다. 마크다운 브리프만 있으면 됩니다.
* 주요 기능: 원본 콘텐츠와 구조 추출, 디자인 명세 작성, HTML 자동 검증과 보정, Playwright로 데스크톱·태블릿·모바일을 렌더링해 점수 기반으로 회차를 반복
### Token Monitor
* 설명: Claude Code와 Codex의 사용량 한도를 보여주는 Windows 오버레이입니다.
* 주요 기능: 툴별 사용률 표시, 사용률 구간에 따른 색상 변화, 클릭 통과와 항상 위 표시, 트레이 메뉴와 업데이트 주기 설정, Windows 시작 시 자동 실행
"""


def _long_page(wra: str, tray: str, color: str = "툴별 사용률 표시 사용률 구간에 따른 색상 변화") -> str:
    return f"""<html><body><button aria-label="메뉴 열기">=</button>
<section><h3>WRA</h3><p>기존 HTML 사이트를 분석해 새 HTML을 생성하는 파이프라인입니다. 마크다운 브리프만 있으면 됩니다.</p>
<p>원본 콘텐츠와 구조 추출 디자인 명세 작성 HTML 자동 검증과 보정 {wra}</p></section>
<section><h3>Token Monitor</h3><p>Claude Code와 Codex의 사용량 한도를 보여주는 Windows 오버레이입니다.</p>
<p>{color} 클릭 통과와 항상 위 표시 {tray} Windows 시작 시 자동 실행</p></section>
</body></html>"""


WRA_FULL = "Playwright로 데스크톱·태블릿·모바일을 렌더링해 점수 기반으로 회차를 반복"
TRAY_FULL = "트레이 메뉴와 업데이트 주기 설정"


def _item_findings(page: str) -> list[str]:
    return [finding for finding in find_dropped_brief_facts(page, LONG_BRIEF) if f"{MISSING_BRIEF_FACT_PREFIX}: item " in finding]


def test_a_long_list_member_that_is_kept_verbatim_passes() -> None:
    assert _item_findings(_long_page(WRA_FULL, TRAY_FULL)) == []


def test_a_long_member_dropped_from_a_list_is_flagged_despite_a_menu_button_label() -> None:
    assert _item_findings(_long_page(WRA_FULL, "")) == [f"{MISSING_BRIEF_FACT_PREFIX}: item {TRAY_FULL}"]


def test_a_long_member_reduced_to_a_few_words_is_flagged() -> None:
    assert _item_findings(_long_page("Playwright 렌더링 평가", TRAY_FULL)) == [f"{MISSING_BRIEF_FACT_PREFIX}: item {WRA_FULL}"]


def test_a_long_member_with_only_one_of_its_clauses_left_is_flagged() -> None:
    assert _item_findings(_long_page(WRA_FULL, "트레이 메뉴")) == [f"{MISSING_BRIEF_FACT_PREFIX}: item {TRAY_FULL}"]


def test_a_reworded_long_member_is_not_flagged() -> None:
    for wra in ("Playwright 기반 반응형 렌더링 테스트 (데스크톱/태블릿/모바일) 점수 기반 반복 최적화", "Playwright를 통한 다중 디바이스 렌더링 및 점수 기반 회차 반복"):
        assert _item_findings(_long_page(wra, TRAY_FULL)) == []
    for tray in ("트레이 메뉴 및 업데이트 주기 설정", "트레이 메뉴, 업데이트 주기 설정"):
        assert _item_findings(_long_page(WRA_FULL, tray)) == []
    assert _item_findings(_long_page(WRA_FULL, TRAY_FULL, "툴별 사용률 표시 사용량 구간에 따라 색상을 변화시켜")) == []
    assert _item_findings(_long_page(WRA_FULL, TRAY_FULL).replace("클릭 통과와 항상 위 표시", "클릭 통과(Click-through) 및 항상 위 표시")) == []


def test_a_prose_description_with_commas_is_still_one_item() -> None:
    page = _long_page(WRA_FULL, TRAY_FULL).replace("기존 HTML 사이트를 분석해 새 HTML을 생성하는 파이프라인입니다.", "HTML 생성기입니다.")

    assert _item_findings(page) == []


def test_a_long_member_present_in_its_own_block_is_not_reported_as_misplaced() -> None:
    assert not any("missing under" in finding for finding in find_dropped_brief_facts(_long_page(WRA_FULL, TRAY_FULL), LONG_BRIEF))


def test_a_two_clause_english_sentence_reworded_is_not_split() -> None:
    brief = "## 프로젝트\n- Built a real-time dashboard for monitoring factory sensors, reducing the average incident response time by forty percent\n"
    page = "<html><body><p>A live monitoring dashboard for factory sensors that cut incident response by 40%</p></body></html>"

    assert find_dropped_brief_facts(page, brief) == []


def test_a_two_clause_korean_phrase_reworded_is_not_split() -> None:
    brief = "## 프로젝트\n- 사용자의 질문을 분석하는 자연어 처리 모듈, 관련 문서를 빠르게 찾아주는 벡터 검색 엔진\n"
    page = "<html><body><p>질문을 이해하는 NLP 모듈과 문서를 찾는 벡터 검색</p></body></html>"

    assert find_dropped_brief_facts(page, brief) == []
