import pytest

from wra.core.models import BriefRecord, BusinessInfo, FeatureModel, RecordSection
from wra.generator.link_repair import repair_dead_links, repair_profile_labels
from wra.validator.link_targets import find_dead_links, find_mislabeled_links

PROFILE = "https://github.com/name0825"
DMW = "https://github.com/name0825/dmw"
WRA = "https://github.com/name0825/WRA"
SITE = "https://morirt.xyz"


def _features(**kwargs) -> FeatureModel:
    records = [
        RecordSection(id="section4", heading="DMW", records=[BriefRecord(id="section4.3", fields={"저장소": DMW})]),
        RecordSection(id="section5", heading="WRA", records=[BriefRecord(id="section5.3", fields={"저장소": WRA})]),
        RecordSection(id="section9", heading="연락처", records=[BriefRecord(id="section9.0", fields={"이메일": "admin@morirt.xyz"}), BriefRecord(id="section9.2", fields={"GitHub": PROFILE}), BriefRecord(id="section9.3", fields={"웹사이트": SITE})]),
    ]
    return FeatureModel(records=records, business=BusinessInfo(email=["admin@morirt.xyz"], contact=[f"GitHub: {PROFILE}"]), **kwargs)


def _hrefs(html: str) -> list[str]:
    import re
    return re.findall(r'href="([^"]*)"', html)


def test_text_url_fills_the_href() -> None:
    html = f'<a href="#" class="c">GitHub {PROFILE}</a>'
    fixed, notes = repair_dead_links(html, _features())
    assert fixed == f'<a href="{PROFILE}" class="c">GitHub {PROFILE}</a>'
    assert len(notes) == 1


def test_text_email_becomes_mailto() -> None:
    fixed, _ = repair_dead_links('<a href="">이메일 admin@morirt.xyz</a>', _features())
    assert fixed == '<a href="mailto:admin@morirt.xyz">이메일 admin@morirt.xyz</a>'


def test_a_text_url_the_brief_never_gave_is_left_dead() -> None:
    html = '<a href="#" data-wra-field="GitHub">https://example.com/x</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_two_known_urls_in_the_text_are_left_dead() -> None:
    html = f'<a href="#">{DMW} {WRA}</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_record_and_field_give_the_target() -> None:
    html = '<h3>Anything</h3><a href="#" data-wra-record="section5.3" data-wra-field="저장소">보기</a>'
    fixed, _ = repair_dead_links(html, _features())
    assert _hrefs(fixed) == [WRA]


def test_a_record_that_lacks_the_field_gets_no_other_record_url() -> None:
    html = '<a href="#" data-wra-record="section9.0" data-wra-field="저장소">저장소 보기</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_label_naming_one_section_gives_its_url() -> None:
    fixed, _ = repair_dead_links('<a href="#">DMW 저장소 보기</a><a href="#">Token Monitor 저장소 보기</a>', _features())
    assert _hrefs(fixed) == [DMW, "#"]


def test_label_naming_two_sections_is_left_dead() -> None:
    html = '<a href="#">DMW와 WRA 저장소 보기</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_label_naming_a_section_with_several_targets_is_left_dead() -> None:
    html = '<a href="#">연락처 저장소 보기</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_a_field_with_one_value_everywhere_gives_it() -> None:
    fixed, _ = repair_dead_links('<a href="#" data-wra-field="웹사이트"><span>웹사이트</span></a>', _features())
    assert _hrefs(fixed) == [SITE]


def test_a_field_with_several_values_needs_the_heading() -> None:
    html = '<h3>WRA</h3><a href="#" data-wra-field="저장소">GitHub</a><h3>DMW</h3><a href="#" data-wra-field="저장소">GitHub</a><h3>기타</h3><a href="#" data-wra-field="저장소">GitHub</a>'
    fixed, _ = repair_dead_links(html, _features())
    assert _hrefs(fixed) == [WRA, DMW, "#"]


def test_a_landmark_resets_the_heading() -> None:
    html = '<h3>DMW</h3><footer><a href="#" data-wra-field="저장소">GitHub</a></footer>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_profile_label_with_one_profile_url() -> None:
    fixed, _ = repair_dead_links('<a href="javascript:void(0)">GitHub 프로필 방문하기</a>', _features())
    assert _hrefs(fixed) == [PROFILE]


def test_profile_label_with_two_profile_urls_is_left_dead() -> None:
    features = _features()
    features.business.contact.append("GitHub: https://github.com/other")
    html = '<a href="#">GitHub 프로필 방문하기</a>'
    assert repair_dead_links(html, features) == (html, [])


def test_email_label_with_one_email_gives_the_mailto() -> None:
    fixed, notes = repair_dead_links('<a href="#" class="btn btn-secondary">이메일로 연락하기</a>', _features())
    assert fixed == '<a href="mailto:admin@morirt.xyz" class="btn btn-secondary">이메일로 연락하기</a>'
    assert len(notes) == 1


def test_english_email_label_gives_the_mailto() -> None:
    fixed, _ = repair_dead_links('<a href="#">Send E-mail</a>', _features())
    assert _hrefs(fixed) == ["mailto:admin@morirt.xyz"]


def test_email_label_with_two_emails_is_left_dead() -> None:
    features = _features()
    features.business.email.append("other@morirt.xyz")
    html = '<a href="#">이메일로 연락하기</a>'
    assert repair_dead_links(html, features) == (html, [])


def test_email_copy_button_is_left_dead() -> None:
    html = '<a href="#">이메일 복사</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_label_naming_github_and_email_is_left_dead() -> None:
    html = '<a href="#">GitHub 또는 이메일</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_label_with_mail_inside_another_word_is_left_dead() -> None:
    html = '<a href="#">우메일 보기</a><a href="#">Mailing list</a>'
    assert repair_dead_links(html, _features()) == (html, [])


@pytest.mark.parametrize("label", ["View Mail Client", "이메일로 로그인", "이메일 구독하기", "이메일 템플릿 보기", "Email newsletter", "이메일 문서"])
def test_email_label_that_is_not_a_contact_action_is_left_dead(label) -> None:
    html = f'<a href="#">{label}</a>'
    assert repair_dead_links(html, _features()) == (html, [])


@pytest.mark.parametrize("label", ["이메일", "이메일 보내기", "이메일 문의하기", "메일로 문의해 주세요", "Email me", "Contact via email →"])
def test_email_contact_labels_give_the_mailto(label) -> None:
    fixed, _ = repair_dead_links(f'<a href="#">{label}</a>', _features())
    assert _hrefs(fixed) == ["mailto:admin@morirt.xyz"]


def test_bare_label_without_a_rule_is_left_dead() -> None:
    html = '<a href="#">GitHub</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_a_page_without_records_is_not_touched() -> None:
    html = f'<a href="#">GitHub {PROFILE}</a>'
    assert repair_dead_links(html, FeatureModel(business=BusinessInfo(email=["admin@morirt.xyz"]))) == (html, [])
    assert repair_profile_labels('<a href="https://github.com/name0825">GitHub 저장소</a>', FeatureModel()) == ('<a href="https://github.com/name0825">GitHub 저장소</a>', [])


def test_interactive_copy_and_plain_anchors_are_skipped() -> None:
    html = f'<a href="#" onclick="x()">GitHub {PROFILE}</a><a href="#" aria-controls="m">메뉴 {PROFILE}</a><a href="#">이메일 복사 admin@morirt.xyz</a><a href="#top">맨 위로</a><a href="#">홈</a><a>GitHub {PROFILE}</a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_an_anchor_holding_another_anchor_is_skipped() -> None:
    html = f'<a href="#">DMW 저장소 보기<a href="{DMW}">{DMW}</a></a>'
    assert repair_dead_links(html, _features()) == (html, [])


def test_script_style_template_and_comments_are_ignored() -> None:
    html = f'<script>var a = \'<a href="#">GitHub {PROFILE}</a>\';</script><style>/* <a href="#">x</a> */</style><template><a href="#">GitHub {PROFILE}</a></template><!-- <a href="#">GitHub {PROFILE}</a> -->'
    assert repair_dead_links(html, _features()) == (html, [])


def test_only_the_href_value_changes() -> None:
    html = f'<A\n  CLASS=\'x\'  href = \'#\'  x-note="a>b" target=_blank>GitHub {PROFILE}</A>'
    fixed, _ = repair_dead_links(html, _features())
    assert fixed == html.replace("'#'", f"'{PROFILE}'", 1)


def test_an_unquoted_href_gets_quotes() -> None:
    fixed, _ = repair_dead_links(f"<a href=# class=x>GitHub {PROFILE}</a>", _features())
    assert fixed == f'<a href="{PROFILE}" class=x>GitHub {PROFILE}</a>'


def test_a_target_with_an_ampersand_is_escaped() -> None:
    features = FeatureModel(records=[RecordSection(id="s", heading="Link", records=[BriefRecord(id="s.0", fields={"주소": "https://example.com/?a=1&b=2"})])])
    fixed, _ = repair_dead_links('<a href="#" data-wra-field="주소">주소</a>', features)
    assert fixed == '<a href="https://example.com/?a=1&amp;b=2" data-wra-field="주소">주소</a>'


def test_repaired_page_has_no_dead_link_findings() -> None:
    html = f'<h3>연락처</h3><a href="#">DMW 저장소 보기</a><a href="#" data-wra-field="웹사이트">웹사이트</a><a href="#">GitHub 프로필 방문하기</a>'
    fixed, _ = repair_dead_links(html, _features())
    assert find_dead_links(html) and find_dead_links(fixed) == []
    assert _hrefs(fixed) == [DMW, SITE, PROFILE]


def test_profile_label_is_swapped_in_text_and_attributes() -> None:
    html = f'<a href="{PROFILE}" aria-label="GitHub 저장소 열기" title="저장소"><i class="x"></i> GitHub <b>저장소</b> 확인하기</a>'
    fixed, notes = repair_profile_labels(html, _features())
    assert fixed == f'<a href="{PROFILE}" aria-label="GitHub 프로필 열기" title="프로필"><i class="x"></i> GitHub <b>프로필</b> 확인하기</a>'
    assert len(notes) == 1


def test_profile_label_swap_fixes_the_floor_finding() -> None:
    html = f'<a href="{PROFILE}">GitHub 저장소 보기</a>'
    fixed, _ = repair_profile_labels(html, _features())
    assert find_mislabeled_links(html) and find_mislabeled_links(fixed) == []


def test_a_label_saying_more_than_the_repository_call_is_left_alone() -> None:
    for label in ("저장소를 확인하세요", "GitHub 레포트", "Open-source code", "Foo 저장소 보기", "소스 코드 보기", "GitHub 저장소 소개 보기"):
        html = f'<a href="{PROFILE}">{label}</a>'
        assert repair_profile_labels(html, _features()) == (html, [])


def test_a_bare_repository_label_is_swapped_even_beside_a_github_record_section() -> None:
    features = _features()
    features.records.append(RecordSection(id="s10", heading="GitHub", records=[BriefRecord(id="s10.0", fields={"주소": PROFILE})]))
    fixed, _ = repair_profile_labels(f'<a href="{PROFILE}">GitHub 레포지토리 보기 →</a>', features)
    assert fixed == f'<a href="{PROFILE}">GitHub 프로필 보기 →</a>'


def test_a_label_split_over_elements_is_swapped_only_when_every_word_is_in_one_node() -> None:
    html = f'<a href="{PROFILE}"><b>GitHub</b> <i>저장소</i> 보기</a><a href="{PROFILE}">View <b>my repo</b></a>'
    fixed, _ = repair_profile_labels(html, _features())
    assert fixed == f'<a href="{PROFILE}"><b>GitHub</b> <i>프로필</i> 보기</a><a href="{PROFILE}">View <b>my repo</b></a>'


def test_anchors_with_foreign_data_attributes_or_another_role_are_skipped() -> None:
    html = f'<a href="#" data-aos="fade" data-wra-field="웹사이트">웹사이트</a><a href="#" role="button" data-wra-field="웹사이트">웹사이트</a><a href="#" role="tab" data-wra-field="웹사이트">웹사이트</a><a href="{PROFILE}" data-toggle-x="1">GitHub 저장소 보기</a><a href="{PROFILE}" role="menuitem">GitHub 저장소 보기</a>'
    assert repair_dead_links(html, _features()) == (html, [])
    assert repair_profile_labels(html, _features()) == (html, [])
    fixed, _ = repair_dead_links('<a href="#" role="link" data-wra-field="웹사이트" data-wra-x="1">웹사이트</a>', _features())
    assert _hrefs(fixed) == [SITE]


def test_a_repository_url_by_field_needs_its_section_to_be_named() -> None:
    features = FeatureModel(records=[RecordSection(id="s4", heading="DMW", records=[BriefRecord(id="s4.3", fields={"저장소": DMW})]), RecordSection(id="s9", heading="연락처", records=[BriefRecord(id="s9.2", fields={"GitHub": PROFILE})])])
    unnamed = '<h2>프로젝트</h2><a href="#" data-wra-field="저장소">GitHub</a>'
    assert repair_dead_links(unnamed, features) == (unnamed, [])
    fixed, _ = repair_dead_links('<h2>DMW</h2><a href="#" data-wra-field="저장소">GitHub</a>', features)
    assert _hrefs(fixed) == [DMW]


def test_a_field_url_is_not_written_when_the_label_or_heading_names_another_section() -> None:
    features = FeatureModel(records=[RecordSection(id="s4", heading="DMW", records=[BriefRecord(id="s4.3", fields={"저장소": DMW})]), RecordSection(id="s5", heading="WRA", records=[BriefRecord(id="s5.0", fields={"설명": "파이프라인"})]), RecordSection(id="s9", heading="연락처", records=[BriefRecord(id="s9.3", fields={"웹사이트": SITE})])])
    for html in ('<h2>WRA</h2><a href="#" data-wra-field="저장소">GitHub</a>', '<h2>DMW</h2><a href="#" data-wra-field="저장소">WRA 저장소 보기</a>', '<h2>DMW</h2><a href="#" data-wra-field="웹사이트">웹사이트</a>', '<h2>연락처</h2><a href="#" data-wra-field="저장소">GitHub</a>'):
        assert repair_dead_links(html, features) == (html, [])
    fixed, _ = repair_dead_links('<h2>연락처</h2><a href="#" data-wra-field="웹사이트">웹사이트</a>', features)
    assert _hrefs(fixed) == [SITE]


def test_a_label_promising_another_kind_never_gets_a_repository_url() -> None:
    for label in ("DMW 데모 보기", "DMW 블로그", "DMW 문서", "DMW demo", "DMW 웹사이트", "DMW email"):
        html = f'<a href="#" data-wra-field="저장소">{label}</a>'
        assert repair_dead_links(html, _features()) == (html, [])
    for label in ("DMW 프로젝트 보기", "DMW 저장소 보기", "GitHub에서 DMW 프로젝트 보기"):
        fixed, _ = repair_dead_links(f'<a href="#" data-wra-field="저장소">{label}</a>', _features())
        assert _hrefs(fixed) == [DMW]


def test_a_label_naming_a_project_is_left_alone() -> None:
    html = f'<a href="{PROFILE}">DMW 저장소 보기</a>'
    assert repair_profile_labels(html, _features()) == (html, [])


def test_the_opposite_direction_is_left_alone() -> None:
    html = f'<a href="{DMW}">GitHub 프로필 보기</a>'
    assert repair_profile_labels(html, _features()) == (html, [])


def test_a_repository_label_on_a_repository_url_is_left_alone() -> None:
    html = f'<a href="https://github.com/name0825?tab=repositories">GitHub 저장소 보기</a><a href="{DMW}">저장소</a>'
    assert repair_profile_labels(html, _features()) == (html, [])


def test_a_label_with_both_words_is_left_alone() -> None:
    html = f'<a href="{PROFILE}">프로필 저장소</a>'
    assert repair_profile_labels(html, _features()) == (html, [])


def test_markup_inside_the_anchor_survives_the_swap() -> None:
    html = f'<a href="{PROFILE}"><svg><path d="M0 0"/></svg><span class="저장소">repository</span><script>var s = "저장소";</script></a>'
    fixed, _ = repair_profile_labels(html, _features())
    assert fixed == f'<a href="{PROFILE}"><svg><path d="M0 0"/></svg><span class="저장소">profile</span><script>var s = "저장소";</script></a>'


def test_a_heading_gives_no_url_to_a_label_naming_something_else() -> None:
    for label in ("Foo 저장소 보기", "WRA 저장소", "Foo"):
        html = f'<h3>DMW</h3><a href="#" data-wra-field="저장소">{label}</a>'
        assert DMW not in _hrefs(repair_dead_links(html, _features())[0])
    single = FeatureModel(records=[RecordSection(id="s4", heading="DMW", records=[BriefRecord(id="s4.3", fields={"저장소": DMW})])])
    html = '<h3>DMW</h3><a href="#" data-wra-field="저장소">Foo 저장소 보기</a>'
    assert repair_dead_links(html, single) == (html, [])
    fixed, _ = repair_dead_links('<h3>DMW</h3><a href="#" data-wra-field="저장소">GitHub에서 프로젝트 보기</a>', _features())
    assert _hrefs(fixed) == [DMW]


def test_a_repository_label_gets_no_demo_url() -> None:
    features = FeatureModel(records=[RecordSection(id="s4", heading="Baz", records=[BriefRecord(id="s4.1", fields={"데모": "https://baz.app"})])])
    html = '<a href="#">Baz 저장소 보기</a>'
    assert repair_dead_links(html, features) == (html, [])
    fixed, _ = repair_dead_links('<a href="#">Baz 데모 보기</a>', features)
    assert _hrefs(fixed) == ["https://baz.app"]


def test_a_profile_link_meant_for_a_project_keeps_its_floor_finding() -> None:
    for html in (
        f'<a href="{PROFILE}" aria-label="DMW 저장소 보기">저장소 보기</a>',
        f'<h3>DMW</h3><a href="{PROFILE}">저장소 보기</a>',
        f'<a href="{PROFILE}" aria-label="GitHub 저장소 (새 창)">GitHub 저장소 보기</a>',
    ):
        assert repair_profile_labels(html, _features()) == (html, [])
        assert find_mislabeled_links(html)


def test_projects_listed_as_bullets_under_one_heading_are_told_apart() -> None:
    features = FeatureModel(records=[
        RecordSection(id="s1", heading="프로젝트", records=[BriefRecord(id="s1.0", fields={"DMW": DMW}), BriefRecord(id="s1.1", fields={"Foo": "비공개 프로젝트"})]),
        RecordSection(id="s2", heading="연락처", records=[BriefRecord(id="s2.0", fields={"GitHub": PROFILE})]),
    ])
    dead = '<h3>Foo</h3><a href="#">Foo 프로젝트 저장소 보기</a>'
    assert repair_dead_links(dead, features) == (dead, [])
    mislinked = f'<h3>DMW</h3><a href="{PROFILE}">저장소 보기</a>'
    assert repair_profile_labels(mislinked, features) == (mislinked, [])
    fixed, _ = repair_profile_labels(f'<h1>박민재</h1><a href="{PROFILE}">GitHub 저장소 보기</a>', features)
    assert fixed == f'<h1>박민재</h1><a href="{PROFILE}">GitHub 프로필 보기</a>'
