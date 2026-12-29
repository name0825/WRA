import pytest

from html.parser import HTMLParser
from pathlib import Path

from test_generator import FakeLLMClient, make_spec

from wra.core.models import FeatureModel, Framework, FrameworkConfig
from wra.generator.generator import HTMLGenerator
from wra.generator.theme_tokens import DEFAULT_TOKENS, drop_self_referencing_tokens, ensure_theme_skeleton, resolved_tokens

BARE = '<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><title>t</title><style>h1{margin:0}</style></head><body><main><h1>x</h1></main></body></html>'
BOOTSTRAP = Framework(name="Bootstrap", cdn="https://cdn.example/bootstrap.min.css", tag="link")


def _spec(**colors):
    spec = make_spec("Bootstrap")
    for field, value in colors.items():
        setattr(spec.design.color_system, field, value)
    return spec


def test_an_unusable_designer_value_falls_back_to_the_preset_and_a_usable_one_wins() -> None:
    spec = _spec(background="light airy cream", primary="#112233")
    spec.design.typography.heading = "A bold geometric sans for headlines and more"
    spec.design.typography.body = "Pretendard"

    tokens = resolved_tokens(spec)

    assert tokens["--color-bg"] == DEFAULT_TOKENS["--color-bg"]
    assert tokens["--color-primary"] == "#112233"
    assert tokens["--font-heading"] == DEFAULT_TOKENS["--font-heading"]
    assert tokens["--font-body"] == "Pretendard, sans-serif"


def test_a_colour_with_prose_after_it_resolves_to_the_literal_it_starts_with() -> None:
    spec = _spec(
        background="#F5F6F4 — warm mineral-paper neutral tinted toward cream",
        accent="#C3BBDD lavender, #BBDDDD mint, #DDC3BB peach: the three source colours",
        text="#231C35, deep aubergine ink for body text; #F8F6FB on the dark contact sheet",
    )

    tokens = resolved_tokens(spec)

    assert tokens["--color-bg"] == "#F5F6F4"
    assert tokens["--color-accent"] == "#C3BBDD"
    assert tokens["--color-text"] == "#231C35"


def test_a_font_with_prose_after_it_resolves_to_its_family_names_and_a_generic() -> None:
    spec = _spec()
    spec.design.typography.heading = "Noto Serif KR with system Korean serif fallbacks, preserving the source's editorial serif presence"
    spec.design.typography.body = "Noto Sans KR with Pretendard and system Korean sans-serif fallbacks, keeping body text plain"

    tokens = resolved_tokens(spec)

    assert tokens["--font-heading"] == '"Noto Serif KR", serif'
    assert tokens["--font-body"] == '"Noto Sans KR", sans-serif'

    spec.design.typography.heading = "Noto Serif KR, inherited from the source and now given one clear job: headings"

    assert resolved_tokens(spec)["--font-heading"] == '"Noto Serif KR", serif'

    spec.design.typography.heading = "Noto Sans KR 700, 한글 기준 자간 0em (네거티브 트래킹 없음)"

    assert resolved_tokens(spec)["--font-heading"] == '"Noto Sans KR", sans-serif'


def test_prose_without_a_font_name_or_a_single_colour_literal_falls_back_to_the_preset() -> None:
    spec = _spec(background="warm paper tone", primary="warm paper with #112233 and #445566")
    spec.design.typography.heading = "a sturdy serif for headings"

    tokens = resolved_tokens(spec)

    assert tokens["--color-bg"] == DEFAULT_TOKENS["--color-bg"]
    assert tokens["--color-primary"] == DEFAULT_TOKENS["--color-primary"]
    assert tokens["--font-heading"] == DEFAULT_TOKENS["--font-heading"]


@pytest.mark.parametrize("font", ["Use Noto Serif KR for headings and titles", "Headings: Noto Serif KR with system fallbacks, bold"])
def test_leading_prose_is_never_taken_for_a_font_name(font: str) -> None:
    spec = _spec()
    spec.design.typography.heading = font

    assert resolved_tokens(spec)["--font-heading"] == DEFAULT_TOKENS["--font-heading"]


def test_an_extracted_colour_function_needs_numeric_arguments_and_names_lose_extra_spaces() -> None:
    spec = _spec(background="rgb(var(--x), 0, 0) warm paper", accent="hsl(210deg 40% 20% / 0.5) deep ink")
    spec.design.typography.heading = "Noto   Serif  KR with system fallbacks, preserving the editorial presence"

    tokens = resolved_tokens(spec)

    assert tokens["--color-bg"] == DEFAULT_TOKENS["--color-bg"]
    assert tokens["--color-accent"] == "hsl(210deg 40% 20% / 0.5)"
    assert tokens["--font-heading"] == '"Noto Serif KR", serif'


@pytest.mark.parametrize("heading, body, expected", [
    ("'JetBrains Mono', monospace", "Pretendard", "'JetBrains Mono', Consolas, Menlo, \"Pretendard\", \"Apple SD Gothic Neo\", \"Malgun Gothic\", monospace"),
    ("'JetBrains Mono', Consolas, monospace", "'Noto Sans KR', sans-serif", "'JetBrains Mono', Consolas, Menlo, \"Noto Sans KR\", \"Apple SD Gothic Neo\", \"Malgun Gothic\", monospace"),
    ("'JetBrains Mono', monospace", "Pretendard 400", "'JetBrains Mono', Consolas, Menlo, \"Pretendard\", \"Apple SD Gothic Neo\", \"Malgun Gothic\", monospace"),
    ("'JetBrains Mono', monospace", "Noto Sans KR 400, 17px", "'JetBrains Mono', Consolas, Menlo, \"Noto Sans KR\", \"Apple SD Gothic Neo\", \"Malgun Gothic\", monospace"),
    ("'JetBrains Mono', monospace", "Pretendard (400)", "'JetBrains Mono', Consolas, Menlo, \"Pretendard\", \"Apple SD Gothic Neo\", \"Malgun Gothic\", monospace"),
    ("'Nanum Gothic Coding', monospace", "Pretendard", "'Nanum Gothic Coding', monospace"),
    ("'JetBrains Mono', monospace", "Inter, sans-serif", "'JetBrains Mono', monospace"),
    ("Inter, sans-serif", "Pretendard", "Inter, sans-serif"),
])
def test_a_monospace_stack_gets_a_hangul_fallback_from_the_body_family(heading: str, body: str, expected: str) -> None:
    spec = _spec()
    spec.design.typography.heading = heading
    spec.design.typography.body = body

    assert resolved_tokens(spec)["--font-heading"] == expected


def test_the_skeleton_carries_tokens_and_a_base_layer_ahead_of_the_authors_style() -> None:
    page, repairs = ensure_theme_skeleton(BARE, make_spec())

    assert repairs
    assert '<style id="wra-theme" data-wra-repair="skeleton">' in page
    assert "--color-bg:#fff" in page and "body{background:var(--color-bg)" in page and "a{color:var(--color-primary)}" in page
    assert "--bs-body-bg" not in page
    assert page.index("wra-theme") < page.index("h1{margin:0}")


def test_bootstrap_pages_bridge_the_framework_variables_to_the_tokens() -> None:
    page, _ = ensure_theme_skeleton(BARE, _spec(background="#102030"))

    assert "--bs-body-bg:var(--color-bg)" in page
    assert "--bs-link-color:var(--color-primary)" in page
    assert "--color-bg:#102030" in page


def test_the_skeleton_is_idempotent_and_refreshes_a_stale_block() -> None:
    once, _ = ensure_theme_skeleton(BARE, make_spec())
    again, repairs = ensure_theme_skeleton(once, make_spec())
    assert again == once and repairs == []

    stale = once.replace("--color-bg:#fff", "--color-bg:#abcdef")
    refreshed, repairs = ensure_theme_skeleton(stale, make_spec())
    assert refreshed == once and repairs
    assert once.count("wra-theme") == 1


def test_it_sits_after_a_cdn_framework_sheet_and_before_local_and_inline_styles() -> None:
    html = '<html><head><link rel="stylesheet" href="https://cdn.example/bootstrap.min.css"><link rel="stylesheet" href="style.css"><style>p{}</style></head><body></body></html>'

    page, _ = ensure_theme_skeleton(html, make_spec())

    assert page.index("bootstrap.min.css") < page.index("wra-theme") < page.index('href="style.css"') < page.index("p{}")


def test_a_head_without_author_css_gets_it_before_the_closing_tag_and_headless_markup_is_left_alone() -> None:
    page, _ = ensure_theme_skeleton("<html><head><title>t</title></head><body></body></html>", make_spec())
    assert page.index("wra-theme") < page.index("</head>")

    assert ensure_theme_skeleton("<p>fragment</p>", make_spec()) == ("<p>fragment</p>", [])


def test_a_generated_bare_bootstrap_page_comes_out_themed(tmp_path: Path) -> None:
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    bare = '<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>t</title></head><body><main><h1>x</h1></main></body></html>'
    generator = HTMLGenerator(FakeLLMClient(bare), "m", FrameworkConfig(css=[BOOTSTRAP]), prompt)

    html = generator.generate(FeatureModel(), _spec(background="#102030"))

    assert html.count('id="wra-theme"') == 1
    assert "--bs-body-bg:var(--color-bg)" in html
    assert html.index("bootstrap.min.css") < html.index("wra-theme")


def test_self_referencing_tokens_are_dropped():
    page = "<style>/* --a: var(--a) */\n:root{--color-bg: var(--color-bg);--b:var( --b , var(--c)) !important;\n --d: var(--e); content: '--f: var(--f)'}</style><style>@media print{.x{--g:var(--g)}}.y{--h:var(--h)}</style>"
    cleaned, repairs = drop_self_referencing_tokens(page)
    assert cleaned == "<style>/* --a: var(--a) */\n:root{\n --d: var(--e); content: '--f: var(--f)'}</style><style>@media print{.x{}}.y{}</style>"
    assert [repair.split()[-1] for repair in repairs] == ["--color-bg", "--b", "--g", "--h"]


@pytest.mark.parametrize("page", [
    "<style>@theme inline{--color-bg: var(--color-bg);}</style>",
    "<style type=\"text/tailwindcss\">@theme{@keyframes k{to{--a:var(--a)}}}</style>",
    "<style data-wra-repair=\"theme\">:root{--a: var(--a)}</style>",
    "<style>:root{--a: var(--b);--b: var(--a);--c: var(--c) var(--d);--e: var(--e-x)}</style>",
    "<!-- <style>:root{--a: var(--a)}</style> --><p>--a: var(--a)</p>",
])
def test_other_declarations_are_left_alone(page):
    assert drop_self_referencing_tokens(page) == (page, [])


@pytest.mark.parametrize("value,expected", [
    ("Pretendard Variable, 본문 17px, 행간 1.6", '"Pretendard Variable", sans-serif'),
    ("Pretendard Variable, sans-serif, 본문 17px, 행간 1.6", '"Pretendard Variable", sans-serif'),
    ("Exo 2", '"Exo 2", sans-serif'),
    ("Source Sans 3, sans-serif", '"Source Sans 3", sans-serif'),
    ("Source Serif 4", '"Source Serif 4", serif'),
    ("Pretendard, 제목 굵게", '"Pretendard", sans-serif'),
    ("본문 Pretendard 17px", DEFAULT_TOKENS["--font-body"]),
    ("Pretendard Variable, sans-serif", "Pretendard Variable, sans-serif"),
    ('"Exo 2", -apple-system, sans-serif', '"Exo 2", -apple-system, sans-serif'),
    ("var(--font-sans), sans-serif", "var(--font-sans), sans-serif"),
    ("나눔고딕", "나눔고딕, sans-serif"),
    ("맑은 고딕, sans-serif", "맑은 고딕, sans-serif"),
])
def test_a_font_value_is_kept_only_when_it_is_valid_css(value: str, expected: str) -> None:
    spec = _spec()
    spec.design.typography.body = value
    assert resolved_tokens(spec)["--font-body"] == expected


@pytest.mark.parametrize("background,dark", [("#000", True), ("#102030", True), ("rgb(20, 20, 20)", True), ("#ffffff", False), ("#808080", False)])
def test_a_dark_background_declares_a_dark_colour_scheme(background: str, dark: bool) -> None:
    page, _ = ensure_theme_skeleton(BARE, _spec(background=background))

    assert ("color-scheme:dark;" in page) is dark


@pytest.mark.parametrize("css", [":root{color-scheme:light dark}", "html{ color-scheme : light }"])
def test_an_authored_colour_scheme_is_not_overridden(css: str) -> None:
    page, _ = ensure_theme_skeleton(BARE.replace("h1{margin:0}", css), _spec(background="#000"))

    assert "color-scheme:dark;" not in page


def test_a_colour_scheme_media_query_or_comment_is_not_an_authored_colour_scheme() -> None:
    css = "/* color-scheme: light */@media (prefers-color-scheme: dark){p{margin:0}}"

    page, _ = ensure_theme_skeleton(BARE.replace("h1{margin:0}", css), _spec(background="#000"))

    assert "color-scheme:dark;" in page


def test_a_rerun_keeps_the_dark_scheme_and_drops_it_when_the_design_turns_light() -> None:
    dark, _ = ensure_theme_skeleton(BARE, _spec(background="#000"))
    assert ensure_theme_skeleton(dark, _spec(background="#000")) == (dark, [])

    light, repairs = ensure_theme_skeleton(dark, _spec(background="#fff"))
    assert repairs and "color-scheme" not in light


@pytest.mark.parametrize("extra", [
    '<meta name="color-scheme" content="light dark">',
    '<style>[data-theme="light"]{--color-bg:#fff}</style>',
    "<style>:root.light-mode{ --color-bg: #fff }</style>",
    "<style>@media screen{body.light{--color-bg:#fff}}</style>",
    "<script>document.documentElement.style.colorScheme = 'light';</script>",
    "<script>root.style.setProperty('color-scheme', mode)</script>",
])
def test_an_author_controlled_scheme_is_not_overridden(extra: str) -> None:
    page, _ = ensure_theme_skeleton(BARE.replace("</head>", f"{extra}</head>"), _spec(background="#000"))

    assert "color-scheme:dark;" not in page


@pytest.mark.parametrize("extra", [
    "<style>:root{--color-bg:#000}</style>",
    "<style>.card{--color-bg:#111}.highlight{--color-bg:#222}</style>",
    "<style>.dark{color:#eee}</style>",
    '<!-- <meta name="color-scheme" content="light"> -->',
])
def test_a_plain_token_declaration_is_not_a_theme_toggle(extra: str) -> None:
    page, _ = ensure_theme_skeleton(BARE.replace("</head>", f"{extra}</head>"), _spec(background="#000"))

    assert "color-scheme:dark;" in page


@pytest.mark.parametrize("css", [
    "@media (prefers-color-scheme:light){:root{--color-bg:#fff}}",
    "@media (prefers-color-scheme: light){ body{background:#fff} }",
    "html.light body{background:#fff}",
    ':root[data-theme="light"]{background-color:#fff}',
    ".light-mode .card{background:#fff}",
])
def test_a_rule_that_can_turn_the_page_light_is_author_controlled(css: str) -> None:
    page, _ = ensure_theme_skeleton(BARE.replace("h1{margin:0}", css), _spec(background="#000"))

    assert "color-scheme:dark;" not in page


@pytest.mark.parametrize("css", [
    ".light-card{background:#fff}",
    ".theme-badge{background:#fff}",
    ".light-card p{background:#fff}",
    "body .dark{background:#111}",
    "@media (prefers-color-scheme:light){.card{background:#fff}}",
])
def test_a_component_background_is_not_a_theme_toggle(css: str) -> None:
    page, _ = ensure_theme_skeleton(BARE.replace("h1{margin:0}", css), _spec(background="#000"))

    assert "color-scheme:dark;" in page


class _LiveThemes(HTMLParser):
    count = 0

    def handle_starttag(self, tag, attrs):
        self.count += tag == "style" and dict(attrs).get("id") == "wra-theme"

    @classmethod
    def of(cls, page: str) -> int:
        parser = cls()
        parser.feed(page)
        return parser.count


@pytest.mark.parametrize("head", [
    '<style>/* injected by WRA as <style id="wra-theme" data-wra-repair="skeleton"> */ h1{margin:0}</style>',
    '<!-- theme here: <style id="wra-theme"> --><style>h1{margin:0}</style>',
    '<!-- theme here: <style id="wra-theme">:root{--color-bg:#abc}</style> --><style>h1{margin:0}</style>',
    '<!-- the theme goes before </head> --><title>t</title>',
    '<noscript><style>.r{opacity:1}</style></noscript><style>h1{margin:0}</style>',
    '<script>const s = \'<style id="wra-theme"></style>\';</script><style>h1{margin:0}</style>',
])
def test_theme_text_inside_a_comment_does_not_swallow_the_block(head: str) -> None:
    html = f"<html><head>{head}</head><body><h1>x</h1></body></html>"

    page, repairs = ensure_theme_skeleton(html, make_spec())

    assert repairs and _LiveThemes.of(page) == 1
    start = page.index('<style id="wra-theme" data-wra-repair="skeleton">\n')
    assert page.count("<noscript>", 0, start) == page.count("</noscript>", 0, start)
    assert page[:start] + page[page.index("</style>\n", start) + len("</style>\n"):] == html
    assert ensure_theme_skeleton(page, make_spec()) == (page, [])


def test_a_live_block_is_replaced_in_place_when_a_comment_mentions_it_first() -> None:
    before = '<html><head><!-- <style id="wra-theme"> --><title>t</title>'
    after = "<style>h1{margin:0}</style></head><body></body></html>"

    page, _ = ensure_theme_skeleton(f'{before}<style id="wra-theme">:root{{--color-bg:#abc}}</style>{after}', make_spec())

    assert page.startswith(f'{before}<style id="wra-theme" data-wra-repair="skeleton">') and page.endswith(f"</style>{after}")
    assert "#abc" not in page


def test_an_authored_scheme_after_a_theme_comment_is_still_seen() -> None:
    html = '<html><head><style>/* <style id="wra-theme"> */ :root{color-scheme:light}</style></head><body></body></html>'

    page, _ = ensure_theme_skeleton(html, _spec(background="#102030"))

    assert "color-scheme:dark" not in page


@pytest.mark.parametrize("value,expected", [
    ('"Noto Sans KR 400", sans-serif', '"Noto Sans KR", sans-serif'),
    ("'Noto Sans KR 400'", "'Noto Sans KR', sans-serif"),
    ('"Pretendard 600", "Noto Sans KR 400", sans-serif', '"Pretendard", "Noto Sans KR", sans-serif'),
    ('"Inter 400 700", sans-serif', '"Inter", sans-serif'),
    ("Noto Sans KR 400 700", '"Noto Sans KR", sans-serif'),
    ('"Source Sans 3", sans-serif', '"Source Sans 3", sans-serif'),
    ('"Source Sans 3 600", sans-serif', '"Source Sans 3", sans-serif'),
])
def test_a_weight_inside_a_family_name_is_dropped(value: str, expected: str) -> None:
    spec = _spec()
    spec.design.typography.body = value
    assert resolved_tokens(spec)["--font-body"] == expected
