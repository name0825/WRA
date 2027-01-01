import logging
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_brief_records import BRIEF
from test_hill_climbing import _config, _evaluation, _FloorGenerator, _NoteDesigner, _ScriptedEvaluator

from wra.core.brief import parse_brief_records
from wra.core.iteration import IterationEngine
from wra.core.models import BriefRecord, FeatureModel, FrameworkConfig, RecordSection
from wra.core.preparation import PreparedPage
from wra.generator.generator import HTMLGenerator
from wra.generator.record_sync import sync_brief_records
from wra.refiner.refiner import HTMLRefiner
from wra.validator.brief_facts import find_dropped_brief_facts, locate_brief_facts
from wra.validator.html import HTMLValidationResult
from wra.validator.link_targets import find_dead_links, find_mislabeled_links
from wra.validator.tokens import extract_visible_text

ROOT = Path(__file__).resolve().parent.parent
SKELETON = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"></head><body><header>h</header><main><h1>X</h1></main><footer>f</footer></body></html>"


def _records(tmp_path: Path, text: str = BRIEF) -> list[RecordSection]:
    path = tmp_path / "brief.yaml"
    path.write_text(text, encoding="utf-8")
    return parse_brief_records([SimpleNamespace(kind="brief", relative="brief.yaml", path=path)])


def _awards(*dated: tuple[str, str], heading: str = "Awards") -> list[RecordSection]:
    records = [BriefRecord(id=f"awards.{index}", fields={"date": date, "title": title}) for index, (date, title) in enumerate(dated)]
    return [RecordSection(id="awards", heading=heading, records=records)]


def _page(body: str) -> str:
    return f"<!DOCTYPE html><html><head><meta charset=\"UTF-8\"></head><body><main>{body}</main><footer>f</footer></body></html>"


@pytest.mark.parametrize("freedom", ["low", "high", "madmax"])
def test_an_empty_main_gets_every_brief_fact_and_the_sync_is_idempotent(tmp_path: Path, freedom: str) -> None:
    records = _records(tmp_path)
    page, repairs = sync_brief_records(SKELETON, records, freedom)

    assert repairs
    assert find_dropped_brief_facts(page, BRIEF, limit=1000) == []
    assert page.index("<section") > page.index("<main>") and page.index("</section>") < page.index("<footer>")
    again, second = sync_brief_records(page, records, freedom)
    assert again == page and second == []


def test_no_records_leaves_the_page_untouched() -> None:
    assert sync_brief_records(SKELETON, [], "low") == (SKELETON, [])


def test_a_tagged_date_is_overwritten_verbatim() -> None:
    page = _page('<ul><li data-wra-record="awards.0"><time data-wra-field="date">2021. 11.</time><span data-wra-field="title">동상</span></li></ul>')
    fixed, repairs = sync_brief_records(page, _awards(("2021.11", "동상")), "madmax")

    assert '<time data-wra-field="date">2021.11</time>' in fixed
    assert repairs == ["tagged: overwrote awards.0.date"]
    assert sync_brief_records(fixed, _awards(("2021.11", "동상")), "madmax")[0] == fixed


class _Balance(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.ok = True

    def handle_starttag(self, tag, attrs):
        if tag not in {"br", "img", "meta", "hr", "input", "link"}:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.ok = False


def _balanced(html: str) -> bool:
    parser = _Balance()
    parser.feed(html)
    return parser.ok and not parser.stack


def test_a_tagged_field_with_child_markup_keeps_its_link_and_the_sync_is_idempotent() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://github.com/a/foo"})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="title"><a href="https://github.com/a/foo">Foo (team)</a></h3></article>')
    fixed, _ = sync_brief_records(page, records, "low")

    assert "https://github.com/a/foo" in fixed
    assert "Foo service" in fixed
    assert _balanced(fixed)
    assert sync_brief_records(fixed, records, "low") == (fixed, [])


def test_nested_tagged_fields_do_not_overlap_and_lose_nothing() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "org": "ACM Inc"})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="title">Foo app <span data-wra-field="org">ACM Inc</span></h3></article>')
    fixed, _ = sync_brief_records(page, records, "low")

    assert "Foo service" in fixed
    assert '<span data-wra-field="org">ACM Inc</span>' in fixed
    assert _balanced(fixed)
    assert sync_brief_records(fixed, records, "low") == (fixed, [])


def test_a_missing_field_is_appended_inside_its_record() -> None:
    page = _page('<ul><li data-wra-record="awards.0"><span data-wra-field="title">동상</span></li><li>other</li></ul>')
    fixed, _ = sync_brief_records(page, _awards(("2022.12", "동상")), "high")

    assert '<span data-wra-field="title">동상</span><span data-wra-field="date">2022.12</span></li><li>other</li>' in fixed


def test_a_missing_list_item_joins_the_tagged_list_in_its_style() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"name": "WRA", "stack": ["Python", "Flask"]})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="name">WRA</h3><ul data-wra-field="stack"><li class="tag">Python</li></ul></article>')
    fixed, _ = sync_brief_records(page, records, "low")

    assert '<li class="tag">Python</li><li class="tag">Flask</li></ul>' in fixed


def test_a_missing_item_beside_an_inline_tagged_field_becomes_a_sibling_element() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"stack": ["Node.js", "TS", "PHP", "Python"]})])]
    page = _page('<article data-wra-record="p.0"><span class="tech" data-wra-field="stack">Node.js</span></article>')
    fixed, _ = sync_brief_records(page, records, "low")

    assert '<article data-wra-record="p.0"><span class="tech" data-wra-field="stack">Node.js</span> <span class="tech" data-wra-field="stack">TS</span> <span class="tech" data-wra-field="stack">PHP</span> <span class="tech" data-wra-field="stack">Python</span></article>' in fixed
    assert "Node.jsTS" not in extract_visible_text(fixed)
    again, second = sync_brief_records(fixed, records, "low")
    assert again == fixed and second == []


def test_a_missing_item_beside_a_tagged_span_in_a_list_item_clones_the_list_item() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"stack": ["Node.js", "TS", "PHP", "Python"]})])]
    page = _page('<ul data-wra-record="p.0"><li><span data-wra-field="stack">Node.js</span></li></ul>')
    fixed, _ = sync_brief_records(page, records, "low")

    assert '<ul data-wra-record="p.0"><li><span data-wra-field="stack">Node.js</span></li><li><span data-wra-field="stack">TS</span></li><li><span data-wra-field="stack">PHP</span></li><li><span data-wra-field="stack">Python</span></li></ul>' in fixed
    again, second = sync_brief_records(fixed, records, "low")
    assert again == fixed and second == []


def test_a_missing_item_beside_a_field_of_an_untagged_record_list_item_stays_inside_the_record() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"name": "WRA Project", "stack": ["Node.js", "TS"]})])]
    page = _page('<ul><li><h3 data-wra-field="name">WRA Project</h3> <span data-wra-field="stack">Node.js</span></li></ul>')
    fixed, _ = sync_brief_records(page, records, "low")

    assert fixed.count(">TS<") == 1
    again, second = sync_brief_records(fixed, records, "low")
    assert again == fixed and second == []


def test_a_lost_record_is_cloned_from_its_tagged_sibling() -> None:
    page = _page('<div class="tl"><div class="row" data-wra-record="awards.0"><b class="d" data-wra-field="date">2022.12</b><i data-wra-field="title">A상</i></div></div>')
    fixed, repairs = sync_brief_records(page, _awards(("2022.12", "A상"), ("2021.11", "B상")), "high")

    assert '</div><div class="row" data-wra-record="awards.1"><b class="d" data-wra-field="date">2021.11</b><i data-wra-field="title">B상</i></div></div>' in fixed
    assert repairs == ["fallback: injected record awards.1"]


def test_an_untagged_section_is_found_by_its_heading() -> None:
    page = _page('<section class="x"><h2>Awards</h2><p>intro</p></section><section><h2>Other</h2></section>')
    fixed, _ = sync_brief_records(page, _awards(("2022.12", "A상")), "high")

    section = fixed[fixed.index('<section class="x">'):fixed.index("</section>")]
    assert "A상" in section and "2022.12" in section and fixed.count("<section") == 2


def test_a_lost_section_is_created_inside_main_before_the_footer() -> None:
    fixed, repairs = sync_brief_records(_page("<h1>X</h1><footer>in main</footer>"), _awards(("2022.12", "A상")), "high")

    assert fixed.index("<h2>Awards</h2>") < fixed.index("<footer>in main</footer>")
    assert fixed.index("<h2>Awards</h2>") > fixed.index("<main>")
    assert repairs == ["fallback: created section awards for record awards.0"]


def test_an_untagged_record_gets_its_missing_date_inside_its_own_element_and_is_tagged() -> None:
    page = _page("<ul><li>A상</li><li>B상 입상</li></ul>")
    fixed, repairs = sync_brief_records(page, _awards(("2022.12", "A상")), "madmax")

    assert '<li data-wra-record="awards.0">A상<span data-wra-field="date">2022.12</span></li>' in fixed
    assert repairs == ["fallback: appended awards.0.date"]
    assert sync_brief_records(fixed, _awards(("2022.12", "A상")), "madmax")[0] == fixed


def test_an_untagged_record_that_is_complete_is_left_byte_identical() -> None:
    page = _page("<ul><li>2022년 12월 A상</li></ul>")
    assert sync_brief_records(page, _awards(("2022.12", "A상")), "madmax") == (page, [])


def test_duplicate_record_ids_keep_the_first_and_all_content() -> None:
    page = _page('<p data-wra-record="awards.0">2022.12 A상</p><p data-wra-record="awards.0">2022.12 A상 again</p>')
    fixed, repairs = sync_brief_records(page, _awards(("2022.12", "A상")), "high")

    assert fixed.count("data-wra-record") == 1
    assert "A상 again" in fixed
    assert repairs == ["tagged: dropped duplicate record id awards.0"]


def test_prose_is_verbatim_at_low_and_token_checked_above_it() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"name": "WRA", "summary": "로컬 모델로 디자인을 만든다"})])]
    reworded = _page('<article data-wra-record="p.0"><h3 data-wra-field="name">WRA</h3><p data-wra-field="summary">디자인을 자동으로 생성</p></article>')

    kept, _ = sync_brief_records(reworded, records, "madmax")
    assert kept == reworded
    low, _ = sync_brief_records(reworded, records, "low")
    assert "로컬 모델로 디자인을 만든다" in low

    lost = _page('<article data-wra-record="p.0"><h3 data-wra-field="name">WRA</h3></article>')
    restored, _ = sync_brief_records(lost, records, "madmax")
    assert '<p data-wra-field="summary">로컬 모델로 디자인을 만든다</p>' in restored


def test_a_korean_sentence_field_paraphrased_above_low_is_not_injected() -> None:
    records = [RecordSection(id="intro", heading="소개", records=[BriefRecord(id="intro.0", fields={"현재": "영남대학교 정보통신공학과에 재학 중인 백엔드 개발자입니다."})])]
    page = _page("<section><h1>영남대학교 정보통신공학과 재학 중</h1></section>")

    assert sync_brief_records(page, records, "madmax") == (page, [])
    assert "백엔드 개발자입니다." in sync_brief_records(page, records, "low")[0]


@pytest.mark.parametrize("value", ["010-1234-5678", "student@ynu.ac.kr", "영남대학교 정보통신공학과", "홍길동", "1,000", "https://example.com/a,b"])
def test_short_facts_are_not_mistaken_for_prose(value: str) -> None:
    records = [RecordSection(id="c", heading="Contact", records=[BriefRecord(id="c.0", fields={"title": "Contact", "value": value})])]
    fixed, _ = sync_brief_records(_page("<ul><li>Contact</li></ul>"), records, "madmax")

    assert value in fixed


def test_a_comma_list_rendered_as_separate_items_is_not_injected() -> None:
    records = [RecordSection(id="skills", heading="Skills", records=[BriefRecord(id="skills.0", fields={"title": "백엔드", "items": "Node.js, PHP, Python"})])]
    page = _page("<ul><li>백엔드<ul><li>Node.js</li><li>PHP</li><li>Python</li></ul></li></ul>")

    assert sync_brief_records(page, records, "madmax") == (page, [])
    partial = _page("<ul><li>백엔드<ul><li>Node.js</li><li>PHP</li></ul></li></ul>")
    completed = sync_brief_records(partial, records, "madmax")[0]
    assert completed.replace(' data-wra-record="skills.0"', "") == page


def test_a_lost_section_is_skipped_on_a_full_page_above_medium_and_created_below() -> None:
    page = _page("<h1>X</h1><p>" + "본문 " * 200 + "</p>")
    for freedom in ("high", "ultra", "madmax"):
        assert sync_brief_records(page, _awards(("2022.12", "A상")), freedom) == (page, ["skipped: no section for record awards.0"])
    for freedom in ("low", "medium"):
        fixed, repairs = sync_brief_records(page, _awards(("2022.12", "A상")), freedom)
        assert "<h2>Awards</h2>" in fixed and repairs == ["fallback: created section awards for record awards.0"]


@pytest.mark.parametrize(
    "value",
    [
        "Samsung Electronics Co., Ltd.",
        "Ph.D. in C.S.",
        "Deep Learning for Natural Language Processing",
        "Senior Software Engineer at Kakao Corp.",
        "토론토 온타리오 캐나다",
    ],
)
@pytest.mark.parametrize("key", ["extra", "title"])
def test_a_title_like_fact_missing_from_the_page_is_still_injected_above_low(key: str, value: str) -> None:
    records = [RecordSection(id="p", heading="Papers", records=[BriefRecord(id="p.0", fields={key: value})])]
    fixed, _ = sync_brief_records(_page("<ul><li>Other</li></ul>"), records, "madmax")

    assert value in fixed


def test_a_title_key_is_never_prose_even_when_the_value_reads_like_a_sentence() -> None:
    value = "저는 백엔드 개발을 하는 개발자입니다."
    records = [RecordSection(id="p", heading="P", records=[BriefRecord(id="p.0", fields={"title": value})])]
    fixed, _ = sync_brief_records(_page("<ul><li>Other</li></ul>"), records, "madmax")

    assert value in fixed


def test_a_slash_value_is_not_present_when_its_pieces_only_appear_inside_other_words() -> None:
    records = [RecordSection(id="n", heading="N", records=[BriefRecord(id="n.0", fields={"title": "Net", "value": "TCP/IP"})])]
    page = _page("<ul><li>Net</li></ul><p>tcp stack</p><p>ship</p>")

    assert "TCP/IP" in sync_brief_records(page, records, "madmax")[0]


def test_short_list_items_need_a_word_boundary_on_the_page() -> None:
    records = [RecordSection(id="s", heading="S", records=[BriefRecord(id="s.0", fields={"title": "Lang", "items": "C, Go"})])]
    cached = _page("<ul><li>Lang<ul><li>cache</li><li>gopher</li></ul></li></ul>")
    exact = _page("<ul><li>Lang<ul><li>C</li><li>Go</li></ul></li></ul>")

    assert "C, Go" in sync_brief_records(cached, records, "madmax")[0]
    assert sync_brief_records(exact, records, "madmax") == (exact, [])


def test_a_short_part_does_not_match_inside_a_longer_word_or_symbol_word() -> None:
    records = [RecordSection(id="s", heading="S", records=[BriefRecord(id="s.0", fields={"title": "Lang", "items": "C, 자바"})])]
    longer = _page("<ul><li>Lang<ul><li>자바스크립트</li><li>C++</li></ul></li></ul>")

    assert "C, 자바" in sync_brief_records(longer, records, "madmax")[0]


def test_a_short_korean_part_followed_by_a_particle_still_matches() -> None:
    records = [RecordSection(id="s", heading="S", records=[BriefRecord(id="s.0", fields={"title": "Lang", "items": "C, 부산"})])]
    page = _page("<ul><li>Lang<p>C로 개발</p><p>부산에서 근무</p></li></ul>")

    assert sync_brief_records(page, records, "madmax") == (page, [])


def test_a_short_ascii_part_followed_by_hangul_matches_but_not_inside_a_symbol_word() -> None:
    records = [RecordSection(id="s", heading="S", records=[BriefRecord(id="s.0", fields={"title": "Lang", "items": "R, JS"})])]
    page = _page("<ul><li>Lang<p>R언어 활용</p><p>JS만 사용</p></li></ul>")
    assert sync_brief_records(page, records, "madmax") == (page, [])

    only_c = [RecordSection(id="s", heading="S", records=[BriefRecord(id="s.0", fields={"title": "Lang", "items": "C, JS"})])]
    plus = _page("<ul><li>Lang<p>C++ 개발</p><p>JS만 사용</p></li></ul>")
    assert "C, JS" in sync_brief_records(plus, only_c, "madmax")[0]


def test_a_short_korean_part_matches_with_the_common_particles_and_normalized_whitespace() -> None:
    records = [RecordSection(id="s", heading="S", records=[BriefRecord(id="s.0", fields={"title": "Place", "items": "대구, 서 울"})])]
    page = _page("<ul><li>Place<p>대구까지 이동</p><p>서   울부터 시작</p></li></ul>")

    assert sync_brief_records(page, records, "madmax") == (page, [])


def test_a_jyo_ending_sentence_is_prose() -> None:
    value = "데이터 처리 속도를 개선했죠"
    records = [RecordSection(id="p", heading="P", records=[BriefRecord(id="p.0", fields={"extra": value})])]
    page = _page("<ul><li>데이터</li></ul>")

    assert sync_brief_records(page, records, "madmax") == (page, [])


def test_a_title_under_a_paper_key_is_injected_when_the_page_only_paraphrases_it() -> None:
    value = "Is Attention All You Need for Vision Tasks?"
    records = [RecordSection(id="p", heading="Papers", records=[BriefRecord(id="p.0", fields={"paper": value})])]
    fixed, _ = sync_brief_records(_page("<ul><li>attention for vision</li></ul>"), records, "madmax")

    assert value in fixed


@pytest.mark.parametrize("value", ["저는 서버 개발을 정말 좋아해요.", "저는 서버 개발을 정말 좋아해요!", "저는 서버 개발을 정말 좋아합니다"])
def test_a_verb_ending_sentence_is_prose_and_a_paraphrase_is_kept(value: str) -> None:
    records = [RecordSection(id="p", heading="P", records=[BriefRecord(id="p.0", fields={"extra": value})])]
    page = _page("<ul><li>서버</li></ul>")

    assert sync_brief_records(page, records, "madmax") == (page, [])


@pytest.mark.parametrize("value", ["서버 개발에 꼭 필요", "서버 개발에서 가장 주요", "서버 개발 업무 개요", "서버 개발에 정말 중요"])
def test_a_value_ending_in_a_yo_noun_is_a_fact_and_is_injected(value: str) -> None:
    records = [RecordSection(id="p", heading="P", records=[BriefRecord(id="p.0", fields={"extra": value})])]
    fixed, _ = sync_brief_records(_page("<ul><li>서버</li></ul>"), records, "madmax")

    assert value in fixed


def test_the_section_gate_ignores_text_outside_main() -> None:
    chrome = "내비게이션 " * 200
    page = f"<!DOCTYPE html><html><body><header>{chrome}</header><nav>{chrome}</nav><main><h1>X</h1></main><footer>{chrome}</footer></body></html>"
    fixed, repairs = sync_brief_records(page, _awards(("2022.12", "A상")), "madmax")

    assert "<h2>Awards</h2>" in fixed and repairs == ["fallback: created section awards for record awards.0"]


def test_a_date_value_with_a_comma_is_present_when_the_page_carries_it() -> None:
    records = [RecordSection(id="e", heading="E", records=[BriefRecord(id="e.0", fields={"title": "YNU", "period": "2023.03 입학, 재학 중"})])]
    page = _page("<ul><li>YNU 2023.03 입학, 재학 중</li></ul>")

    assert sync_brief_records(page, records, "madmax") == (page, [])


def test_malformed_html_does_not_break_the_sync() -> None:
    page = "<html><body><main><ul><li>A상<li>B상</main>"
    fixed, _ = sync_brief_records(page, _awards(("2022.12", "A상")), "high")

    assert "2022.12" in fixed
    assert sync_brief_records(fixed, _awards(("2022.12", "A상")), "high")[0] == fixed


def _text_generator(tmp_path: Path, html: str, freedom: str = "high") -> HTMLGenerator:
    from test_generator import FakeLLMClient

    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    return HTMLGenerator(FakeLLMClient(html), "generator-model", FrameworkConfig(), prompt, content_freedom=freedom)


FULL_HEAD = '<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><style>p{color:#000}</style></head>'
LOSSY = f"<!DOCTYPE html><html lang=\"ko\">{FULL_HEAD}<body><main><h1>X</h1></main></body></html>"


def test_the_generator_restores_a_record_the_model_dropped_and_logs_it(tmp_path: Path, caplog) -> None:
    from test_generator import make_spec

    features = FeatureModel(records=_awards(("2022.12", "A상")))
    with caplog.at_level(logging.INFO, logger="wra.generator.generator"):
        html = _text_generator(tmp_path, LOSSY).generate(features, make_spec())

    assert 'data-wra-record="awards.0"' in html and "2022.12" in html and "A상" in html
    assert any("Synced brief records" in record.message for record in caplog.records)


def test_a_page_without_records_comes_out_exactly_as_before(tmp_path: Path) -> None:
    from test_generator import make_spec

    generated = _text_generator(tmp_path, LOSSY).generate(FeatureModel(), make_spec())

    assert re.sub(r'<style id="wra-theme"[^>]*>.*?</style>\n?', "", generated, flags=re.DOTALL) == LOSSY


def test_the_generator_prompt_carries_the_records_and_the_slot_rule(tmp_path: Path) -> None:
    from test_generator import make_spec

    generator = _text_generator(tmp_path, LOSSY)
    generator.generate(FeatureModel(records=_awards(("2022.12", "A상"))), make_spec())
    prompt = generator._llm_client.calls[0]["prompt"]
    assert '"records"' in prompt and "2022.12" in prompt

    generator.generate(FeatureModel(), make_spec())
    assert '"records"' not in generator._llm_client.calls[1]["prompt"]
    system = (ROOT / "prompts" / "generator" / "system.md").read_text(encoding="utf-8")
    assert "data-wra-record" in system and "data-wra-field" in system and "never drop or merge a record" in system


def test_the_refiner_restores_a_record_the_model_dropped(monkeypatch) -> None:
    from test_refiner import PAGE, PROMPT, ReplyClient, SPEC, _evaluation as refiner_evaluation

    features = FeatureModel(records=_awards(("2022.12", "A상")))
    refined = HTMLRefiner(llm_client=ReplyClient(PAGE), model="test", prompt_path=PROMPT, content_freedom="high").refine(features, PAGE, refiner_evaluation(), design_spec=SPEC)

    assert 'data-wra-record="awards.0"' in refined and "2022.12" in refined
    assert "data-wra-record" in PROMPT.read_text(encoding="utf-8")


def _gate_engine(tmp_path: Path, monkeypatch, brief: str, html: str):
    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    monkeypatch.setattr("wra.core.iteration.find_corrupted_tokens", lambda html, features, content_freedom="low": [])
    config = _config(patience=0)
    pipeline = config.pipeline.model_copy(update={
        "max_iterations": 1, "evaluation_threshold": 99.0,
        "revision": config.pipeline.revision.model_copy(update={"mode": "redesign"}),
        "output": config.pipeline.output.model_copy(update={"save_mode": "best"}),
    })
    config = config.model_copy(update={"pipeline": pipeline, "content": config.content.model_copy(update={"freedom": "high"}), "browser": config.browser.model_copy(update={"enabled": False})})
    engine = IterationEngine(config=config, designer=_NoteDesigner(), generator=_FloorGenerator([html]), evaluator=_ScriptedEvaluator([_evaluation(8.0)]))
    features = FeatureModel(records=_records(tmp_path, brief))
    page = PreparedPage(slug="index", relative="index.html", html="", features=features, run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=True, brief=brief)
    return engine.run_pages([page])


def test_the_floor_gate_syncs_the_records_before_publishing_a_page_that_still_misses_facts(tmp_path: Path, monkeypatch) -> None:
    import json

    brief = "sections:\n  - id: services\n    heading: Services\n    items:\n      - name: Alpha Zeta\n      - name: Bravo Yankee\n"
    results = _gate_engine(tmp_path, monkeypatch, brief, "<html><body><main><p>Alpha Zeta</p></main></body></html>")

    assert "Bravo Yankee" in results[0].html
    assert results[0].floor_violations == []
    assert "Bravo Yankee" in (tmp_path / "index.html").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["floor_met"] is True


def test_the_record_repair_keeps_the_menu_violation_and_reduces_the_rest(tmp_path: Path, monkeypatch) -> None:
    from wra.browser.models import BrowserEvaluationResult, MobileMenuProbe
    from wra.core.iteration import IterationResult, _PageRun, collect_floor_violations
    from wra.validator.visual import MOBILE_MENU_PREFIX

    monkeypatch.setattr("wra.core.iteration.validate_html", lambda html, features, content_freedom="low": HTMLValidationResult(valid=True))
    brief = "sections:\n  - id: services\n    heading: Services\n    items:\n      - name: Alpha Zeta\n      - name: Bravo Yankee\n"
    html = "<html><body><main><p>Alpha Zeta</p></main></body></html>"
    config = _config(patience=0)
    config = config.model_copy(update={"content": config.content.model_copy(update={"freedom": "high"})})
    engine = IterationEngine(config=config, designer=None, generator=None, evaluator=None)
    page = PreparedPage(slug="index", relative="index.html", html="", features=FeatureModel(records=_records(tmp_path, brief)),
                        run_root=tmp_path, data_dir=tmp_path / "data" / "index", is_entry=True, created=True, brief=brief)
    unopened = BrowserEvaluationResult(enabled=True, mobile_menu=MobileMenuProbe(toggle="a.nav-logo", width=390, opened=False, keyboard_opened=False, reason="links stay hidden"))
    before = collect_floor_violations(page, html, "high", unopened)
    result = IterationResult(slug="index", iteration=1, features=page.features, design_spec=None, html=html, validation=HTMLValidationResult(valid=True),
                             browser=unopened, evaluation=None, html_path=None, validation_path=None, final_path=tmp_path / "index.html", floor_violations=before)
    output_manager = SimpleNamespace(replace_best_html=lambda slug, html, violations: None)

    repaired = engine._repair_unmet_floor(_PageRun(page=page), result, output_manager)

    assert any(item.startswith(MOBILE_MENU_PREFIX) for item in repaired.floor_violations)
    assert len(repaired.floor_violations) < len(before)


def test_the_design_constraints_name_every_record_section(tmp_path: Path) -> None:
    from test_hill_climbing import _engine

    page = SimpleNamespace(features=FeatureModel(records=_awards(("2022.12", "A상"))), content_focus="", created=True, directives=None)
    constraints = _engine(_config())._build_design_constraints(1, None, page)
    assert constraints["brief_records"]["sections"] == [{"id": "awards", "heading": "Awards", "records": 1}]

    page.features = FeatureModel()
    assert "brief_records" not in _engine(_config())._build_design_constraints(1, None, page)


def test_markdown_records_fill_an_empty_main_with_every_fact_and_stay_idempotent(tmp_path: Path) -> None:
    from test_brief_records import PROFILE

    path = tmp_path / "profile.md"
    path.write_text(PROFILE, encoding="utf-8")
    records = parse_brief_records([SimpleNamespace(kind="brief", relative="profile.md", path=path)])

    page, repairs = sync_brief_records(SKELETON, records, "madmax")

    assert repairs
    assert find_dropped_brief_facts(page, PROFILE, limit=1000) == []
    again, second = sync_brief_records(page, records, "madmax")
    assert again == page and second == []


def test_a_relative_href_is_repaired_to_the_briefs_absolute_link() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://example.com/Docs"})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="title">Foo service</h3><a data-wra-field="github" href="example.com/Docs">x</a></article>')
    fixed, repairs = sync_brief_records(page, records, "low")

    assert repairs
    assert 'href="https://example.com/Docs"' in fixed
    assert 'href="example.com/Docs"' not in fixed
    assert sync_brief_records(fixed, records, "low") == (fixed, [])


def test_a_broken_relative_href_around_matching_text_is_fixed_not_duplicated() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://example.com/Docs"})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="title">Foo service</h3><p data-wra-field="github"><a href="example.com/Docs">https://example.com/Docs</a></p></article>')
    fixed, repairs = sync_brief_records(page, records, "low")

    assert repairs
    assert fixed.count("<a ") == 1
    assert 'href="https://example.com/Docs"' in fixed
    assert sync_brief_records(fixed, records, "low") == (fixed, [])


@pytest.mark.parametrize("link", ['<span>https://example.com/Docs</span>', '<a href="https://example.com/Docs?ref=a#top">x</a>', '<img src="https://example.com/Docs">'])
def test_a_link_already_present_is_not_appended_again(link: str) -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://example.com/Docs"})])]
    page = _page(f'<article data-wra-record="p.0"><h3 data-wra-field="title">Foo service</h3>{link}</article>')

    assert sync_brief_records(page, records, "low") == (page, [])


@pytest.mark.parametrize("tag", [' data-wra-record="p.0"', ""])
def test_a_broken_href_in_a_record_without_field_tags_is_fixed_in_place(tag: str) -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://example.com/Docs"})])]
    page = _page(f'<ul><li{tag}><h3>Foo service</h3><a href="example.com/Docs">Docs</a></li></ul>')
    fixed, repairs = sync_brief_records(page, records, "low")

    assert repairs
    assert fixed.count("<a ") == 1
    assert 'href="https://example.com/Docs"' in fixed
    assert sync_brief_records(fixed, records, "low") == (fixed, [])


@pytest.mark.parametrize("tagged", [False, True])
def test_two_keys_sharing_one_broken_link_fix_it_once(tagged: bool) -> None:
    fields = {"title": "Foo service", "github": "https://example.com/Docs", "url": "https://example.com/Docs"}
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields=fields)])]
    anchor = '<a data-wra-field="github" href="example.com/Docs">Docs</a>' if tagged else '<a href="example.com/Docs">Docs</a>'
    page = _page(f'<article data-wra-record="p.0"><h3>Foo service</h3>{anchor}</article>')
    fixed, repairs = sync_brief_records(page, records, "low")

    assert repairs
    assert _balanced(fixed)
    assert fixed.count("<a ") == 1
    assert fixed.count('href="https://example.com/Docs"') == 1
    assert ">Docs</a>" in fixed
    assert sync_brief_records(fixed, records, "low") == (fixed, [])


def test_a_date_the_page_shows_in_a_badge_is_not_repeated_in_the_text_field_and_the_sync_is_idempotent() -> None:
    from wra.validator.dates import date_keys

    records = [RecordSection(id="awards", heading="Awards", records=[BriefRecord(id="awards.0", fields={"date": "2021.11", "text": "동상 수상"})])]
    page = _page('<ul><li data-wra-record="awards.0"><span class="d">2021.11</span><div data-wra-field="text">2021.11: 동상 수상</div></li></ul>')

    fixed, _ = sync_brief_records(page, records, "madmax")
    assert len(date_keys(extract_visible_text(fixed))) == 1
    assert "동상 수상" in fixed
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])

    clean = _page('<ul><li data-wra-record="awards.0"><span class="d">2021.11</span><div data-wra-field="text">동상 수상</div></li></ul>')
    assert sync_brief_records(clean, records, "madmax") == (clean, [])


def test_the_rest_of_a_date_split_record_stays_verbatim_even_when_it_reads_like_a_sentence() -> None:
    sentence = "영남대학교 정보통신공학과에 재학 중인 백엔드 개발자입니다."
    reworded = _page('<ul><li data-wra-record="edu.0"><span class="d">2023.03</span><p data-wra-field="text">백엔드 개발을 공부하는 학생</p></li></ul>')

    dated = [RecordSection(id="edu", heading="학력", records=[BriefRecord(id="edu.0", fields={"date": "2023.03", "text": sentence})])]
    fixed, _ = sync_brief_records(reworded, dated, "madmax")
    assert f'<p data-wra-field="text">{sentence}</p>' in fixed

    undated = [RecordSection(id="edu", heading="학력", records=[BriefRecord(id="edu.0", fields={"text": sentence})])]
    assert sync_brief_records(reworded, undated, "madmax")[0] == reworded


def test_a_school_name_shown_only_in_the_hero_is_restored_to_its_education_record(tmp_path: Path) -> None:
    path = tmp_path / "brief.md"
    path.write_text("## 학력\n* 영남대학교 정보통신공학과: 2023.03 입학, 재학 중\n", encoding="utf-8")
    records = parse_brief_records([SimpleNamespace(kind="brief", relative="brief.md", path=path)])
    page = _page('<p>영남대학교 정보통신공학과에 재학 중입니다.</p><section><h2>학력</h2><div data-wra-record="section1.0"><p data-wra-field="text">입학, 재학 중</p><p data-wra-field="date">2023.03</p></div></section>')

    fixed, _ = sync_brief_records(page, records, "madmax")
    assert "영남대학교 정보통신공학과" in extract_visible_text(fixed.split("<h2>학력</h2>")[1])
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


@pytest.mark.parametrize("tag", ["section1", "section1.0"])
def test_a_section_tagged_with_its_own_id_is_repaired_as_its_only_record(tag: str) -> None:
    records = [RecordSection(id="section1", heading="학력", records=[BriefRecord(id="section1.0", fields={"date": "2023.03", "title": "영남대학교", "text": "입학, 재학 중"})])]
    page = _page(f'<p>영남대학교에 재학 중입니다.</p><section data-wra-record="{tag}"><h2>학력</h2><div><p data-wra-field="text">입학, 재학 중</p><p data-wra-field="date">2023.03</p></div></section>')

    fixed, _ = sync_brief_records(page, records, "madmax")
    assert "<p>영남대학교에 재학 중입니다.</p>" in fixed
    assert fixed.split("<h2>학력</h2>")[1].count("영남대학교") == 1
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


@pytest.mark.parametrize("tag", ["section7", "section7.0"])
def test_a_heading_tagged_with_the_record_or_section_id_is_not_the_entry_container(tag: str) -> None:
    records = [RecordSection(id="section7", heading="학력", records=[BriefRecord(id="section7.0", fields={"date": "2023.03", "title": "영남대학교 정보통신공학과", "text": "입학, 재학 중"})])]
    page = _page(f'<h2 data-wra-record="{tag}" data-wra-field="heading">학력</h2><div class="timeline-item" data-wra-record="{tag}"><span data-wra-field="date">2023.03</span><div data-wra-field="text"><h4 data-wra-field="title">영남대학교 정보통신공학과</h4><p>입학, 재학 중</p></div></div>')

    fixed, _ = sync_brief_records(page, records, "madmax")
    assert '<h2 data-wra-field="heading">학력</h2>' in fixed
    assert extract_visible_text(fixed.split("</h2>", 1)[1]) == extract_visible_text(page.split("</h2>", 1)[1])


def test_a_heading_tagged_alone_is_not_the_container_and_the_facts_go_outside_it() -> None:
    records = [RecordSection(id="section7", heading="학력", records=[BriefRecord(id="section7.0", fields={"date": "2023.03", "title": "영남대학교 정보통신공학과", "text": "입학, 재학 중"})])]
    page = _page('<section><h2 data-wra-record="section7" data-wra-field="heading">학력</h2></section>')

    fixed, _ = sync_brief_records(page, records, "madmax")
    assert '<h2 data-wra-field="heading">학력</h2>' in fixed
    body = extract_visible_text(fixed.split("</h2>", 1)[1])
    assert "2023.03" in body and "영남대학교 정보통신공학과" in body and "입학, 재학 중" in body
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


def test_a_section_tagged_entry_whose_title_sits_in_a_heading_gets_its_missing_fields_outside_the_heading() -> None:
    records = [RecordSection(id="section7", heading="학력", records=[BriefRecord(id="section7.0", fields={"date": "2023.03", "title": "영남대학교 정보통신공학과", "text": "입학, 재학 중"})])]
    page = _page('<section><h2>학력</h2><div data-wra-record="section7"><h4><span data-wra-field="title">영남대학교 정보통신공학과</span></h4></div></section>')

    fixed, _ = sync_brief_records(page, records, "madmax")
    assert '<h4><span data-wra-field="title">영남대학교 정보통신공학과</span></h4>' in fixed
    rest = fixed.split("</h4>", 1)[1]
    assert "2023.03" in extract_visible_text(rest) and "입학, 재학 중" in extract_visible_text(rest)
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


def test_a_dated_record_is_not_attached_to_a_mention_outside_its_section() -> None:
    records = [RecordSection(id="section1", heading="학력", records=[BriefRecord(id="section1.0", fields={"date": "2023.03", "title": "영남대학교", "text": "입학, 재학 중"})])]
    hero = "<p>영남대학교에 다니는 개발자입니다.</p>"

    fixed, _ = sync_brief_records(_page(f"{hero}<section><h2>학력</h2></section>"), records, "madmax")
    assert hero in fixed
    education = extract_visible_text(fixed.split("<h2>학력</h2>")[1])
    assert all(value in education for value in ("2023.03", "영남대학교", "입학, 재학 중"))


def test_a_section_tagged_record_split_over_two_columns_is_left_alone() -> None:
    records = [RecordSection(id="section1", heading="학력", records=[BriefRecord(id="section1.0", fields={"date": "2023.03", "title": "영남대학교", "text": "입학, 재학 중"})])]
    page = _page('<a data-wra-record="section1" href="#e">학력</a><section data-wra-record="section1" id="e"><h2>학력</h2><div><div><span data-wra-field="date">2023.03</span></div><div><h3>영남대학교</h3><p>입학, 재학 중</p></div></div></section>')

    assert sync_brief_records(page, records, "madmax") == (page, [])


@pytest.mark.parametrize(
    "body",
    [
        '<section><div class="head"><h2>경력</h2></div><ul><li><h3>에이콘 개발팀</h3></li></ul></section>',
        '<section><h2 id="exp">경력</h2><ul><li><h3>에이콘 개발팀</h3></li></ul></section>',
        "<section><h2>걸어온 길</h2><div><h3>에이콘 개발팀</h3><p>백엔드</p></div></section>",
        "<section><h2>걸어온 길</h2><div><strong>에이콘 개발팀</strong><p>백엔드</p></div></section>",
        '<section><div class="head"><span>02</span><h2>경력</h2><p>함께한 팀</p></div><ul><li><h3>에이콘 개발팀</h3></li></ul></section>',
        '<div id="exp"></div><h2>경력</h2><div><h3>에이콘 개발팀</h3><p>백엔드</p></div>',
        '<section><div class="head"><h2>경력</h2></div><div><strong>에이콘 개발팀</strong><p>백엔드</p></div></section>',
    ],
)
def test_a_dated_entry_outside_the_matched_section_still_gets_its_date(body: str) -> None:
    records = [RecordSection(id="exp", heading="경력", records=[BriefRecord(id="exp.0", fields={"title": "에이콘 개발팀", "date": "2021.03"})])]

    fixed, _ = sync_brief_records(_page(body), records, "madmax")
    assert fixed.count("에이콘 개발팀") == 1 and "2021.03" in fixed
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


@pytest.mark.parametrize("hero", ["<h1>영남대학교 홍길동</h1><p>개발자</p>", "<ul><li>영남대학교</li></ul>"])
@pytest.mark.parametrize("entry", ["<p>2023.03 입학, 재학 중</p>", ""])
def test_a_hero_heading_or_list_naming_the_school_is_not_its_education_record(hero: str, entry: str) -> None:
    records = [RecordSection(id="section1", heading="학력", records=[BriefRecord(id="section1.0", fields={"date": "2023.03", "title": "영남대학교", "text": "입학, 재학 중"})])]

    fixed, _ = sync_brief_records(_page(f'<section class="hero">{hero}</section><section><h2>학력</h2>{entry}</section>'), records, "madmax")
    education = extract_visible_text(fixed.split("<h2>학력</h2>")[1])
    assert hero in fixed
    assert all(education.count(value) == 1 for value in ("2023.03", "영남대학교", "입학, 재학 중"))
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


def test_an_entry_with_the_date_wins_over_a_hero_naming_the_school_when_the_heading_is_renamed() -> None:
    records = [RecordSection(id="section1", heading="학력", records=[BriefRecord(id="section1.0", fields={"date": "2023.03", "title": "영남대학교", "text": "입학, 재학 중"})])]
    hero = '<section class="hero"><h1>영남대학교 홍길동</h1><p>개발자</p></section>'

    fixed, _ = sync_brief_records(_page(f"{hero}<section><h2>배움</h2><p>2023.03 입학, 재학 중</p></section>"), records, "madmax")
    assert hero in fixed
    assert "영남대학교" in fixed.split("<h2>배움</h2>")[1]


def test_records_sharing_a_title_are_told_apart_by_date_and_text() -> None:
    entries = [("2021.05", "정보처리기능사"), ("2023.06", "정보처리기사")]
    records = [RecordSection(id="s", heading="자격", records=[BriefRecord(id=f"s.{index}", fields={"date": date, "title": "자격증", "text": text}) for index, (date, text) in enumerate(entries)])]

    fixed, _ = sync_brief_records(_page("<section><h2>자격</h2><ul><li>2023.06 자격증 정보처리기사</li></ul></section>"), records, "madmax")
    items = [extract_visible_text(item) for item in re.findall(r"<li.*?</li>", fixed)]
    assert len(items) == 2 and not any("2021.05" in item and "2023.06" in item for item in items)

    untitled, _ = sync_brief_records(_page("<section><h2>자격</h2><ul><li>2021.05 정보처리기능사</li><li>2023.06 정보처리기사</li></ul></section>"), records, "madmax")
    assert untitled.count("<li") == 2 and untitled.count("2021.05") == 1 and untitled.count("2023.06") == 1


def test_a_record_with_a_date_and_a_list_is_injected_once_and_the_sync_is_idempotent() -> None:
    records = [RecordSection(id="exp", heading="경력", records=[BriefRecord(id="exp.0", fields={"date": "2021.03", "items": ["Python", "Django", "React"]})])]
    page = _page("<section><h2>경력</h2></section>")

    fixed, repairs = sync_brief_records(page, records, "madmax")
    visible = extract_visible_text(fixed)
    assert repairs and "2021.03" in visible and all(item in visible for item in ("Python", "Django", "React"))
    assert sync_brief_records(fixed, records, "madmax") == (fixed, [])


def test_a_yaml_record_with_a_date_keeps_a_sentence_like_value_verbatim(tmp_path: Path) -> None:
    sentence = "영남대학교 정보통신공학과에 재학 중인 백엔드 개발자입니다."
    text = f"sections:\n  - id: edu\n    heading: 학력\n    items:\n      - date: 2023.03\n        detail: {sentence}\n"
    records = _records(tmp_path, text)
    reworded = _page('<ul><li data-wra-record="edu.0"><time data-wra-field="date">2023.03</time><p data-wra-field="detail">백엔드 개발을 공부하는 학생</p></li></ul>')

    assert f'<p data-wra-field="detail">{sentence}</p>' in sync_brief_records(reworded, records, "madmax")[0]


def test_a_link_nested_inside_a_placeholder_anchor_does_not_count_as_present() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://example.com/Docs"})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="title">Foo service</h3><a data-wra-field="github" href="#"><span>Docs</span><a href="https://example.com/Docs">Docs</a></a></article>')
    fixed, repairs = sync_brief_records(page, records, "low")

    assert repairs
    assert '<a data-wra-field="github" href="https://example.com/Docs">' in fixed


def test_a_tagged_anchor_nested_inside_another_anchor_does_not_count_as_present() -> None:
    records = [RecordSection(id="p", records=[BriefRecord(id="p.0", fields={"title": "Foo service", "github": "https://example.com/Docs"})])]
    page = _page('<article data-wra-record="p.0"><h3 data-wra-field="title">Foo service</h3><a href="#"><span>Docs</span><a data-wra-field="github" href="https://example.com/Docs">Docs</a></a></article>')

    assert sync_brief_records(page, records, "low") != (page, [])


def _projects(*dated: tuple[str, str]) -> list[RecordSection]:
    records = [BriefRecord(id=f"p.{index}", fields={"title": title, "date": date}) for index, (title, date) in enumerate(dated)]
    return [RecordSection(id="p", heading="Projects", records=records)]


def _articles(page: str) -> list[str]:
    return re.findall(r"<article\b.*?</article>", page, re.S)


def _stable(page: str, records: list[RecordSection]) -> str:
    fixed, _ = sync_brief_records(page, records, "high")
    assert sync_brief_records(fixed, records, "high") == (fixed, [])
    return fixed


CARDS = '<article><h3 data-wra-record="p.0">Alpha Tool</h3><p>센서 수집 장치</p></article><article><h3 data-wra-record="p.1">Beta Tool</h3><p>채팅 서버</p></article>'


def test_a_record_tagged_on_a_heading_gets_its_missing_date_in_its_own_card() -> None:
    fixed = _stable(_page(CARDS), _projects(("Alpha Tool", "2024.05"), ("Beta Tool", "2025.01")))
    alpha, beta = _articles(fixed)

    assert "2024.05" in alpha and "2025.01" not in alpha and "Beta" not in alpha
    assert "2025.01" in beta and "2024.05" not in beta and "Alpha" not in beta
    assert "<h3>Alpha Tool</h3>" in alpha and "<h3>Beta Tool</h3>" in beta
    assert not any("2024.05" in heading or "2025.01" in heading for heading in re.findall(r"<h3\b.*?</h3>", fixed, re.S))


def test_only_the_first_cards_date_missing_lands_in_the_first_card() -> None:
    page = _page(CARDS.replace("<p>채팅 서버</p>", "<p>채팅 서버</p><time>2025.01</time>"))
    fixed = _stable(page, _projects(("Alpha Tool", "2024.05"), ("Beta Tool", "2025.01")))
    alpha, beta = _articles(fixed)

    assert "2024.05" in alpha and "2024.05" not in beta
    assert beta.count("2025.01") == 1 and "Alpha" not in beta and fixed.count("Beta Tool") == 1


def test_an_id_on_both_a_heading_and_its_wrapper_shows_the_title_once() -> None:
    page = _page('<div data-wra-record="p.0"><h3 data-wra-record="p.0">Alpha Tool</h3><p>센서</p></div>')
    fixed = _stable(page, _projects(("Alpha Tool", "2024.05")))

    assert fixed.count("Alpha Tool") == 1 and fixed.count("2024.05") == 1
    assert "<h3>Alpha Tool</h3>" in fixed


def _stack(value: str) -> list[RecordSection]:
    return [RecordSection(id="skills", heading="Skills", records=[BriefRecord(id="skills.0", fields={"기술": value})])]


def test_a_shortened_plain_list_is_overwritten_instead_of_appended() -> None:
    page = _page('<section id="skills"><p>React, TypeScript 프로젝트를 만듭니다.</p><span>HTML, JS, React, TS</span></section>')
    fixed, _ = sync_brief_records(page, _stack("HTML, JavaScript, React, TypeScript"), "madmax")

    assert fixed == page.replace("HTML, JS, React, TS", "HTML, JavaScript, React, TypeScript")
    assert sync_brief_records(fixed, _stack("HTML, JavaScript, React, TypeScript"), "madmax") == (fixed, [])


def test_a_chip_list_gets_its_shortened_and_missing_members() -> None:
    page = _page('<section id="skills"><div><span class="t">Python</span> <span class="t">Ollama LLM</span> <span class="t">pytest</span></div></section>')
    fixed, _ = sync_brief_records(page, _stack("Python, Ollama 호환 LLM 서버, Vite, pytest"), "madmax")

    assert fixed == page.replace("Ollama LLM</span>", 'Ollama 호환 LLM 서버</span> <span class="t">Vite</span>')
    assert sync_brief_records(fixed, _stack("Python, Ollama 호환 LLM 서버, Vite, pytest"), "madmax") == (fixed, [])


def test_a_list_in_another_section_is_left_alone() -> None:
    page = _page('<section id="skills"><p>none</p></section><section id="other"><span>Docker, Vite</span></section>')
    fixed, _ = sync_brief_records(page, _stack("Docker, Vite, SQLite"), "madmax")

    assert "<span>Docker, Vite</span>" in fixed and 'data-wra-record="skills.0"' in fixed


def _appended_untouched(page: str, records: list[RecordSection]) -> str:
    fixed, _ = sync_brief_records(page, records, "madmax")
    assert sync_brief_records(fixed, records, "madmax")[0] == fixed
    return fixed


def test_a_list_tagged_for_another_field_is_not_rewritten() -> None:
    records = [RecordSection(id="skills", heading="Skills", records=[BriefRecord(id="skills.0", fields={"언어": "Python, Go", "도구": "Python, Go, Docker"})])]
    page = _page('<section id="skills"><span data-wra-field="언어">Python, Go</span></section>')

    assert '<span data-wra-field="언어">Python, Go</span>' in _appended_untouched(page, records)


def test_two_missing_lists_do_not_share_an_element() -> None:
    records = [RecordSection(id="skills", heading="Skills", records=[BriefRecord(id="skills.0", fields={"a": "JavaScript, React, Vite", "b": "JavaScript, React, Docker"})])]
    page = _page('<section id="skills"><p>JS, React</p></section>')
    fixed = _appended_untouched(page, records)

    assert "<p>JS, React</p>" in fixed and 'data-wra-record="skills.0"' in fixed


@pytest.mark.parametrize(
    "body",
    [
        "<p><span>React, Vite, TypeScript</span></p><p><span>Fastify, SQLite</span></p>",
        "<p>핵심 기술은 <b>Fastify, React, Vite, TypeScript, SQLite</b>입니다.</p>",
    ],
)
def test_a_correct_sub_list_or_a_sentence_is_not_overwritten(body: str) -> None:
    page = _page(f'<section id="skills">{body}</section>')

    assert body in _appended_untouched(page, _stack("Fastify, React, Vite, TypeScript, SQLite, Docker"))


def test_a_link_or_icon_chip_is_never_cloned() -> None:
    records = _stack("React, Vite, Docker")
    linked = _page('<section id="skills"><div><a href="https://react.dev">React</a> <a href="https://vite.dev">Vite</a></div></section>')
    mixed = _page('<section id="skills"><div><span class="t react" title="React"><svg></svg><b>React</b></span> <span class="t" title="Vite">Vite</span></div></section>')

    assert _appended_untouched(linked, records).count("href=") == 2
    assert 'Vite</span> <span class="t">Docker</span></div>' in _appended_untouched(mixed, records)


@pytest.mark.parametrize(
    "body",
    [
        "<dl><dt>언어</dt><dd>Python, Go</dd></dl>",
        "<p>Python, Go</p>",
        "<h4>언어</h4><div><span>Python</span><span>Go</span></div>",
    ],
)
def test_the_complete_list_of_another_field_is_not_rewritten(body: str) -> None:
    records = [RecordSection(id="skills", heading="Skills", records=[BriefRecord(id="skills.0", fields={"언어": "Python, Go"}), BriefRecord(id="skills.1", fields={"도구": "Python, Go, Docker"})])]
    page = _page(f'<section id="skills">{body}</section>')

    assert body in _appended_untouched(page, records)


def test_unquoted_item_attributes_are_not_cloned() -> None:
    page = _page('<section id="skills"><div><span class=react style=color:red>React</span> <span class=vite style=color:blue>Vite</span></div></section>')

    assert 'Vite</span> <span class="">Docker</span></div>' in _appended_untouched(page, _stack("React, Vite, Docker"))


def test_an_unclosed_chip_is_not_cloned() -> None:
    body = "<div><span>React</span><span>Vite</div>"
    page = _page(f'<section id="skills">{body}</section>')

    assert body in _appended_untouched(page, _stack("React, Vite, Docker"))


def _resynced(page: str, records: list[RecordSection]) -> str:
    fixed, _ = sync_brief_records(page, records, "high")
    assert sync_brief_records(fixed, records, "high") == (fixed, [])
    return fixed


def _history() -> list[RecordSection]:
    school = [BriefRecord(id="school.0", fields={"date": "2023.03", "title": "가람대학교 통신학과", "text": "입학, 재학 중"})]
    awards = [BriefRecord(id=f"awards.{index}", fields={"date": date, "text": text}) for index, (date, text) in enumerate([("2021.11", "제3회 창업 캠프 동상"), ("2022.11", "제4회 창업 캠프 동상")])]
    return [RecordSection(id="school", heading="학력", records=school), RecordSection(id="awards", heading="수상 경력", records=awards)]


def test_a_record_tagged_on_its_date_element_sees_the_fields_beside_it() -> None:
    page = _page(
        '<section><div><div><h2>학력</h2><div><h3 data-wra-field="title">가람대학교 통신학과</h3><p data-wra-record="school.0" data-wra-field="date">2023.03</p><p data-wra-field="text">입학, 재학 중</p></div></div>'
        '<div><h2>수상 경력</h2><ul><li><p data-wra-record="awards.0" data-wra-field="date">2021.11</p><p data-wra-field="text">제3회 창업 캠프 동상</p></li>'
        '<li><p data-wra-record="awards.1" data-wra-field="date">2022.11</p><p data-wra-field="text">제4회 창업 캠프 동상</p></li></ul></div></div></section>'
    )

    assert sync_brief_records(page, _history(), "high") == (page, [])


def test_a_field_missing_beside_a_date_element_goes_after_it_and_not_into_a_neighbour() -> None:
    body = '<div><p data-wra-record="awards.0" data-wra-field="date">2021.11</p><p data-wra-record="awards.1" data-wra-field="date">2022.11</p><p data-wra-field="text">제4회 창업 캠프 동상</p></div>'
    fixed = _resynced(_page(body), _history()[1:])

    assert '2021.11</p><span data-wra-field="text">제3회 창업 캠프 동상</span><p data-wra-record="awards.1"' in fixed
    assert fixed.count("제3회") == 1 and fixed.count("제4회") == 1


def test_an_untagged_neighbour_does_not_lend_its_fields_to_a_date_element() -> None:
    records = _awards(("2021.11", "동상"), ("2022.11", "동상"))
    page = _page('<ul><li><p data-wra-record="awards.0" data-wra-field="date">2021.11</p></li><li><p>2022.11</p><p>동상</p></li></ul>')
    fixed = _resynced(page, records)

    assert '2021.11</p><span data-wra-field="title">동상</span></li>' in fixed


def test_a_name_in_the_hero_heading_is_not_appended_to_the_intro_sentence() -> None:
    records = [
        RecordSection(id="intro", heading="소개", records=[
            BriefRecord(id="intro.0", fields={"소개": "백엔드 개발자를 목표로 공부하는 대학생입니다.", "이름": "홍길동"}),
            BriefRecord(id="intro.1", fields={"현재": "가람대학교에 재학 중입니다."}),
        ])
    ]
    page = _page(
        '<section><div><h1>홍길동</h1></div><div><p data-wra-record="intro.0" data-wra-field="소개">백엔드 개발자를 목표로 공부하는 대학생입니다.</p>'
        '<p data-wra-record="intro.1" data-wra-field="현재">가람대학교에 재학 중입니다.</p></div></section>'
    )

    assert sync_brief_records(page, records, "high") == (page, [])
    assert _resynced(page.replace("<h1>홍길동</h1>", "<h1>소개</h1>"), records).count("홍길동") == 1


def test_a_slash_chip_is_split_into_one_chip_per_member() -> None:
    records = _stack("HTML, JavaScript, React, TypeScript")
    page = _page('<section id="skills"><div data-wra-record="skills.0"><ul data-wra-field="기술"><li><span class="t">React</span></li><li><span class="t">TypeScript</span></li><li><span class="t">HTML/JS</span></li></ul></div></section>')

    assert _resynced(page, records) == page.replace('HTML/JS</span></li>', 'HTML</span></li><li><span class="t">JavaScript</span></li>')


@pytest.mark.parametrize("value, chip", [("CI/CD, Docker, Vite", "CI/CD"), ("Java, JavaScript, JSON Schema, Vite", "JS/Vite")])
def test_a_slash_chip_that_is_a_member_or_ambiguous_is_not_split(value: str, chip: str) -> None:
    page = _page(f'<section id="skills"><div><span>{chip}</span> <span>Vite</span></div></section>')

    assert f"<span>{chip}</span>" in _appended_untouched(page, _stack(value))


def _prize() -> list[RecordSection]:
    records = [BriefRecord(id="awards.0", fields={"date": "2021.11", "org": "한국학회"}), BriefRecord(id="awards.1", fields={"date": "2022.11", "org": "한국협회"})]
    return [RecordSection(id="awards", heading="Awards", records=records)]


NEIGHBOUR = '<tr><td data-wra-record="awards.1" data-wra-field="date">2022.11</td><td>한국협회</td></tr>'


@pytest.mark.parametrize(
    "row, expected",
    [
        ("<tr>{date}<td>알고리즘 대상</td></tr>", '<tr>{date}<td>알고리즘 대상<br><span data-wra-field="org">한국학회</span></td></tr>'),
        ("<tr>{date}</tr>", '<tr>{date}<td><span data-wra-field="org">한국학회</span></td></tr>'),
    ],
)
def test_a_field_missing_beside_a_date_cell_keeps_the_column_count(row: str, expected: str) -> None:
    date = '<td data-wra-record="awards.0" data-wra-field="date">2021.11</td>'
    page = _page(f"<table>{row.format(date=date)}{NEIGHBOUR}</table>")

    assert _resynced(page, _prize()) == _page(f"<table>{expected.format(date=date)}{NEIGHBOUR}</table>")


@pytest.mark.parametrize("outer, tag, added", [("ul", "li", "li"), ("dl", "dd", "dd"), ("dl", "dt", "dd")])
def test_a_field_missing_beside_a_date_item_becomes_the_next_item(outer: str, tag: str, added: str) -> None:
    date = f'<{tag} data-wra-record="awards.0" data-wra-field="date">2021.11</{tag}>'
    neighbour = f'<{tag} data-wra-record="awards.1" data-wra-field="date">2022.11</{tag}><{added} data-wra-field="org">한국협회</{added}>'
    page = _page(f"<{outer}>{date}{neighbour}</{outer}>")

    assert _resynced(page, _prize()) == _page(f'<{outer}>{date}<{added} data-wra-field="org">한국학회</{added}>{neighbour}</{outer}>')


@pytest.mark.parametrize(
    "rows",
    [
        '<tr><th>대회</th><th>날짜</th></tr><tr><td colspan="2" data-wra-record="awards.0" data-wra-field="date">2021.11</td></tr>',
        '<tr><td rowspan="2">수상</td><td>날짜</td></tr><tr><td data-wra-record="awards.0" data-wra-field="date">2021.11</td></tr>',
    ],
)
def test_a_row_filled_by_spans_gets_no_extra_cell(rows: str) -> None:
    fixed = _resynced(_page(f"<table>{rows}</table>"), _awards(("2021.11", "동상")))

    assert fixed.count("<td") == rows.count("<td") and '2021.11<br><span data-wra-field="title">동상</span></td>' in fixed


@pytest.mark.parametrize("tag, first", [("dt", ""), ("dd", "<dt>첫째</dt>")])
def test_a_date_described_under_a_tagged_term_is_not_repeated(tag: str, first: str) -> None:
    records = _awards(("2021.11", "동상"), ("2022.11", "은상"))
    entries = [f'{first}<{tag} data-wra-record="awards.{index}" data-wra-field="title">{title}</{tag}><dd>{date}</dd>' for index, (date, title) in enumerate([("2021.11", "동상"), ("2022.11", "은상")])]
    page = _page(f"<dl>{''.join(entries)}</dl>")

    assert sync_brief_records(page, records, "high") == (page, [])


def _quote(value: str = "24시간 이내", key: str = "평균 견적 회신") -> list[RecordSection]:
    return [RecordSection(id="section1", heading="안내", records=[BriefRecord(id="section1.2", fields={key: value})])]


@pytest.mark.parametrize("label", ["평균 견적 회신", "평균견적 회신:"])
def test_a_tagged_label_is_not_overwritten_by_its_value(label: str) -> None:
    page = _page(f'<dl><div data-wra-record="section1.2"><dt data-wra-field="평균 견적 회신">{label}</dt><dd>24시간 이내</dd></div></dl>')

    assert sync_brief_records(page, _quote(), "high") == (page, [])


def test_the_tagged_value_beside_a_tagged_label_is_the_field() -> None:
    body = '<dl data-wra-record="section1.2"><dt data-wra-field="평균 견적 회신">평균 견적 회신</dt><dd data-wra-field="평균 견적 회신">{}</dd></dl>'

    assert _resynced(_page(body.format("48시간")), _quote()) == _page(body.format("24시간 이내"))


@pytest.mark.parametrize(
    "body, expected",
    [
        ("<dl data-wra-record=\"section1.2\">{label:dt}<dd>x</dd></dl>", '{label:dt}<dd data-wra-field="평균 견적 회신">24시간 이내</dd><dd>x</dd>'),
        ("<ul data-wra-record=\"section1.2\">{label:li}</ul>", '{label:li}<li data-wra-field="평균 견적 회신">24시간 이내</li></ul>'),
        ("<p data-wra-record=\"section1.2\">{label:b}</p>", '{label:b} <span data-wra-field="평균 견적 회신">24시간 이내</span></p>'),
        ("<table><tr data-wra-record=\"section1.2\">{label:th}<td>x</td></tr></table>", '{label:th}<td>x<br><span data-wra-field="평균 견적 회신">24시간 이내</span></td></tr>'),
    ],
)
def test_a_value_missing_beside_a_label_is_added_and_the_label_stays(body: str, expected: str) -> None:
    for tag in ("dt", "li", "b", "th"):
        label = f'<{tag} data-wra-field="평균 견적 회신">평균 견적 회신</{tag}>'
        body, expected = body.replace(f"{{label:{tag}}}", label), expected.replace(f"{{label:{tag}}}", label)

    assert expected in _resynced(_page(body), _quote())


def test_a_tagged_label_and_value_text_is_kept_or_repaired_with_its_label() -> None:
    body = '<ul><li data-wra-record="section1.2"><span data-wra-field="평균 견적 회신">평균 견적 회신: {}</span></li></ul>'
    right = _page(body.format("24시간 이내"))

    assert sync_brief_records(right, _quote(), "high") == (right, [])
    assert _resynced(_page(body.format("48시간")), _quote()) == right


@pytest.mark.parametrize(
    "body, expected",
    [
        ("<section><h2>안내</h2></section>", '<li data-wra-record="section1.2">공급 초점: <span data-wra-field="공급 초점">MRO 자재 공급</span></li>'),
        ('<ul><li data-wra-record="section1.2">x</li></ul>', 'x공급 초점: <span data-wra-field="공급 초점">MRO 자재 공급</span></li>'),
        ('<ul><li data-wra-record="section1.2"><b>공급 초점</b></li></ul>', '<b>공급 초점</b><span data-wra-field="공급 초점">MRO 자재 공급</span></li>'),
        ('<table><tr><th>공급 초점</th></tr><tr data-wra-record="section1.2"></tr></table>', '<tr data-wra-record="section1.2"><td data-wra-field="공급 초점">MRO 자재 공급</td></tr>'),
        ('<table><tr data-wra-record="section1.2"></tr></table>', '<tr data-wra-record="section1.2"><td>공급 초점: <span data-wra-field="공급 초점">MRO 자재 공급</span></td></tr>'),
    ],
)
def test_an_injected_field_with_an_author_label_shows_the_label_once(body: str, expected: str) -> None:
    assert expected in _resynced(_page(body), _quote("MRO 자재 공급", "공급 초점"))


@pytest.mark.parametrize("body", ["<section><h2>안내</h2></section>", '<ul><li data-wra-record="section1.2">x</li></ul>'])
def test_an_injected_url_with_an_author_label_links_the_label(body: str) -> None:
    url = "https://map.naver.com/p/search/%EC%84%9C%EC%9A%B8"
    fixed = _resynced(_page(body), _quote(url, "NAVER 지도"))

    assert f'<a data-wra-field="NAVER 지도" href="{url}">NAVER 지도</a>' in fixed
    assert extract_visible_text(fixed).count("NAVER 지도") == 1
    assert find_dropped_brief_facts(fixed, f"## 안내\n- NAVER 지도: {url}\n") == []
    assert find_mislabeled_links(fixed) == [] and find_dead_links(fixed) == []


PARTS = ["베어링", "체인", "윤활유"]
PART_SPANS = '<ul data-wra-field="취급 품목"><li>베어링</li><li>체인</li><li>윤활유</li></ul>'


@pytest.mark.parametrize(
    "body, expected",
    [
        ('<div data-wra-record="section1.2"><h4 data-wra-field="취급 품목">취급 품목</h4></div>', f"취급 품목</h4>{PART_SPANS}</div>"),
        ('<div data-wra-record="section1.2"><span data-wra-field="취급 품목">취급 품목</span></div>', '취급 품목</span> <span data-wra-field="취급 품목">베어링, 체인, 윤활유</span></div>'),
    ],
)
def test_list_items_missing_beside_a_label_stay_separated(body: str, expected: str) -> None:
    records = [RecordSection(id="section1", records=[BriefRecord(id="section1.2", fields={"취급 품목": PARTS})])]

    assert expected in _resynced(_page(body), records)


@pytest.mark.parametrize("key", ["주소", "전화", "이메일", "연락처", "기간", "날짜"])
def test_an_injected_contact_or_date_field_is_labelled(key: str) -> None:
    fixed = _resynced(_page('<ul><li data-wra-record="section1.2">x</li></ul>'), _quote("02-123-4567", key))

    assert f'x{key}: <span data-wra-field="{key}">02-123-4567</span></li>' in fixed


def test_a_portfolio_record_labels_only_the_authors_wording() -> None:
    fields = {"프로젝트": "WRA", "제목": "재설계 도구", "설명": "로컬 모델 도구", "date": "2021.11", "text": "동상 수상", "기술": "Python, Flask", "저장소": "https://github.com/a/wra"}
    records = [RecordSection(id="p", heading="P", records=[BriefRecord(id="p.0", fields=fields)])]
    fixed = _resynced(_page("<section><h2>P</h2></section>"), records)

    assert extract_visible_text(fixed.split("</h2>")[1].split("</section>")[0]).split() == "WRA 재설계 도구 로컬 모델 도구 2021.11 동상 수상 기술: Python, Flask 저장소".split()


HERO_BRIEF = """# T-Aaron

## 첫 화면

현장이 멈추지 않도록 자재를 제때 공급합니다

- 평균 견적 회신: 24시간 이내

## 거래절차

1. 견적 · 재고 확인: 담당자가 규격을 확인하고 24시간 이내 견적을 회신합니다.
"""
HERO_SENTENCE = '<section id="process"><h2>거래절차</h2><p>담당자가 규격을 확인하고 24시간 이내 견적을 회신합니다.</p></section>'
HERO_FACT = [RecordSection(id="section1", heading="첫 화면", records=[BriefRecord(id="section1.0", fields={"평균 견적 회신": "24시간 이내"})])]
HERO_FINDING = "brief fact missing from page: item 24시간 이내"


@pytest.mark.parametrize(
    "shown, missing",
    [
        ("", True),
        ("<strong>24시간 이내</strong>", False),
        ("<p>평균 견적 회신: 24시간 이내</p>", False),
        ("<dl><dt>회신 속도</dt><dd>24시간 이내</dd></dl>", False),
        ("<p>평균 견적 회신은 24시간 이내입니다.</p>", False),
        ("<p>24시간 이내.</p>", False),
        ("<p><span>24시간 이내</span><span>견적을 회신합니다.</span></p>", False),
        ("<p>회신 안내 <span>24시간 이내</span> 견적을 회신합니다.</p>", True),
        ("<p>회신 속도: 24시간 이내 견적을 회신합니다.</p>", False),
        ("<h3>평균 견적 회신</h3><p>24시간 이내에 회신합니다.</p>", False),
    ],
)
def test_a_labelled_fact_found_only_inside_a_sentence_is_missing(shown: str, missing: bool) -> None:
    html = _page(f"<div><h1>T-Aaron</h1>{shown}</div>{HERO_SENTENCE}")

    assert (HERO_FINDING in find_dropped_brief_facts(html, HERO_BRIEF)) is missing


def test_a_missing_hero_record_is_injected_with_its_label_once() -> None:
    html = _page(f"<header><nav>T-Aaron</nav></header><section class=\"hero\"><h1>현장이 멈추지 않도록 자재를 제때 공급합니다</h1></section>{HERO_SENTENCE}")

    fixed = _resynced(html, HERO_FACT)

    hero = fixed.split('<section class="hero">')[1].split("</section>")[0]
    assert "평균 견적 회신: " in hero and "24시간 이내" in hero
    assert fixed.count("평균 견적 회신: ") == 1
    assert HERO_FINDING not in find_dropped_brief_facts(fixed, HERO_BRIEF)
    assert sync_brief_records(fixed, HERO_FACT, "high") == (fixed, [])


def test_a_record_tag_on_another_records_value_glues_no_text() -> None:
    records = [
        RecordSection(id="section2", heading="회사소개", records=[
            BriefRecord(id="section2.3", fields={"공급 초점": "MRO 소모성 자재 공급"}),
            BriefRecord(id="section2.4", fields={"발주 형태": "정기 · 긴급 발주"}),
        ])
    ]
    html = _page('<section><h2>회사소개</h2><div><span class="data-label">공급 초점</span><span class="data-value" data-wra-record="section2.4" data-wra-field="발주 형태">MRO 소모성 자재 공급</span></div></section>')

    fixed = _resynced(html, records)

    text = extract_visible_text(fixed)
    assert '<span class="data-value">MRO 소모성 자재 공급</span>' in fixed
    assert text.count("MRO 소모성 자재 공급") == 1 and "발주 형태" in text and "정기 · 긴급 발주" in text


def test_a_record_tag_on_another_records_label_and_value_is_dropped() -> None:
    records = [
        RecordSection(id="section2", heading="회사소개", records=[
            BriefRecord(id="section2.1", fields={"업종": "산업 자재 유통"}),
            BriefRecord(id="section2.3", fields={"공급 초점": "MRO 소모성 자재 공급"}),
        ])
    ]
    html = _page('<section><h2>회사소개</h2><div data-wra-record="section2.1"><span>공급 초점</span> <span>MRO 소모성 자재 공급</span></div></section>')

    fixed = _resynced(html, records)

    assert '<div data-wra-record="section2.1"><span>공급 초점</span>' not in fixed
    assert extract_visible_text(fixed).count("MRO 소모성 자재 공급") == 1
    assert "산업 자재 유통" in extract_visible_text(fixed)


def test_a_value_holding_a_colon_is_shown_after_its_label() -> None:
    brief = "# T\n\n## About\n\n- 대응 방식: 담당자 1:1 전담\n"

    assert find_dropped_brief_facts(_page("<h1>T</h1><p>문의 대응: 담당자 1:1 전담 체제로 운영합니다.</p>"), brief) == []


def test_an_english_role_in_a_sentence_counts_as_shown() -> None:
    brief = "# Jane\n\n## About\n\n- Role: Backend Engineer\n- role: Backend Engineer\n"

    assert find_dropped_brief_facts(_page("<h1>Jane</h1><p>I am a Backend Engineer based in Berlin.</p>"), brief) == []


@pytest.mark.parametrize(
    "hero",
    [
        "<section class=\"hero\"><h1>T-Aaron</h1></section><section><h1>T-Aaron</h1></section>",
        "<header><h1>T-Aaron</h1></header><section class=\"hero\"><h1>T-Aaron</h1></section>",
    ],
)
def test_a_missing_hero_record_goes_to_the_first_eligible_heading(hero: str) -> None:
    fixed = _resynced(_page(f"{hero}{HERO_SENTENCE}"), HERO_FACT)

    assert "24시간 이내" in fixed.split('<section class="hero">')[1].split("</section>")[0]
    assert fixed.count("평균 견적 회신: ") == 1


def test_a_field_appended_to_an_inline_record_joins_no_text() -> None:
    records = [RecordSection(id="s", heading="P", records=[BriefRecord(id="s.0", fields={"title": "WRA", "역할": "백엔드"})])]

    fixed = _resynced(_page('<section><h2>P</h2><span data-wra-record="s.0">WRA</span></section>'), records)

    assert "WRA 역할: 백엔드" in " ".join(extract_visible_text(re.sub(r"</?span[^>]*>", "", fixed)).split())
    assert sync_brief_records(fixed, records, "high")[0] == fixed


def test_a_label_outside_the_tagged_node_is_not_appended_again() -> None:
    page = _page('<h1>T-Aaron</h1><dl><dt>평균 견적 회신</dt><dd data-wra-record="section1.0">24시간 이내에 회신합니다.</dd></dl>')

    assert _resynced(page, HERO_FACT) == page


@pytest.mark.parametrize(
    "label, value, shown, missing",
    [
        ("평균 견적 회신", "24시간 이내", "<h3>24시간 상담</h3><p>3일 이내 납품</p>", True),
        ("문의 대응", "담당자 1:1 전담", "<h3>1:1 전담</h3><p>전담 담당자 대응</p>", False),
        ("평균 견적 회신", "24시간 이내", "<div>24</div><div>시간 이내</div>", False),
        ("평균 견적 회신", "24시간 이내", "<p>124시간 이내</p>", True),
        ("업계 경력", "3년", "<p>경력 13년</p>", True),
        ("업계 경력", "5년", "<p>경력 1.5년</p>", True),
        ("보유 품목", "500개", "<p>보유 1,500개</p>", True),
        ("보유 품목", "1,500개", "<p>보유 1,500개</p>", False),
        ("담당자", "24시간 이내", "<p>담당자가 규격을 확인하고 24시간 이내 견적을 회신합니다.</p>", True),
        ("평균 견적 회신", "24시간 이내", "<p>평균 견적 회신은 24시간 이내입니다.</p>", False),
    ],
)
def test_a_labelled_fact_needs_the_value_itself(label: str, value: str, shown: str, missing: bool) -> None:
    findings = find_dropped_brief_facts(_page(f"<h1>T</h1>{shown}"), f"# T\n\n## About\n\n- {label}: {value}\n")

    assert (f"brief fact missing from page: item {value}" in findings) is missing


def test_the_lead_of_a_heading_outside_any_section_is_not_taken_from_a_section() -> None:
    lead = "현장이 멈추지 않도록 자재를 제때 공급합니다"
    records = [RecordSection(id="section1", heading="첫 화면", records=[*HERO_FACT[0].records, BriefRecord(id="section1.1", fields={"body": lead})])]

    fixed = _resynced(_page(f'<h1>T-Aaron</h1><section id="about"><p>{lead}</p></section>'), records)

    assert "평균 견적 회신: " in fixed.split('<section id="about">')[0]


def test_the_labelled_line_is_located_before_a_sentence_holding_the_value() -> None:
    brief = "# T\n\n## 거래절차\n\n1. 24시간 이내 견적을 회신합니다.\n\n## 첫 화면\n\n- 평균 견적 회신: 24시간 이내\n"

    assert "평균 견적 회신" in locate_brief_facts(brief, [HERO_FINDING])[0]["source_line"]
