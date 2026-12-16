from wra.validator.link_targets import find_mislabeled_links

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
