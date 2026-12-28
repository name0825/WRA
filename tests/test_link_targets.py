import pytest

from wra.validator.link_targets import find_dead_links, find_mislabeled_links, find_nested_links

BRIEF = """# Portfolio

## 프로젝트

### DMW

* 저장소: https://github.com/name0825/dmw

### WRA

* 저장소: https://github.com/name0825/WRA

## 연락처

* GitHub: https://github.com/name0825
"""


def test_profile_label_on_a_repository_url() -> None:
    findings = find_mislabeled_links('<a href="https://github.com/name0825/dmw">GitHub 프로필 방문</a>')

    assert len(findings) == 1
    assert "repository URL" in findings[0]


def test_repository_label_on_a_profile_url() -> None:
    findings = find_mislabeled_links('<a href="https://github.com/name0825/">GitHub 저장소 보기</a>')

    assert len(findings) == 1
    assert "profile URL" in findings[0]


def test_matching_labels_and_destinations_pass() -> None:
    html = '<a href="https://github.com/name0825">GitHub profile</a><a href="https://github.com/name0825/dmw/tree/main">Repository</a>'

    assert find_mislabeled_links(html) == []


def test_query_does_not_count_as_a_path_segment() -> None:
    assert find_mislabeled_links('<a href="https://github.com/name0825?tab=stars">프로필</a>') == []


def test_repositories_tab_counts_as_a_repository_url() -> None:
    assert find_mislabeled_links('<a href="https://github.com/name0825?tab=repositories">저장소</a>') == []
    assert len(find_mislabeled_links('<a href="https://github.com/name0825?tab=repositories">프로필</a>')) == 1


def test_orgs_and_sponsors_paths_are_skipped() -> None:
    html = '<a href="https://github.com/orgs/acme/people">프로필</a><a href="https://github.com/sponsors/name0825">저장소</a>'

    assert find_mislabeled_links(html) == []


def test_finding_shows_visible_text_once() -> None:
    findings = find_mislabeled_links('<a href="https://github.com/name0825" aria-label="GitHub 저장소 보기">GitHub 저장소 보기</a>')

    assert findings[0].count("GitHub 저장소 보기") == 1


def test_heading_inside_the_link_names_the_card() -> None:
    html = (
        '<h3>DMW</h3><a href="https://github.com/name0825/dmw">저장소</a>'
        '<a href="https://github.com/name0825/WRA"><h3>WRA</h3></a>'
    )

    assert find_mislabeled_links(html, BRIEF) == []


def test_footer_link_is_not_judged_under_the_last_project_heading() -> None:
    html = '<h3>DMW</h3><a href="https://github.com/name0825/dmw">저장소</a><footer><a href="https://github.com/name0825/WRA">저장소</a></footer>'

    assert find_mislabeled_links(html, BRIEF) == []


def _meta_first_cards(dmw: str, wra: str) -> str:
    return (
        f'<main><article><div class="meta"><a href="{dmw}">저장소</a></div><div><h3>DMW</h3><p>설명</p></div></article>'
        f'<article><div class="meta"><a href="{wra}">저장소</a></div><div><h3>WRA</h3><p>설명</p></div></article></main>'
    )


def test_link_before_its_cards_heading_belongs_to_that_card() -> None:
    html = _meta_first_cards("https://github.com/name0825/dmw", "https://github.com/name0825/WRA")

    assert find_mislabeled_links(html, BRIEF) == []


def test_swapped_links_before_the_cards_heading_name_the_right_card() -> None:
    html = _meta_first_cards("https://github.com/name0825/WRA", "https://github.com/name0825/dmw")

    findings = find_mislabeled_links(html, BRIEF)

    assert len(findings) == 2
    assert 'under "DMW"' in findings[0] and 'for "WRA"' in findings[0]
    assert 'under "WRA"' in findings[1] and 'for "DMW"' in findings[1]


def test_flat_layout_keeps_the_preceding_heading() -> None:
    right = '<h3>DMW</h3><p>x</p><a href="https://github.com/name0825/dmw">저장소</a><h3>WRA</h3><p>x</p><a href="https://github.com/name0825/WRA">저장소</a>'
    swapped = '<h3>DMW</h3><p>x</p><a href="https://github.com/name0825/WRA">저장소</a><h3>WRA</h3><p>x</p><a href="https://github.com/name0825/dmw">저장소</a>'

    assert find_mislabeled_links(right, BRIEF) == []
    assert len(find_mislabeled_links(swapped, BRIEF)) == 2


def test_container_holding_several_projects_falls_back_to_the_preceding_heading() -> None:
    html = '<section><h3>DMW</h3><div><a href="https://github.com/name0825/WRA">저장소</a></div><h3>WRA</h3></section>'

    findings = find_mislabeled_links(html, BRIEF)

    assert len(findings) == 1
    assert 'under "DMW"' in findings[0]


def test_other_hosts_neutral_labels_and_fragments_pass() -> None:
    html = (
        '<a href="https://example.com/a/b">프로필</a>'
        '<a href="https://github.com/name0825/dmw">GitHub</a>'
        '<a href="#">저장소</a>'
        '<a href="https://github.com/name0825/dmw">Report</a>'
    )

    assert find_mislabeled_links(html) == []


def test_project_link_under_another_projects_heading() -> None:
    html = '<h3>DMW</h3><a href="https://github.com/name0825/WRA">저장소 보기</a>'

    findings = find_mislabeled_links(html, BRIEF)

    assert len(findings) == 1
    assert 'under "DMW"' in findings[0]


def test_project_links_under_their_own_headings_pass() -> None:
    html = (
        '<h3>DMW</h3><a href="https://github.com/name0825/dmw">저장소 보기</a>'
        '<h3>WRA</h3><a href="https://github.com/name0825/WRA">저장소 보기</a>'
        '<h2>연락처</h2><a href="https://github.com/name0825">GitHub</a>'
    )

    assert find_mislabeled_links(html, BRIEF) == []


def test_dead_links_that_name_a_destination_are_flagged() -> None:
    for href in ('href="#"', 'href=""', 'href="javascript:void(0)"', 'href=" JavaScript:;"'):
        assert len(find_dead_links(f'<a {href}>GitHub 저장소 보기</a>')) == 1
    assert len(find_dead_links('<a href="#">https://github.com/name0825/dmw</a>')) == 1
    assert len(find_dead_links('<a href="#" aria-label="이메일 보내기">아이콘</a>')) == 1
    assert len(find_dead_links('<a href="#" data-wra-field="저장소">열기</a>')) == 1
    assert len(find_dead_links('<a href="#">me@example.com</a>')) == 1


def test_dead_link_message_names_the_label_and_the_href() -> None:
    assert find_dead_links('<a href="#">GitHub 저장소 보기</a>') == ['dead link: "GitHub 저장소 보기" has href="#" and goes nowhere']


def test_home_logo_and_in_page_links_are_not_dead_links() -> None:
    html = (
        '<a href="#" aria-label="홈">MinJae Park</a><a href="#top">맨 위로</a><a href="#projects">GitHub</a>'
        '<a name="top">GitHub</a><a href="https://github.com/name0825">GitHub</a><a href="#">다음</a>'
    )

    assert find_dead_links(html) == []


def test_nested_links_are_reported_once_per_inner_link() -> None:
    html = '<a href="#"><h3>DMW</h3><a href="https://github.com/name0825/dmw">보기</a></a><a href="/x">x</a>'

    assert find_nested_links(html) == ['link nested inside another link: <a href="https://github.com/name0825/dmw"> inside <a href="#">']
    assert find_nested_links('<a href="/a">a</a><a href="/b">b</a>') == []
    assert find_nested_links("</a></a><a href='/a'>a</a>") == []


def test_nested_links_do_not_change_the_mislabeled_findings() -> None:
    html = '<a href="#">GitHub<a href="https://github.com/name0825/dmw">GitHub 프로필</a></a>'

    assert len(find_mislabeled_links(html)) == 1
    assert len(find_dead_links(html)) == 1


def test_an_unclosed_link_makes_one_nested_finding_not_one_per_later_link() -> None:
    html = '<a href="#">x<p><a href="https://github.com/u/r">r</a></p><a href="https://github.com/u/s">s</a><a href="/t">t</a>'

    assert find_nested_links(html) == ['link nested inside another link: <a href="https://github.com/u/r"> inside <a href="#">']
    assert find_nested_links('</a><a href="/a">a</a></a><a href="/b">b</a>') == []


def test_interactive_anchors_are_not_dead_links() -> None:
    for attributes in ('onclick="open()"', 'role="button"', 'aria-controls="menu"', 'aria-expanded="false"', 'data-bs-toggle="collapse"', 'data-toggle="tab"'):
        assert find_dead_links(f'<a href="#" {attributes}>GitHub 저장소 보기</a>') == []


def test_copy_buttons_are_not_dead_links() -> None:
    assert find_dead_links('<a href="#" data-wra-field="email">이메일 복사</a>') == []
    assert find_dead_links('<a href="#">Copy email</a>') == []
    assert len(find_dead_links('<a href="#">Copyright email</a>')) == 1


def test_site_menu_and_sitemap_are_not_destination_words() -> None:
    for label in ("사이트 메뉴", "사이트맵", "웹사이트 메뉴", "Sitemap", "Site menu", "Website map"):
        assert find_dead_links(f'<a href="#">{label}</a>') == []
    assert len(find_dead_links('<a href="#">웹사이트 방문</a>')) == 1
    assert len(find_dead_links('<a href="#">Website</a>')) == 1


def test_policy_and_project_labels_with_no_target_are_flagged() -> None:
    footer = '<footer><a href="#">Privacy</a><a href="#">Terms</a><a href="#">개인정보처리방침</a><a href="#">이용약관</a></footer>'
    assert find_dead_links(footer) == [
        'dead link: "Privacy" has href="#" and goes nowhere; remove it unless the brief gives its URL',
        'dead link: "Terms" has href="#" and goes nowhere; remove it unless the brief gives its URL',
        'dead link: "개인정보처리방침" has href="#" and goes nowhere; remove it unless the brief gives its URL',
        'dead link: "이용약관" has href="#" and goes nowhere; remove it unless the brief gives its URL',
    ]
    assert find_dead_links('<a href="#">DMW 프로젝트 보기 →</a>') == ['dead link: "DMW 프로젝트 보기 →" has href="#" and goes nowhere']


def test_people_neutral_and_targeted_labels_are_not_policy_or_project_links() -> None:
    for label in ("박민재", "MinJae Park", "<MJ/>", "맨 위로", "Back to top", "홈", "Privacy settings"):
        assert find_dead_links(f'<a href="#">{label}</a>') == []
    assert find_dead_links('<a href="#privacy">Privacy</a>') == []
    assert find_dead_links('<a href="#" role="button">Privacy</a>') == []
    assert find_dead_links('<a href="#">개인정보 복사</a>') == []


def test_policy_link_whose_id_a_script_opens_is_not_a_dead_link() -> None:
    for script in ('open("terms")', "open('#terms')"):
        assert find_dead_links(f'<a id="terms" href="#">Terms</a><script>{script}</script>') == []


def test_policy_and_project_links_wired_by_a_script_or_framework_are_not_dead_links() -> None:
    cases = [
        '<a href="#" class="open-modal" data-project="dmw">프로젝트 보기</a><script>document.querySelectorAll(".open-modal")</script>',
        '<a href="#" data-modal="terms">이용약관</a><script>document.querySelectorAll("[data-modal]")</script>',
        '<a href="#" data-modal="terms">이용약관</a><script>el.dataset.modal</script>',
        '<a href="#" aria-haspopup="dialog">Privacy</a>',
        '<a href="#" @click.prevent="open = true">Privacy</a>',
        '<a id="terms" href="#">Terms</a><script>document.querySelector(`#terms`)</script>',
    ]
    for html in cases:
        assert find_dead_links(html) == []


def test_a_script_naming_other_classes_or_selectors_does_not_wire_a_project_link() -> None:
    assert find_dead_links('<a href="#" class="btn">프로젝트 보기</a><script>document.querySelectorAll(".btn-primary")</script>') == ['dead link: "프로젝트 보기" has href="#" and goes nowhere']
    assert find_dead_links('<a href="#" class="btn">프로젝트 보기</a><script>document.querySelectorAll(\'a[href^="#"]\')</script>') == ['dead link: "프로젝트 보기" has href="#" and goes nowhere']


def test_policy_and_project_links_inside_a_wired_ancestor_are_not_dead_links() -> None:
    cases = [
        '<div class="card"><a href="#">프로젝트 보기</a></div><script>document.querySelectorAll(".card a")</script>',
        '<section id="projects"><div class="card"><a href="#">프로젝트 보기</a></div></section><script>document.querySelectorAll("#projects .card > a")</script>',
        '<div class="card"><a href="#">프로젝트 보기</a></div><script>document.querySelectorAll(\'.card a[href="#"]\')</script>',
        '<div class="card"><a href="#">Privacy</a></div><script>document.querySelectorAll(".card").forEach(c => c.addEventListener("click", open))</script>',
        '<div id="projects"><a href="#">프로젝트 보기</a></div><script>document.querySelector("#projects").onclick = open</script>',
    ]
    for html in cases:
        assert find_dead_links(html) == []


def test_ancestors_that_are_not_wired_or_not_matched_do_not_hide_a_dead_link() -> None:
    assert find_dead_links('<div class="card"><a href="#">프로젝트 보기</a></div><script>document.querySelectorAll(".card-title a")</script>') == ['dead link: "프로젝트 보기" has href="#" and goes nowhere']
    assert find_dead_links('<div class="card"><a href="#">프로젝트 보기</a></div><script>document.querySelectorAll(".card").forEach(c => c.classList.add("in"))</script>') == ['dead link: "프로젝트 보기" has href="#" and goes nowhere']
    assert find_dead_links('<img class="card" src="a.png"><a href="#">Privacy</a><script>document.querySelectorAll(".card").forEach(c => c.addEventListener("click", open))</script>') == ['dead link: "Privacy" has href="#" and goes nowhere; remove it unless the brief gives its URL']
    assert len(find_dead_links('</span><div class="card"><p><a href="#">Privacy</a></div>')) == 1


def test_swap_repository_words_names_the_profile():
    from wra.validator.link_targets import swap_repository_words
    assert swap_repository_words("GitHub 저장소 확인하기") == "GitHub 프로필 확인하기"
    assert swap_repository_words("GitHub 레포지토리 보기") == "GitHub 프로필 보기"
    assert swap_repository_words(" 레포 보기 → ") == " 프로필 보기 → "
    assert swap_repository_words("깃허브 리포지토리") == "깃허브 프로필"
    assert swap_repository_words("저장소") == "프로필"
    assert swap_repository_words("View repository") == "View profile"
    assert swap_repository_words("Visit my GitHub Repo") == "Visit my GitHub Profile"
    assert swap_repository_words("Open the repo →") == "Open the profile →"
    assert swap_repository_words("GitHub repos") == "GitHub profile"
    for label in ("GitHub 레포트", "Open-source code", "Foo 저장소 보기", "DMW 저장소 보기", "소스 코드 보기", "저장소를 보세요", "Source Code", "프로젝트 보기", "reposition", "View repository docs", "GitHub 저장소 보기 및 이슈"):
        assert swap_repository_words(label) == label
    assert swap_repository_words("저장소 보기", require_host=True) == "저장소 보기"
    assert swap_repository_words("View my repository", require_host=True) == "View my repository"
    assert swap_repository_words("GitHub 저장소 보기", require_host=True) == "GitHub 프로필 보기"


def test_account_repositories_url_is_recognised():
    from wra.validator.link_targets import is_account_repositories_url
    assert is_account_repositories_url("https://github.com/name0825?tab=repositories")
    assert not is_account_repositories_url("https://github.com/name0825")
    assert not is_account_repositories_url("https://github.com/name0825/dmw?tab=repositories")
    assert not is_account_repositories_url("https://example.com/name0825?tab=repositories")


def test_a_card_whose_heading_names_no_brief_item_does_not_borrow_a_wider_heading() -> None:
    html = (
        '<main><section><article><h3>DMW</h3><a href="https://github.com/name0825/dmw">저장소</a></article>'
        '<article><h3>웹 리디자이너</h3><a href="https://github.com/name0825/WRA">저장소</a></article></section></main>'
    )

    assert find_mislabeled_links(html, BRIEF) == []


def test_a_section_with_its_own_heading_does_not_borrow_a_wider_projects_heading() -> None:
    html = (
        '<div id="app"><section><h3>DMW</h3><a href="https://github.com/name0825/dmw">저장소</a></section>'
        '<section><h2>연락처</h2><a href="https://github.com/name0825/WRA">저장소</a></section></div>'
    )

    assert find_mislabeled_links(html, BRIEF) == []


def test_flat_cards_under_one_section_keep_the_preceding_heading_when_a_heading_names_no_item() -> None:
    for other in ("<h3>웹 리디자이너</h3>", "<h4>링크</h4>"):
        html = (
            '<section><h2>프로젝트</h2><h3>DMW</h3><a href="https://github.com/name0825/dmw">저장소</a>'
            f'{other}<a href="https://github.com/name0825/WRA">저장소</a></section>'
        )

        assert find_mislabeled_links(html, BRIEF) == []


@pytest.mark.parametrize("href", ["mailto:#admin@morirt.xyz", "tel:#010-4353-7498", "MAILTO: #admin@morirt.xyz ", " tel:# +82 (10) 4353-7498", "mailto:#admin@morirt.xyz?subject=hi", "mailto:", "mailto:#", "tel:", "tel:#"])
def test_a_contact_href_that_cannot_work_is_reported(href: str) -> None:
    assert find_dead_links(f'<a href="{href}"><svg></svg></a>') == [f'dead link: "data-wra-field" has href="{href.strip()}" and goes nowhere']


@pytest.mark.parametrize("href", ["mailto:admin@morirt.xyz", "tel:010-4353-7498", "tel:#31#01012345678", "tel:*123#", "tel:#123", "mailto:?subject=hello", "mailto:#team", "tel:#01012345678;ext=2", "mailto:{{email}}"])
def test_a_working_contact_href_is_not_reported(href: str) -> None:
    assert find_dead_links(f'<a href="{href}">Phone</a>') == []


def test_a_broken_contact_address_is_reported_on_a_copy_link_and_an_interactive_link() -> None:
    html = '<a href="mailto:#a@b.co">복사</a><a href="tel:#010-4353-7498" onclick="go()">call</a>'
    assert len(find_dead_links(html)) == 2


def test_an_empty_contact_href_filled_by_a_script_is_left_alone() -> None:
    assert find_dead_links('<a href="mailto:" onclick="go()">mail</a>') == []
