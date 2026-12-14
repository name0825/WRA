import io
import struct
import unicodedata

from wra.analyzer.analyzer import HTMLAnalyzer
from wra.analyzer.assets import _jpeg_dimensions
from wra.analyzer.extractor import PHONE_RE
from wra.analyzer.html_parser import parse_html
from wra.llm.client import LLMClient
from wra.core.models import BusinessInfo


HTML = """
<!doctype html>
<html lang="ko">
<head>
  <title>Example</title>
  <meta name="description" content="Example site">
  <meta name="keywords" content="web, ai">
  <link rel="canonical" href="https://example.com/">
  <meta property="og:title" content="Example">
</head>
<body>
  <header><nav><a href="/about">About</a></nav></header>
  <main>
    <section>
      <h1>Example Company</h1>
      <p>Welcome to our service.</p>
      <ul><li>Service A</li><li>Service B</li></ul>
      <img src="hero.jpg" alt="Example product">
      <a class="button" href="/contact">Contact us</a>
    </section>
    <form action="/contact" method="post">
      <label for="email">Email</label>
      <input id="email" name="email">
    </form>
  </main>
  <footer>contact@example.com</footer>
</body>
</html>
"""


class FakeLLMClient(LLMClient):
    def __init__(self, response: str | list[str]) -> None:
        self.responses = [response] if isinstance(response, str) else list(response)
        self.calls: list[tuple[str, str, dict | None, str | dict | None]] = []

    def generate(self, prompt: str, model: str, options: dict | None = None, **kwargs) -> str:
        self.calls.append((prompt, model, options, kwargs.get("format")))
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


def test_parser_builds_tree() -> None:
    root = parse_html(HTML)
    html = root.children[0]
    assert html.tag == "html"
    assert html.attrs["lang"] == "ko"


def test_analyzer_extracts_features() -> None:
    features = HTMLAnalyzer().analyze(HTML)

    assert features.metadata.title == "Example"
    assert features.metadata.description == "Example site"
    assert features.metadata.keywords == ["web", "ai"]
    assert features.metadata.language == "ko"
    assert features.metadata.canonical == "https://example.com/"
    assert features.metadata.open_graph["og:title"] == "Example"

    assert features.content.headings[0].text == "Example Company"
    assert features.content.paragraphs == ["Welcome to our service."]
    assert features.content.lists == [["Service A", "Service B"]]
    assert features.content.links[0].href == "/about"
    assert any(button.text == "Contact us" for button in features.content.buttons)

    assert features.structure.header is True
    assert features.structure.navigation is True
    assert features.structure.main is True
    assert len(features.structure.sections) == 1
    assert features.structure.footer is True
    assert features.structure.forms[0].fields == ["email"]

    assert features.media.images[0].src == "hero.jpg"
    assert features.media.images[0].alt == "Example product"
    assert "contact@example.com" in features.business.email
    assert "Example Company" in features.requirements.must_preserve


def test_analyzer_pairs_definition_list_terms_with_descriptions() -> None:
    features = HTMLAnalyzer().analyze(
        "<html><body><dl>"
        "<dt>2024-01-15</dt><dd>공지 제목</dd>"
        "<dt>2024-02-20</dt><dd>업데이트 안내</dd>"
        "</dl></body></html>"
    )

    assert features.content.lists == [["2024-01-15 — 공지 제목", "2024-02-20 — 업데이트 안내"]]


def test_analyzer_extracts_video_media() -> None:
    features = HTMLAnalyzer().analyze(
        '<html><body><video src="clip.mp4" poster="cover.jpg"></video>'
        '<img src="photo.png" alt="Photo"></body></html>'
    )

    assert [video.src for video in features.media.videos] == ["clip.mp4"]
    assert features.media.videos[0].poster == "cover.jpg"
    assert features.media.urls == ["photo.png", "clip.mp4"]


def test_analyzer_extracts_video_source_child() -> None:
    features = HTMLAnalyzer().analyze('<html><body><video><source src="clip.mp4"></video></body></html>')

    assert features.media.videos[0].src == "clip.mp4"
    assert "clip.mp4" in features.media.urls


def test_table_empty_cell_keeps_column_position() -> None:
    features = HTMLAnalyzer().analyze("<html><body><table><tr><td>상품</td><td></td><td>10</td></tr></table></body></html>")

    assert features.content.tables == [[["상품", "", "10"]]]


def test_analyzer_applies_llm_semantic_analysis() -> None:
    llm = FakeLLMClient(
        response='''{
          "site": {
            "type": "corporate",
            "industry": "technology",
            "brand": {"name": "Example Company", "tone": ["professional", "modern"]}
          },
          "business": {
            "services": ["AI web service"],
            "products": [],
            "contact": [],
            "address": null,
            "email": [],
            "phone": [],
            "business_information": ["Technology company"],
            "cta": ["Contact us"]
          },
          "navigation": {"primary_items": ["About", "Contact"]},
          "requirements": {
            "must_preserve": ["Example Company", "AI web service", "Educational background and awards"],
            "optional": ["Technology company"]
          }
        }'''
    )

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(HTML)

    assert features.site.type == "corporate"
    assert features.site.industry == "technology"
    assert features.site.brand["name"] == "Example Company"
    assert "AI web service" not in features.business.services
    assert "Technology company" not in features.business.business_information
    assert "Example Company" in features.requirements.must_preserve
    assert "AI web service" in features.requirements.optional
    assert "Educational background and awards" in features.requirements.optional
    assert "AI web service" not in features.requirements.must_preserve
    assert "Educational background and awards" not in features.requirements.must_preserve
    assert features.navigation["primary_items"] == ["About", "Contact"]
    assert llm.calls[0][1] == "test-model"
    # The analyzer is constrained by a JSON *schema*, never the bare "json"
    # grammar -- that one makes this model return an object with every section
    # null. All four sections are required so `{}` cannot satisfy the shape.
    # `format` never belongs inside options.
    schema = llm.calls[0][3]
    assert isinstance(schema, dict)
    assert set(schema["required"]) == {"site", "business", "navigation", "requirements"}
    assert "format" not in llm.calls[0][2]
    assert llm.calls[0][2]["num_ctx"] > 0


def test_analyzer_recovers_from_invalid_semantic_json() -> None:
    llm = FakeLLMClient(["not json", '{"site": {"type": "portfolio"}}'])

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model", semantic_max_retries=1).analyze(HTML)

    assert features.site.type == "portfolio"
    assert len(llm.calls) == 2
    assert "WRA Semantic Analyzer Recovery" in llm.calls[1][0]


def test_business_information_normalizes_object_items() -> None:
    business = BusinessInfo.model_validate({
        "business_information": [
            {"biz_reg_no": "480-88-03967"},
            {"address_type": "headquarters", "status": "active"},
            "Technology company",
        ]
    })

    assert business.business_information == [
        "biz_reg_no: 480-88-03967",
        "address_type: headquarters",
        "status: active",
        "Technology company",
    ]


def test_analyzer_rejects_unbacked_structured_business_information_from_llm() -> None:
    llm = FakeLLMClient(
        response='''{
          "business": {
            "business_information": [
              {"biz_reg_no": "480-88-03967"}
            ]
          }
        }'''
    )

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(HTML)

    assert features.business is not None
    assert "biz_reg_no: 480-88-03967" not in features.business.business_information


def test_analyzer_falls_back_to_deterministic_features_on_invalid_llm_json() -> None:
    llm = FakeLLMClient(response="not json")

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model", semantic_max_retries=0).analyze(HTML)

    assert features.site.type is None
    assert features.business.company_name is None


def test_analyzer_falls_back_to_deterministic_features_after_exhausting_retries() -> None:
    llm = FakeLLMClient(response=["not json", "still not json", "still not json"])

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model", semantic_max_retries=2).analyze(HTML)

    assert features.site.type is None
    assert features.business.company_name is None
    assert len(llm.calls) == 3


def test_analyzer_accepts_markdown_wrapped_json() -> None:
    llm = FakeLLMClient(response='```json\n{"site": {"type": "portfolio"}}\n```')

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(HTML)

    assert features.site.type == "portfolio"


def test_analyzer_accepts_prose_around_json() -> None:
    llm = FakeLLMClient(response='Here is the analysis:\n{"site": {"type": "portfolio"}}\nEnd.')

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(HTML)

    assert features.site.type == "portfolio"


def test_analyzer_uses_later_valid_json_after_malformed_attempt() -> None:
    response = '''```json
{
  "site": {"type": "broken"},
  "business": {"phone": ["05</tbody>
```

Wait, I see a slight error in my output stream. Let me provide the clean, correct JSON.

```json
{
  "site": {"type": "corrected"},
  "business": {"business_information": ["Business registration number: 480-88-03967"]}
}
```'''
    llm = FakeLLMClient(response=response)

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(HTML)

    assert features.site.type == "corrected"
    assert "Business registration number: 480-88-03967" not in features.business.business_information


def test_text_content_follows_document_order() -> None:
    root = parse_html("<div><span>2021.11</span> Third Camp Award</div>")

    assert root.text_content() == "2021.11 Third Camp Award"


def test_text_content_interleaves_repeated_children() -> None:
    root = parse_html("<p>Back-end <b>Node.js</b> and <b>Python</b> only</p>")

    assert root.text_content() == "Back-end Node.js and Python only"


def test_text_content_excludes_script_and_style() -> None:
    root = parse_html("<div>Hello <script>var x = 1;</script><style>.a{color:red}</style> World</div>")

    assert root.text_content() == "Hello World"


def test_text_content_joins_inline_markup_without_space() -> None:
    root = parse_html("<p><b>안녕</b>하세요</p>")

    assert root.text_content() == "안녕하세요"


def test_text_content_keeps_source_space_around_inline_markup() -> None:
    root = parse_html("<p>안녕 <b>하세요</b> 여러분<i>!</i></p>")

    assert root.text_content() == "안녕 하세요 여러분!"


def test_text_content_separates_block_elements() -> None:
    root = parse_html("<div><p>첫째</p><p>둘째</p><ul><li>셋째</li><li>넷째</li></ul>다섯째<br>여섯째</div>")

    assert root.text_content() == "첫째 둘째 셋째 넷째 다섯째 여섯째"


def test_text_content_separates_adjacent_inline_siblings() -> None:
    assert parse_html("<nav><a>Home</a><a>About</a></nav>").text_content() == "Home About"
    assert parse_html("<p><span>서울</span><span>강남구</span></p>").text_content() == "서울 강남구"
    assert parse_html("<p><span>2021</span>년</p>").text_content() == "2021년"
    assert parse_html("<p><a>안녕</a>하세요</p>").text_content() == "안녕하세요"


def test_text_content_separates_legend() -> None:
    root = parse_html("<fieldset><legend>이름</legend><span>홍길동</span></fieldset>")

    assert root.text_content() == "이름 홍길동"


def test_text_content_collapses_whitespace() -> None:
    root = parse_html("<p>  안녕\n\n   <b> 하세요 </b>\t여러분  </p>")

    assert root.text_content() == "안녕 하세요 여러분"


def test_text_content_normalizes_to_nfc() -> None:
    decomposed = unicodedata.normalize("NFD", "한글")
    root = parse_html(f"<p>{decomposed}</p>")

    assert decomposed != "한글"
    assert root.text_content() == "한글"


def test_list_items_with_omitted_end_tags_stay_siblings() -> None:
    features = HTMLAnalyzer().analyze("<html><body><ul><li>A<li>B<li>C</ul></body></html>")

    assert features.content.lists == [["A", "B", "C"]]


def test_table_cells_with_omitted_end_tags_stay_siblings() -> None:
    features = HTMLAnalyzer().analyze("<html><body><table><tr><td>A<td>B<tr><td>C<td>D</table></body></html>")

    assert features.content.tables == [[["A", "B"], ["C", "D"]]]


def test_nested_list_item_does_not_close_outer_item() -> None:
    root = parse_html("<ul><li>A<ul><li>B</ul><li>C</ul>")
    outer = root.children[0]

    assert [child.tag for child in outer.children] == ["li", "li"]
    assert [child.tag for child in outer.children[0].children] == ["ul"]


def test_form_fields_are_collected_from_nested_elements() -> None:
    features = HTMLAnalyzer().analyze(
        '<html><body><form action="/send"><div class="row">'
        '<label>Email<input name="email"></label>'
        '<fieldset><textarea id="message"></textarea></fieldset>'
        '</div></form></body></html>'
    )

    assert features.structure.forms[0].fields == ["email", "message"]


def test_phone_pattern_matches_real_numbers() -> None:
    for number in ["02-1234-5678", "010-1234-5678", "+82 10 1234 5678", "(02) 1234-5678", "1588-1234"]:
        assert PHONE_RE.findall(number) == [number]


def test_phone_pattern_rejects_years_dates_and_zip_codes() -> None:
    for text in ["© 1994-2024 Acme Corp", "2024.09.07", "12345-6789", "480-88-03967"]:
        assert PHONE_RE.findall(text) == []


SOI = bytes([0xFF, 0xD8])
SOF0 = bytes([0xFF, 0xC0])
APP1 = bytes([0xFF, 0xE1])


def _jpeg(*segments: bytes) -> io.BytesIO:
    sof = SOF0 + struct.pack(">H", 17) + bytes([8]) + struct.pack(">HH", 240, 320) + bytes(10)
    return io.BytesIO(SOI + b"".join(segments) + sof)


def test_jpeg_dimensions_reads_past_markers_that_carry_no_length() -> None:
    """A standalone marker has no length field: mistaking one for a segment loses the size."""
    restarts = bytes([0xFF, 0xD0, 0xFF, 0xD1])
    padding = bytes([0xFF, 0xFF, 0xFF, 0xFF])
    app0 = bytes([0xFF, 0xE0]) + struct.pack(">H", 16) + b"x" * 14

    assert _jpeg_dimensions(_jpeg(restarts)) == (320, 240)
    assert _jpeg_dimensions(_jpeg(padding)) == (320, 240)
    assert _jpeg_dimensions(_jpeg(app0)) == (320, 240)


def test_jpeg_dimensions_gives_up_on_a_segment_that_cannot_advance() -> None:
    """A length below 2 would seek backwards, so the scan must stop instead."""
    for length in (0, 1):
        handle = io.BytesIO(SOI + APP1 + struct.pack(">H", length) + b"junk")
        assert _jpeg_dimensions(handle) == (None, None)


def test_semantic_business_facts_are_grounded_and_do_not_overwrite_extraction() -> None:
    baseline = HTMLAnalyzer().analyze(HTML)
    llm = FakeLLMClient(response='''{"site": {"brand": {"name": "Invented company"}}, "business": {"company_name": "Invented company", "address": "Invented address", "email": ["fake@example.org"], "phone": ["010-9999-0000"], "services": ["Service A", "Invented service"], "contact": ["fake@example.org"]}}''')

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(HTML)

    assert features.business.company_name == baseline.business.company_name
    assert "Invented company" not in features.site.brand.values()
    assert features.business.address == baseline.business.address
    assert features.business.email == baseline.business.email
    assert features.business.phone == baseline.business.phone
    assert "Service A" in features.business.services
    assert "Invented service" not in features.business.services
    assert "fake@example.org" not in features.business.contact


def test_semantic_scalar_facts_cannot_replace_even_source_backed_extracted_values() -> None:
    business = BusinessInfo(company_name="Original", address="Original address")

    merged = HTMLAnalyzer._merge_business_info(business, BusinessInfo(company_name="Other", address="Other address"), {"other", "other address"})

    assert merged.company_name == "Original"
    assert merged.address == "Original address"


def test_semantic_contacts_cannot_be_substrings_of_real_contacts() -> None:
    html = "<html><body><p>admin@example.org</p><p>010-1234-5678</p></body></html>"
    llm = FakeLLMClient(response='''{"business":{"email":["min@example.org"],"phone":["010-1234-567"],"contact":["min@example.org","010-1234-567","1234-5678","admin@example.org","010-1234-5678"]}}''')

    features = HTMLAnalyzer(llm_client=llm, analyzer_model="test-model").analyze(html)

    assert features.business.email == ["admin@example.org"]
    assert features.business.phone == ["010-1234-5678"]
    assert "min@example.org" not in features.business.contact
    assert "010-1234-567" not in features.business.contact
    assert "1234-5678" not in features.business.contact
    assert "admin@example.org" in features.business.contact
    assert "010-1234-5678" in features.business.contact


def test_email_pattern_is_linear_on_adversarial_input() -> None:
    import time

    from wra.analyzer.extractor import EMAIL_RE

    for text in ("a@" + "a" * 40000, "a" * 40000 + "@" + "a" * 40000, "a@" * 20000, "a@a." * 10000, "a" * 40000):
        started = time.perf_counter()
        EMAIL_RE.findall(text)
        assert time.perf_counter() - started < 0.5
    assert EMAIL_RE.findall("mail Sales.Team+x@sub.example.co.kr now") == ["Sales.Team+x@sub.example.co.kr"]


def test_analyzer_pairs_div_wrapped_definition_list_rows_with_span_units() -> None:
    features = HTMLAnalyzer().analyze(
        "<html><body><dl>"
        "<div><dt>최대 밝기</dt><dd>800<span>lm</span></dd></div>"
        "<div><dt>소비전력</dt><dd>11<span>W</span></dd></div>"
        "<div><dt>무게</dt><dd>1.9<span>kg</span></dd></div>"
        "</dl></body></html>"
    )

    assert features.content.lists == [["최대 밝기 — 800lm", "소비전력 — 11W", "무게 — 1.9kg"]]


def test_analyzer_carries_hangul_masthead_name_on_the_brand() -> None:
    html = (
        "<html><head><title>Intelligent Systems & Interaction Lab (ISI Lab)</title></head>"
        "<body><header>지능형 시스템 및 상호작용 연구실 (ISI Lab), 한백대학교 컴퓨터공학과</header></body></html>"
    )

    assert HTMLAnalyzer().analyze(html).site.brand == {"native_name": "지능형 시스템 및 상호작용 연구실"}


def test_analyzer_leaves_brand_untouched_without_a_hangul_pairing() -> None:
    html = "<html><head><title>Acme Corp</title></head><body><header>Acme Corp</header><p>우리는 훌륭한 연구실 (Other Lab)</p></body></html>"

    assert HTMLAnalyzer().analyze(html).site.brand == {}


def test_semantic_merge_keeps_the_extracted_native_brand_name() -> None:
    analyzer = HTMLAnalyzer()
    html = (
        "<html><head><title>Intelligent Systems & Interaction Lab (ISI Lab)</title></head>"
        "<body><header>지능형 시스템 및 상호작용 연구실 (ISI Lab)</header></body></html>"
    )
    features = analyzer.extract(html)

    analyzer._merge_semantic_analysis(features, {"site": {"type": "lab", "brand": {"voice": "calm"}}})

    assert features.site.brand == {"voice": "calm", "native_name": "지능형 시스템 및 상호작용 연구실"}


def test_self_closing_non_void_tags_do_not_swallow_following_text() -> None:
    root = parse_html('<div><script src="app.js" /><p>Visible text</p><svg><path d="M0 0"/><rect /></svg><p>After svg</p></div>')

    assert root.text_content() == "Visible text After svg"


def test_self_closing_slash_on_an_html_div_leaves_it_open() -> None:
    root = parse_html("<section><div/><p>Inside div</p></section><p>After</p>")

    div = root.children[0].children[0]
    assert div.tag == "div"
    assert [child.tag for child in div.children] == ["p"]


def test_self_closing_slash_inside_foreign_object_leaves_html_open() -> None:
    root = parse_html("<svg><foreignObject><div/><p>Inside</p></foreignObject></svg>")

    foreign = root.children[0].children[0]
    div = foreign.children[0]
    assert div.tag == "div"
    assert [child.tag for child in div.children] == ["p"]


def test_links_carry_their_aria_label_and_nearest_preceding_heading() -> None:
    features = HTMLAnalyzer().analyze(
        '<html><body><h1>Me</h1><a href="/me">GitHub</a><h3>DMW</h3><a href="/dmw" aria-label="DMW source">GitHub</a>'
        '<a href="/same" aria-label="GitHub">GitHub</a><a href="/title" title=" Token  repo ">GitHub</a></body></html>'
    )

    assert [(link.href, link.label, link.section) for link in features.content.links] == [
        ("/me", None, "Me"), ("/dmw", "DMW source", "DMW"), ("/same", None, "DMW"), ("/title", "Token repo", "DMW"),
    ]


def test_link_section_follows_the_enclosing_card_when_the_link_precedes_its_heading() -> None:
    from wra.validator.regression import misplaced_source_links

    html = (
        '<html><body><h2>Projects</h2><div><a href="https://github.com/me/dmw"><img src="a.png"></a><h3>DMW</h3></div>'
        '<div><a href="https://github.com/me/wra"><img src="b.png"></a><h3>WRA</h3></div>'
        '<div><h3>One</h3><h3>Two</h3><a href="https://github.com/me/two">t</a></div></body></html>'
    )
    features = HTMLAnalyzer().analyze(html)

    assert [(link.href, link.section) for link in features.content.links] == [
        ("https://github.com/me/dmw", "DMW"), ("https://github.com/me/wra", "WRA"), ("https://github.com/me/two", "Two"),
    ]
    assert misplaced_source_links(html, features) == set()


def test_repeated_subheading_does_not_become_the_link_section() -> None:
    cards = "".join(
        f'<article><div><h3>{title}</h3><p>d</p><div><h4>주요 기능</h4><ul><li>a</li></ul></div><div><h4>기술 스택</h4><ul><li>b</li></ul></div>'
        f'<a href="https://github.com/me/{repo}">g</a></div></article>'
        for title, repo in (("DMW", "dmw"), ("WRA", "WRA"), ("Token Monitor", "Token-Monitor"))
    )
    html = f'<html><body><h2>기술 스택</h2><ul><li>Python</li></ul><h2>프로젝트</h2>{cards}</body></html>'

    assert [link.section for link in HTMLAnalyzer().analyze(html).content.links] == ["DMW", "WRA", "Token Monitor"]

    all_repeated = "".join(f'<div><h4>기능</h4><h4>스택</h4><a href="https://github.com/me/{repo}">g</a></div>' for repo in ("a", "b"))

    assert [link.section for link in HTMLAnalyzer().analyze(f'<html><body>{all_repeated}</body></html>').content.links] == ["스택", "스택"]


def test_link_before_a_title_and_subtitle_belongs_to_that_card() -> None:
    from wra.validator.regression import find_regressions, misplaced_source_links

    dmw, wra = "https://github.com/me/dmw", "https://github.com/me/WRA"
    source = (
        f'<html><body><h2>Projects</h2><div><a href="{dmw}"><img src="a.png"></a><h3>DMW</h3><h4>Personal project</h4></div>'
        f'<div><a href="{wra}"><img src="b.png"></a><h3>WRA</h3><h4>Team project</h4></div></body></html>'
    )
    redesign = (
        f'<html><body><h2>Projects</h2><div><h3>DMW</h3><h4>Personal project</h4><a href="{dmw}">g</a></div>'
        f'<div><h3>WRA</h3><h4>Team project</h4><a href="{wra}">g</a></div></body></html>'
    )
    swapped = redesign.replace(dmw, "TMP").replace(wra, dmw).replace("TMP", wra)
    features = HTMLAnalyzer().analyze(source)

    assert [(link.href, link.section) for link in features.content.links] == [(dmw, "DMW"), (wra, "WRA")]
    assert misplaced_source_links(source, features) == set()
    assert misplaced_source_links(redesign, features) == set()
    assert misplaced_source_links(swapped, features) == {dmw, wra}
    assert find_regressions(redesign, None, swapped, None, features) != []


def test_repeated_subtitles_do_not_leak_between_cards() -> None:
    from wra.validator.regression import misplaced_source_links

    dmw, wra = "https://github.com/me/dmw", "https://github.com/me/WRA"
    source = (
        f'<html><body><h2>Projects</h2><div><a href="{dmw}"><img src="a.png"></a><h3>DMW</h3><h4>Stack</h4></div>'
        f'<div><a href="{wra}"><img src="b.png"></a><h3>WRA</h3><h4>Stack</h4></div></body></html>'
    )
    features = HTMLAnalyzer().analyze(source)
    swapped = source.replace(dmw, "TMP").replace(wra, dmw).replace("TMP", wra)

    assert misplaced_source_links(source, features) == set()
    assert misplaced_source_links(swapped, features) == {dmw, wra}


def test_footer_duplicates_do_not_hide_a_misplaced_link() -> None:
    from wra.validator.regression import misplaced_source_links

    dmw, wra = "https://github.com/me/dmw", "https://github.com/me/WRA"
    source = f'<html><body><div><h3>DMW</h3><a href="{dmw}">g</a></div><div><h3>WRA</h3><a href="{wra}">g</a></div></body></html>'
    features = HTMLAnalyzer().analyze(source)
    footer = f'<footer><a href="{dmw}">d</a><a href="{wra}">w</a></footer>'
    shifted = f'<html><body><div><h3>DMW</h3><a href="{wra}">g</a></div><div><h3>WRA</h3><a href="{dmw}">g</a></div>{footer}</body></html>'
    correct = source.replace("</body>", f"{footer}</body>")

    assert misplaced_source_links(shifted, features) == {dmw, wra}
    assert misplaced_source_links(correct, features) == set()


def test_an_unrelated_source_heading_nested_under_the_section_does_not_misplace_a_link() -> None:
    from wra.validator.regression import misplaced_source_links

    mail = "mailto:hello@example.com"
    source = f'<html><body><h1>Hi</h1><h2>Contact</h2><a href="{mail}">m</a><h3>Email</h3><p>about email</p></body></html>'
    features = HTMLAnalyzer().analyze(source)

    assert misplaced_source_links(f'<h2>Contact</h2><div><h3>Email</h3><a href="{mail}">m</a></div>', features) == set()
    assert misplaced_source_links(f'<h2>Contact</h2><a href="{mail}">m</a><h2>Email</h2>', features) == set()


def test_extract_content_survives_a_superscript_digit_heading_tag() -> None:
    from wra.analyzer.extractor import extract_content

    assert extract_content(parse_html("<html><body><h²>x</h²><h2>y</h2></body></html>")).headings[-1].text == "y"


def test_a_section_heading_under_an_unchecked_parent_still_competes() -> None:
    from wra.validator.regression import misplaced_source_links

    mail = "mailto:hello@example.com"
    source = f'<html><body><h1>Jane</h1><section><h2>About</h2><p>x</p></section><section><h2>Contact</h2><a href="{mail}">m</a></section></body></html>'
    features = HTMLAnalyzer().analyze(source)
    candidate = f'<header><h1>Jane</h1></header><main><section><h2>About</h2><a href="{mail}">m</a></section><section><h2>Contact</h2><p>x</p></section></main>'

    assert misplaced_source_links(source, features) == set()
    assert misplaced_source_links(candidate, features) == {mail}


def test_a_subtitle_promoted_to_the_section_level_stays_neutral() -> None:
    from wra.validator.regression import misplaced_source_links

    dmw = "https://github.com/me/dmw"
    source = f'<html><body><article><h3>DMW</h3><a href="{dmw}">g</a><h4>Stack</h4></article></body></html>'
    features = HTMLAnalyzer().analyze(source)

    assert misplaced_source_links(f'<article><h3>DMW</h3><h3>Stack</h3><a href="{dmw}">g</a></article>', features) == set()
