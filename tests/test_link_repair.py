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
    html = '<a href="#">블로그</a>'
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


def _link_only_features() -> FeatureModel:
    base = _features()
    return FeatureModel(link_records=base.records, business=base.business)


def test_link_records_stay_out_of_every_dump_and_survive_a_copy() -> None:
    features = _link_only_features()
    assert features.records == []
    assert "link_records" not in features.model_dump()
    assert "link_records" not in features.model_dump_json()
    assert "DMW" not in features.model_dump_json()
    assert features.model_copy(deep=True).link_records == features.link_records


def test_a_site_with_link_records_only_still_gets_its_dead_links_repaired() -> None:
    features = _link_only_features()
    html = f'<a href="#">GitHub: {PROFILE}</a><a href="#">DMW 저장소 방문</a><a href="{PROFILE}">GitHub 저장소 보기</a>'
    fixed, notes = repair_dead_links(html, features)
    assert _hrefs(fixed) == [PROFILE, DMW, PROFILE]
    assert len(notes) == 2
    swapped, labels = repair_profile_labels(f'<a href="{PROFILE}">GitHub 저장소 보기</a>', features)
    assert swapped == f'<a href="{PROFILE}">GitHub 프로필 보기</a>' and labels


@pytest.mark.parametrize("html, target", [
    ('<h1>박민재</h1><a href="#">GitHub 방문하기</a>', PROFILE),
    ('<h1>박민재</h1><a href="#" aria-label="GitHub 방문하기">GitHub 방문하기</a>', PROFILE),
    ('<h2>프로젝트</h2><h3>DMW</h3><footer><a href="#">GitHub</a></footer>', PROFILE),
    ('<footer><a href="#">Github →</a></footer>', PROFILE),
    ('<footer><a href="#">My GitHub</a></footer>', PROFILE),
    ('<footer><a href="#">Website</a></footer>', SITE),
    ('<footer><a href="#">웹사이트 방문하기</a></footer>', SITE),
])
def test_a_bare_code_host_or_website_label_gets_the_one_matching_target(html, target) -> None:
    for features in (_features(), _link_only_features()):
        fixed, notes = repair_dead_links(html, features)
        assert _hrefs(fixed) == [target] and notes


@pytest.mark.parametrize("html", [
    '<h3>DMW</h3><a href="#">GitHub</a>',
    '<h2>프로젝트</h2><h3>WRA</h3><a href="#">GitHub 방문하기</a>',
    '<h3>DMW</h3><h4>기술 스택</h4><a href="#">GitHub 방문하기</a>',
    '<h3>DMW</h3><h4>기술 스택</h4><a href="#">Website</a>',
    '<footer><a href="#">GitHub 저장소</a></footer>',
    '<footer><a href="#">GitHub 프로젝트 보기</a></footer>',
    '<footer><a href="#">웹사이트 메뉴</a></footer>',
    '<footer><a href="#">사이트 방문하기</a></footer>',
    '<footer><a href="#">GitHub GitLab</a></footer>',
    '<footer><a href="#" data-wra-record="nowhere">GitHub 방문하기</a></footer>',
])
def test_a_bare_label_is_left_dead_where_the_target_would_be_wrong_or_unclear(html) -> None:
    assert repair_dead_links(html, _features()) == (html, [])


def test_two_profiles_on_one_host_leave_a_bare_label_dead() -> None:
    features = _features()
    features.records[2].records.append(BriefRecord(id="section9.4", fields={"Other": "https://github.com/someone-else"}))
    html = '<footer><a href="#">GitHub 방문하기</a></footer>'
    assert repair_dead_links(html, features) == (html, [])


def test_two_websites_leave_a_bare_website_label_dead() -> None:
    features = _features()
    features.records[2].records.append(BriefRecord(id="section9.4", fields={"홈페이지": "https://example.com"}))
    html = '<footer><a href="#">Website</a></footer>'
    assert repair_dead_links(html, features) == (html, [])


def test_a_code_host_url_is_never_a_website_target() -> None:
    features = FeatureModel(records=[RecordSection(id="s", heading="연락처", records=[BriefRecord(id="s.0", fields={"웹사이트": PROFILE})])])
    html = '<footer><a href="#">Website</a></footer>'
    assert repair_dead_links(html, features) == (html, [])


def _flat_features() -> FeatureModel:
    records = [
        RecordSection(id="section2", heading="프로젝트", records=[BriefRecord(id="section2.0", fields={"DMW": DMW})]),
        RecordSection(id="section3", heading="연락처", records=[BriefRecord(id="section3.0", fields={"GitHub": PROFILE}), BriefRecord(id="section3.1", fields={"웹사이트": SITE})]),
    ]
    return FeatureModel(records=records, business=BusinessInfo(contact=[f"GitHub: {PROFILE}"]))


@pytest.mark.parametrize("html", [
    '<h2>프로젝트</h2><article><div>DMW</div><a href="#">GitHub 보기</a></article>',
    '<h2>프로젝트</h2><article><strong>DMW</strong><a href="#">웹사이트 방문</a></article>',
    '<article><h3>DMW</h3><footer><a href="#">GitHub</a></footer></article>',
    '<h1>DMW</h1><h2>주요 기능</h2><a href="#">GitHub</a>',
    '<h2>연락처</h2><div><strong>DMW</strong><a href="#">GitHub</a></div>',
    '<h2>연락처</h2><article><a href="#">GitHub</a></article>',
    '<div class="card"><h3>DMW</h3><footer><a href="#">GitHub</a></footer></div>',
])
def test_a_bare_label_outside_a_safe_place_is_left_dead(html) -> None:
    for features in (_features(), _flat_features()):
        assert repair_dead_links(html, features) == (html, [])


def test_a_bare_label_under_a_project_heading_of_a_flat_brief_is_left_dead() -> None:
    html = '<h2>Projects</h2><h3>DMW</h3><a href="#">GitHub</a>'
    assert repair_dead_links(html, _flat_features()) == (html, [])


@pytest.mark.parametrize("html, target", [
    ('<h1>박민재</h1><p>개발자</p><a href="#">GitHub 방문하기</a><h2>프로젝트</h2>', PROFILE),
    ('<h2>프로젝트</h2><section><h3>DMW</h3></section><footer><a href="#">GitHub</a></footer>', PROFILE),
    ('<div class="page"><section><h2>프로젝트</h2><h3>DMW</h3></section><footer><a href="#">Website</a></footer></div>', SITE),
    ('<nav><ul><li><a href="#">GitHub</a></li></ul></nav><h2>프로젝트</h2>', PROFILE),
    ('<h2>프로젝트</h2><h3>DMW</h3><h2>연락처</h2><div><a href="#">GitHub 방문하기</a></div>', PROFILE),
    ('<h2>프로젝트</h2><footer><img src="i.svg" alt=""><a href="#">GitHub</a></footer>', PROFILE),
    ('<div class="page"><h1>박민재</h1><div class="card"><h2>DMW</h2></div><footer><a href="#">GitHub</a></footer></div>', PROFILE),
    ('<div class="page"><h1>프로젝트</h1><section><h2>DMW</h2></section><footer><a href="#">Website</a></footer></div>', SITE),
    ('<h2>프로젝트</h2><h3>DMW</h3><h2>Contact</h2><ul><li><a href="#">웹사이트 방문</a></li></ul>', SITE),
])
def test_a_bare_label_in_a_safe_place_is_repaired(html, target) -> None:
    for features in (_features(), _flat_features()):
        fixed, notes = repair_dead_links(html, features)
        assert _hrefs(fixed) == [target] and notes


_G = '<a href="#">GitHub</a>'


@pytest.mark.parametrize("html", [
    f'<h2>프로젝트</h2><div class="card"><div>DMW</div><footer>{_G}</footer></div>',
    f'<h2>프로젝트</h2><section><strong>DMW</strong><footer>{_G}</footer></section>',
    f'<h2>프로젝트</h2><div class="card"><div>DMW</div><header><span>DMW</span>{_G}</header></div>',
    f'<div class="card"><div class="body"><h3>DMW</h3></div><footer>{_G}</footer></div>',
    f'<header><div><h1>DMW</h1></div><div>{_G}</div></header>',
    f'<h1>박민재</h1><div class="card">{_G}<h3>DMW</h3></div>',
    f'<h2>연락처</h2><div class="card">{_G}<h3>DMW</h3></div>',
    f'<div class="card"><img alt="DMW"><footer>{_G}</footer></div>',
    f'<h2>프로젝트</h2><footer><span>DMW</span>{_G}</footer>',
    f'<header><h1>박민재</h1><h2>x</h2><span>DMW</span>{_G}</header>',
    f'<main><h1>프로젝트</h1><div class="card"><div class="body"><h2>DMW</h2><p>설명</p></div><footer>{_G}</footer></div></main>',
    f'<div class="card">{_G}<h2>DMW</h2></div>',
    f'<div class="card"><img alt=""><h2>DMW</h2>{_G}</div>',
])
def test_a_bare_label_inside_a_project_card_is_left_dead(html) -> None:
    for features in (_features(), _flat_features()):
        assert repair_dead_links(html, features) == (html, [])


_CARD = '<div class="card"><div class="body"><h3>{name}</h3><p>설명</p></div><div class="side"><h4>Key Features</h4><ul><li>기능</li></ul><div>{link}</div></div></div>'


@pytest.mark.parametrize("link", [
    '<a href="#" data-wra-field="저장소">Repository</a>',
    '<a href="#">저장소 방문하기</a>',
    '<a href="#">저장소 확인</a>',
    '<a href="" data-wra-field="저장소">GitHub Repository</a>',
])
def test_a_generic_repository_label_in_a_project_card_gets_that_projects_repository(link) -> None:
    html = '<h2>프로젝트</h2>' + _CARD.format(name="DMW", link=link) + _CARD.format(name="WRA", link=link)
    fixed, notes = repair_dead_links(html, _features())
    assert _hrefs(fixed) == [DMW, WRA] and len(notes) == 2


def test_a_project_heading_directly_above_its_link_owns_it() -> None:
    html = '<h2>프로젝트</h2><section><h3>WRA</h3><p>설명</p><a href="#">저장소 확인</a></section>'
    assert _hrefs(repair_dead_links(html, _features())[0]) == [WRA]


@pytest.mark.parametrize("html", [
    '<section><h3>DMW</h3><p>설명</p><h3>WRA</h3><p>설명</p><a href="#">Repository</a></section>',
    '<div class="card"><h3>DMW와 WRA</h3><a href="#">Repository</a></div>',
    '<h2>프로젝트</h2><footer><a href="#">Repository</a></footer>',
    '<div class="card"><h3>DMW</h3><a href="#" data-wra-field="GitHub">Repository</a></div>',
    '<div class="card"><h3>DMW</h3><a href="#">웹사이트 방문하기</a></div>',
    '<div class="card"><h3>Foo</h3><a href="#">Repository</a></div>',
])
def test_a_generic_repository_label_with_no_single_owning_project_is_left_dead(html) -> None:
    assert repair_dead_links(html, _features()) == (html, [])


def test_a_project_with_two_repositories_leaves_the_label_dead() -> None:
    features = FeatureModel(records=[RecordSection(id="s4", heading="DMW", records=[BriefRecord(id="s4.3", fields={"서버 저장소": DMW, "클라이언트 저장소": WRA})])])
    html = '<div class="card"><h3>DMW</h3><a href="#">Repository</a></div>'
    assert repair_dead_links(html, features) == (html, [])


def test_a_project_name_is_found_in_a_label_with_other_words_around_it() -> None:
    single = FeatureModel(records=[RecordSection(id="s4", heading="DMW", records=[BriefRecord(id="s4.3", fields={"저장소": DMW})])])
    fixed, _ = repair_dead_links('<a href="#" data-wra-field="저장소">GitHub Repository DMW GitHub 저장소 보기</a>', single)
    assert _hrefs(fixed) == [DMW]
    html = '<a href="#" data-wra-field="저장소">GitHub Repository ADMWX 저장소 보기</a>'
    assert repair_dead_links(html, single) == (html, [])


@pytest.mark.parametrize("label", ["Token Monitor 저장소", "Token-Monitor 저장소", "TokenMonitor 저장소"])
def test_a_project_name_matches_whatever_spacing_the_label_uses(label) -> None:
    single = FeatureModel(records=[RecordSection(id="s6", heading="Token Monitor", records=[BriefRecord(id="s6.3", fields={"저장소": "https://github.com/name0825/Token-Monitor"})])])
    fixed, _ = repair_dead_links(f'<a href="#" data-wra-field="저장소">{label}</a>', single)
    assert _hrefs(fixed) == ["https://github.com/name0825/Token-Monitor"]


_GRID = '<h2>프로젝트</h2><div class="grid">{cards}</div>'
_LINK = '<a href="#">저장소 보기</a>'
_KNOWN = f'<div class="card"><h3>DMW</h3><p>설명</p>{_LINK}</div>'


def _one_project() -> FeatureModel:
    return FeatureModel(records=[RecordSection(id="s4", heading="DMW", records=[BriefRecord(id="s4.3", fields={"저장소": DMW})])])


@pytest.mark.parametrize("unknown", ["Vault", "토큰 모니터"])
@pytest.mark.parametrize("known_first", [True, False])
def test_an_unknown_project_card_does_not_borrow_the_only_known_projects_repository(unknown, known_first) -> None:
    other = f'<div class="card"><h3>{unknown}</h3><p>설명</p>{_LINK}</div>'
    html = _GRID.format(cards=_KNOWN + other if known_first else other + _KNOWN)
    assert _hrefs(repair_dead_links(html, _one_project())[0]) == ([DMW, "#"] if known_first else ["#", DMW])


@pytest.mark.parametrize("known_first", [True, False])
def test_an_unknown_card_with_its_link_before_its_heading_does_not_borrow_it(known_first) -> None:
    other = f'<div class="card">{_LINK}<h3>Vault</h3></div>'
    html = _GRID.format(cards=_KNOWN + other if known_first else other + _KNOWN)
    hrefs = _hrefs(repair_dead_links(html, _one_project())[0])
    assert sorted(hrefs) == ["#", DMW]
    assert hrefs.index(DMW) == (0 if known_first else 1)


def test_a_known_card_with_its_link_before_its_heading_keeps_its_repository() -> None:
    html = _GRID.format(cards=f'<div class="card">{_LINK}<h3>DMW</h3></div><div class="card"><a href="#">저장소 보기</a><h3>Vault</h3></div>')
    assert _hrefs(repair_dead_links(html, _one_project())[0]) == [DMW, "#"]


@pytest.mark.parametrize("in_brief", [True, False])
@pytest.mark.parametrize("field", ["", ' data-wra-field="저장소"'])
def test_a_longer_project_name_in_a_heading_does_not_borrow_the_shorter_ones_repository(in_brief, field) -> None:
    features = _one_project()
    if in_brief:
        features.records.append(RecordSection(id="s5", heading="DMW Web", records=[BriefRecord(id="s5.0", fields={"설명": "웹 화면"})]))
    html = f'<article><h3>DMW Web</h3><a href="#"{field}>저장소 보기</a></article>'
    assert repair_dead_links(html, features) == (html, [])


@pytest.mark.parametrize("heading", ["DMW 로컬 네트워크 장치 관리", "DMW: LAN manager", "DMW - Local"])
def test_a_heading_describing_the_project_still_names_it(heading) -> None:
    assert _hrefs(repair_dead_links(f'<article><h3>{heading}</h3>{_LINK}</article>', _one_project())[0]) == [DMW]


def test_card_subheadings_do_not_block_the_repair() -> None:
    html = _GRID.format(cards='<div class="card"><h3>DMW</h3><h4>Key Features</h4><ul><li>기능</li></ul><h4>기술 스택</h4><div>' + _LINK + '</div></div>')
    assert _hrefs(repair_dead_links(html, _one_project())[0]) == [DMW]


def test_a_single_project_section_below_a_page_heading_keeps_its_repository() -> None:
    html = f'<section><h2>프로젝트</h2><h3>DMW</h3><p>설명</p>{_LINK}</section>'
    assert _hrefs(repair_dead_links(html, _one_project())[0]) == [DMW]


@pytest.mark.parametrize("label", ["DMW-Web 저장소", "DMW Web 저장소", "DMW-Web 저장소 보기"])
def test_a_label_naming_a_longer_project_is_not_taken_as_the_known_one(label) -> None:
    html = f'<a href="#">{label}</a>'
    assert repair_dead_links(html, _one_project()) == (html, [])


@pytest.mark.parametrize("html", [
    '<a href="#" data-wra-field="저장소">DMW-Web 저장소</a>',
    '<div class="card"><h3>DMW-Web</h3><a href="#" data-wra-field="저장소">저장소 보기</a></div>',
    '<h3>DMW-Web</h3><a href="#">웹사이트</a>',
    '<h2>DMW-Web</h2><a href="#">Website</a>',
])
def test_a_hyphenated_longer_name_is_not_taken_as_the_known_project(html) -> None:
    features = _features()
    features.records[0].records[0].fields["웹사이트"] = SITE
    assert repair_dead_links(html, features) == (html, [])


@pytest.mark.parametrize("html", [
    '<a href="#" data-wra-field="저장소" aria-label="DMW GitHub 저장소 보기">GitHub Repository</a>',
    '<a href="#">DMW 저장소 방문</a>',
])
def test_a_label_naming_the_project_with_generic_words_still_resolves(html) -> None:
    assert _hrefs(repair_dead_links(html, _one_project())[0]) == [DMW]


@pytest.mark.parametrize("href,fixed_href", [("mailto:#admin@morirt.xyz", "mailto:admin@morirt.xyz"), ("tel:#010-4353-7498", "tel:010-4353-7498"), ("mailto: # admin@morirt.xyz?subject=a&amp;body=b", "mailto:admin@morirt.xyz?subject=a&amp;body=b")])
def test_a_hash_before_a_contact_address_is_dropped(href: str, fixed_href: str) -> None:
    html = f'<a href="{href}" data-track="x"><span>연락</span></a>'
    fixed, notes = repair_dead_links(html, _features())
    assert fixed == f'<a href="{fixed_href}" data-track="x"><span>연락</span></a>'
    assert len(notes) == 1
    assert find_dead_links(fixed) == []


@pytest.mark.parametrize("href", ["mailto:", "mailto:#", "MailTo:# "])
def test_an_empty_mailto_takes_the_one_known_email(href: str) -> None:
    fixed, _ = repair_dead_links(f'<a href="{href}">이메일</a>', _features())
    assert fixed == '<a href="mailto:admin@morirt.xyz">이메일</a>'


@pytest.mark.parametrize("html", ['<a href="tel:">이메일</a>', '<a href="tel:#31#01012345678">전화</a>', '<a href="mailto:?subject=x">이메일</a>'])
def test_other_contact_hrefs_are_left_alone(html: str) -> None:
    assert repair_dead_links(html, _features()) == (html, [])
