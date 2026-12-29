import importlib.util
import time
from pathlib import Path

import pytest

from wra.core.defects import MAX_FINDING_CHARS, defect_key
from wra.core.models import Content, FeatureModel, SourceAssets, StyleDigest
from wra.designer.schema import ColorSystem, Design, DesignSpec
from wra.validator.craft import OBSERVATION_CRAFT_RULES, REFINABLE_CRAFT_RULES, CraftIssue, _refinable_finding, find_craft_issues, find_craft_observations, find_heading_level_skips, find_refinable_craft_defects


def _rules(html: str, features: FeatureModel | None = None) -> set[str]:
    return {issue.rule for issue in find_craft_issues(html, features)}


def _features(paragraphs: list[str] | None = None, palette: list[str] | None = None) -> FeatureModel:
    return FeatureModel(
        content=Content(paragraphs=paragraphs or []),
        source_assets=SourceAssets(styles=StyleDigest(palette=palette or [])),
    )


def _style(css: str, body: str = "") -> str:
    return f"<html><head><style>{css}</style></head><body>{body}</body></html>"


def test_transition_all_positive_and_negative() -> None:
    assert "transition-all" in _rules(_style("a { transition: all .3s ease; }"))
    assert "transition-all" not in _rules(_style("a { transition: color .3s ease; }"))


def test_outline_removed_positive_and_negative() -> None:
    assert "outline-removed" in _rules(_style("button { outline: none; }"))
    assert "outline-removed" in _rules(_style("button { outline: 0; }"))
    assert "outline-removed" not in _rules(_style("button { outline: none; } button:focus-visible { outline: 2px solid red; }"))
    assert "outline-removed" not in _rules(_style("button { outline: 0.5px solid red; }"))
    assert "outline-removed" in _rules(_style("a:focus-visible { outline: 2px solid red; } input { outline: none; }"))
    assert "outline-removed" in _rules(_style("input { outline: none; border: 1px solid #ccc; }"))
    assert "outline-removed" in _rules(_style("input { outline-style: none; } input:focus { color: red; }"))
    assert "outline-removed" not in _rules(_style("input:focus { outline: none; box-shadow: 0 0 0 3px blue; }"))
    assert "outline-removed" not in _rules(_style(".f input { outline: 0; } .f input:focus { border-color: blue; }"))
    assert "outline-removed" not in _rules(_style("a, .btn { outline: none; } :focus-visible { outline: 2px solid; }"))
    assert "outline-removed" not in _rules(_style("button.x { outline: none; } :where(a, button):focus-visible { box-shadow: 0 0 0 2px red; }"))
    assert "outline-removed" not in _rules(_style(".search input { outline: none; } .search:focus-within { box-shadow: 0 0 0 2px red; }"))
    assert "outline-removed" not in _rules(_style("a:focus:not(:focus-visible) { outline: none; }"))
    assert "outline-removed" in _rules(_style(":focus-visible { outline: 2px solid; } .nav a:focus-visible { outline: none; color: red; }"))
    assert "outline-removed" in _rules(_style(":focus-visible { outline: 2px solid; } .btn { outline: none; }"))


def test_zoom_disabled_positive_and_negative() -> None:
    assert "zoom-disabled" in _rules('<meta name="viewport" content="width=device-width, user-scalable=no">')
    assert "zoom-disabled" in _rules('<meta name="viewport" content="width=device-width, maximum-scale=1">')
    assert "zoom-disabled" not in _rules('<meta name="viewport" content="width=device-width, initial-scale=1">')


def test_img_no_dimensions_positive_and_negative() -> None:
    assert "img-no-dimensions" in _rules('<img src="a.png" width="10">')
    assert "img-no-dimensions" not in _rules('<img src="a.png" width="10" height="10">')
    assert "img-no-dimensions" not in _rules('<img src="a.png" style="aspect-ratio: 4 / 3">')
    assert "img-no-dimensions" not in _rules('<style>img { aspect-ratio: 1; }</style><img src="a.png">')


def test_clickable_non_control_positive_and_negative() -> None:
    assert "clickable-non-control" in _rules('<div onclick="go()">x</div>')
    assert "clickable-non-control" in _rules('<span role="button">x</span>')
    assert "clickable-non-control" not in _rules('<span role="button" tabindex="0">x</span>')
    assert "clickable-non-control" not in _rules('<button onclick="go()">x</button>')


def test_emoji_icon_positive_negative_and_source_exemption() -> None:
    html = "<button>\U0001F680 Launch</button>"
    assert "emoji-icon" in _rules(html)
    assert "emoji-icon" not in _rules("<button>Launch</button>")
    assert "emoji-icon" not in _rules("<p>\U0001F680 Launch</p>")
    assert "emoji-icon" not in _rules(html, _features(paragraphs=["Ready \U0001F680"]))


def test_tailwind_violet_positive_negative_and_palette_exemption() -> None:
    css = "a { color: #6366F1; }"
    assert "tailwind-violet" in _rules(_style(css))
    assert "tailwind-violet" not in _rules(_style("a { color: #123456; }"))
    assert "tailwind-violet" not in _rules(_style(css), _features(palette=["--brand: #6366f1"]))
    assert "tailwind-violet" not in _rules(_style("a { color: #63f; }"), _features(palette=["#6633ff x3"]))


def test_purple_blue_gradient_positive_negative_and_palette_exemption() -> None:
    css = "div { background: linear-gradient(135deg, #8000ff, #0066ff); }"
    assert "purple-blue-gradient" in _rules(_style(css))
    assert "purple-blue-gradient" in _rules(_style("div { background: radial-gradient(rgb(128, 0, 255), rgba(0, 102, 255, .5)); }"))
    assert "purple-blue-gradient" not in _rules(_style("div { background: linear-gradient(#ff0000, #0066ff); }"))
    assert "purple-blue-gradient" not in _rules(_style("div { background: linear-gradient(#8000ff, #ff0000); }"))
    assert "purple-blue-gradient" not in _rules(_style(css), _features(palette=["#8000ff x2"]))


def _sprawl_css(count: int) -> str:
    return " ".join(f".c{i} {{ color: #{i:02x}{i:02x}{i:02x}; }}" for i in range(1, count + 1))


def test_hex_sprawl_positive_negative_root_and_palette_exemption() -> None:
    assert "hex-sprawl" in _rules(_style(_sprawl_css(13)))
    assert "hex-sprawl" not in _rules(_style(_sprawl_css(12)))
    root_css = ":root { " + " ".join(f"--c{i}: #{i:02x}{i:02x}{i:02x};" for i in range(1, 20)) + " }"
    assert "hex-sprawl" not in _rules(_style(root_css))
    palette = [f"#{i:02x}{i:02x}{i:02x}" for i in range(1, 4)]
    assert "hex-sprawl" not in _rules(_style(_sprawl_css(13)), _features(palette=palette))


def test_hex_sprawl_ignores_hex_looking_selectors_and_nested_media() -> None:
    css = "#add, #fade { margin: 0; } @media (min-width: 600px) { :root { --a: #111111; --b: #222222; } }"
    assert "hex-sprawl" not in _rules(_style(css + _sprawl_css(12)))


def test_heavy_blur_positive_and_negative() -> None:
    assert "heavy-blur" in _rules(_style("div { backdrop-filter: blur(20px); }"))
    assert "heavy-blur" in _rules(_style("div { filter: blur(1rem); }"))
    assert "heavy-blur" not in _rules(_style("div { backdrop-filter: blur(8px); }"))
    assert "heavy-blur" not in _rules(_style("div { filter: blur(0.25rem); }"))


def test_placeholder_copy_positive_negative_and_source_exemption() -> None:
    assert "placeholder-copy" in _rules("<p>Lorem ipsum dolor</p>")
    assert "placeholder-copy" in _rules("<p>Welcome to Acme Corp</p>")
    assert "placeholder-copy" not in _rules("<p>Welcome to the acme of design</p>")
    assert "placeholder-copy" not in _rules("<script>var s = 'John Doe';</script><p>Hello</p>")
    assert "placeholder-copy" not in _rules("<p>Welcome to Acme Corp</p>", _features(paragraphs=["Acme Corp since 1990"]))


def test_arrow_suffix_positive_negative_and_source_exemption() -> None:
    assert "arrow-suffix" in _rules('<a href="#">Learn more &rarr;</a>')
    assert "arrow-suffix" in _rules("<button>Go -&gt;</button>")
    assert "arrow-suffix" not in _rules('<a href="#">Learn more</a>')
    assert "arrow-suffix" not in _rules("<p>Learn more →</p>")
    assert "arrow-suffix" not in _rules('<a href="#">Learn more →</a>', _features(paragraphs=["Learn more →"]))


def test_middot_meta_positive_negative_and_source_exemption() -> None:
    assert "middot-meta" in _rules("<div>Design · Build · Ship</div>")
    assert "middot-meta" in _rules("<small>Design • Build • Ship</small>")
    assert "middot-meta" not in _rules("<div>Design · Build</div>")
    assert "middot-meta" not in _rules("<div>Design · Build · Ship</div>", _features(paragraphs=["Design · Build · Ship"]))


def test_middot_meta_is_limited_to_meta_contexts_and_short_nodes() -> None:
    line = "Design · Build · Ship"
    long = line + " and a sentence that keeps going" * 3
    for flagged in (f"<header><p>{long}</p></header>", f"<footer><ul><li>{line}</li></ul></footer>", f'<p class="hero-meta">{line}</p>', f"<p>x<div>{line}</div>"):
        assert "middot-meta" in _rules(flagged)
    for body in (f"<p>{line}</p>", f"<ul><li><span>{line}</span></li></ul>", f"<div>{long}</div>", '<div class="metallic"><p>a · b · c</p></div>', "<div>기획·디자인·개발</div>"):
        assert "middot-meta" not in _rules(body)


def test_img_no_dimensions_is_decided_per_image() -> None:
    assert "img-no-dimensions" in _rules('<style>.video { aspect-ratio: 16 / 9; }</style><img src="a.png">')
    assert "img-no-dimensions" not in _rules('<style>.card img { aspect-ratio: 1; }</style><div class="card"><img src="a.png"></div>')
    for css in (".card img { height: 4rem; }", "img.hero { height: 4rem; }", "* { height: 4rem; }", ".x::after { height: 4rem; }"):
        assert "img-no-dimensions" in _rules(f'<style>{css}</style><img class="x" src="a.png">')


def test_img_no_dimensions_honours_framework_utilities_only_with_the_framework() -> None:
    tailwind = '<script src="https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4"></script>'
    bootstrap = '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css">'
    assert "img-no-dimensions" not in _rules(tailwind + '<img class="md:h-48" src="a.png">')
    assert "img-no-dimensions" not in _rules(tailwind + '<img class="aspect-video" src="a.png">')
    assert "img-no-dimensions" not in _rules(bootstrap + '<div class="ratio ratio-16x9"><img src="a.png"></div>')
    assert "img-no-dimensions" in _rules(tailwind + '<img class="h-auto w-full" src="a.png">')
    assert "img-no-dimensions" in _rules(bootstrap + '<img class="img-fluid" src="a.png">')
    assert "img-no-dimensions" in _rules('<img class="h-48" src="a.png">')


def test_emoji_and_arrow_named_by_aria_label_are_informative() -> None:
    assert "emoji-icon" not in _rules('<a href="#"><span role="img" aria-label="전화">\U0001F4DE</span> 010</a>')
    assert "emoji-icon" not in _rules('<button aria-label="Theme">\U0001F319</button>')
    assert "emoji-icon" in _rules('<button aria-label="Rocket launch">\U0001F680 Launch</button>')
    assert "emoji-icon" in _rules('<nav aria-label="Main"><a href="#">\U0001F4DE 010</a></nav>')
    assert "emoji-icon" in _rules('<a href="#"><span aria-hidden="true">\U0001F4DE</span> 010</a>')
    assert "arrow-suffix" in _rules('<a href="#" aria-label="View project">View →</a>')
    assert "arrow-suffix" not in _rules('<a href="#">View <span role="img" aria-label="next">→</span></a>')
    assert "arrow-suffix" not in _rules('<a href="#" aria-label="Next">→</a>')
    assert "arrow-suffix" in _rules('<a href="#">→</a>')
    assert "emoji-icon" in _rules('<button>\U0001F319</button>')
    assert "emoji-icon" not in _rules('<button title="Theme">\U0001F319</button>')
    assert "arrow-suffix" in _rules('<nav aria-label="Main"><a href="#">Next →</a></nav>')


def test_clickable_role_button_needs_keyboard_access_and_a_name() -> None:
    for operable in (
        '<div role="button" tabindex="0" onclick="go()" onkeydown="go()">Go</div>',
        '<div role="button" tabindex="0" aria-label="Close"></div>',
        '<div role="button" tabindex="0"><img src="a.png" alt="Close" width="1" height="1"></div>',
    ):
        assert "clickable-non-control" not in _rules(operable)
    for broken in (
        '<div role="button" tabindex="0" onclick="go()">Go</div>',
        '<div role="button" tabindex="0"><span></span></div>',
        '<div role="button" tabindex="-1">Go</div>',
        '<div tabindex="0" onclick="go()" onkeydown="go()">Go</div>',
    ):
        assert "clickable-non-control" in _rules(broken)


def test_design_and_user_palette_exempt_violet_and_gradient() -> None:
    violet = _style("a { color: #6366f1; } div { background: linear-gradient(#8000ff, #0066ff); }")
    assert _rules(violet) == {"tailwind-violet", "purple-blue-gradient"}
    assert {issue.rule for issue in find_craft_issues(violet, user_palette=["#6366F1", "#8000ff"])} == set()
    spec = DesignSpec.model_construct(design=Design.model_construct(color_system=ColorSystem(
        background="#fff", surface="#fff", text="#000", muted_text="#333", primary="#6366f1", accent="#8000ff (violet)")))
    assert find_craft_issues(violet, design_spec=spec) == []
    assert {issue.rule for issue in find_craft_issues(violet, user_palette=["#123456"])} == {"tailwind-violet", "purple-blue-gradient"}


def test_issues_are_capped_per_rule_and_deduplicated() -> None:
    html = "".join(f'<div onclick="f{i}()">x</div>' for i in range(9)) + '<div onclick="f0()">x</div>'
    issues = [issue for issue in find_craft_issues(html) if issue.rule == "clickable-non-control"]
    assert len(issues) == 1
    html = "".join(f'<img src="{i}.png">' for i in range(9))
    assert len([i for i in find_craft_issues(html) if i.rule == "img-no-dimensions"]) == 5


def test_categories_and_clean_page() -> None:
    issues = find_craft_issues(_style("a { transition: all 1s; color: #6366f1; }"))
    assert {(i.rule, i.category) for i in issues} == {("transition-all", "quality"), ("tailwind-violet", "ai_tell")}
    assert find_craft_issues("<html><body><p>Hello</p></body></html>") == []


def test_img_sized_by_css_height_or_absolute_position_is_not_flagged() -> None:
    assert "img-no-dimensions" not in _rules('<img src="a.png" style="height: 200px">')
    assert "img-no-dimensions" not in _rules('<img src="a.png" style="position: absolute">')
    assert "img-no-dimensions" not in _rules('<style>img { height: 100%; }</style><img src="a.png">')
    assert "img-no-dimensions" not in _rules('<style>.card .hero { height: 12rem; }</style><div class="card"><img class="x hero" src="a.png"></div>')
    assert "img-no-dimensions" in _rules('<style>.card .hero { height: 12rem; }</style><img class="x hero" src="a.png">')
    assert "img-no-dimensions" not in _rules('<style>#logo { position: fixed; }</style><img id="logo" src="a.png">')
    assert "img-no-dimensions" in _rules('<style>img { height: auto; }</style><img src="a.png">')
    assert "img-no-dimensions" in _rules('<style>.other { height: 12rem; } .box img.x { color: red; }</style><img src="a.png">')


def test_emoji_icon_only_flags_emoji_presentation_characters() -> None:
    for glyph in ("\u2630", "\u2713", "\u2605", "\u2715", "\u00d7", "\u203a"):
        assert "emoji-icon" not in _rules(f"<button>{glyph}</button>")
    for glyph in ("\u2705", "\u274c", "\u2b50", "\u26a1", "\u2728", "\u2764", "\u260e", "\u2709", "\u26a0"):
        assert "emoji-icon" in _rules(f"<a href=\"#\">{glyph} x</a>")


def test_hex_inside_url_is_ignored() -> None:
    css = "".join(f".c{i} {{ fill: url(#fade{i}); }}" for i in range(20)) + ".d { filter: url(#abc); }"
    assert "hex-sprawl" not in _rules(_style(css))
    assert "tailwind-violet" not in _rules(_style(".a { fill: url(#818cf8); }"))
    assert "tailwind-violet" in _rules(_style(".a { fill: url(#x); color: #818cf8; }"))


def test_rgb_and_hsl_palette_entries_exempt_source_colors() -> None:
    css = "a { color: #6366f1; }"
    assert "tailwind-violet" not in _rules(_style(css), _features(palette=["rgb(99, 102, 241)"]))
    assert "tailwind-violet" not in _rules(_style(css), _features(palette=["rgba(99,102,241,0.5)"]))
    assert "tailwind-violet" not in _rules(_style("a { color: #8b5cf6; }"), _features(palette=["hsl(258.3, 89.5%, 66.3%)"]))
    assert "tailwind-violet" in _rules(_style(css), _features(palette=["rgb(1, 2, 3)"]))


def test_malformed_hsl_palette_entries_do_not_raise() -> None:
    for entry in ("hsl(.,50%,50%)", "hsl(1.2.3 50% 50%)"):
        assert "tailwind-violet" in _rules(_style("a { color: #6366f1; }"), _features(palette=[entry]))


def test_refinable_craft_defects_return_fixable_rules_only() -> None:
    html = _style("a { transition: all .2s; } a:hover { outline: none; } div { backdrop-filter: blur(20px); }")
    defects = find_refinable_craft_defects(html)
    assert len(defects) == 2
    assert any(defect.startswith("[transition-all] at `a`: transition: all .2s. Done when no transition there covers every property. Fix: list only the properties") for defect in defects)
    assert any(defect.startswith("[outline-removed] at `a:hover`: outline: none with no replacement focus style. Done when ") for defect in defects)
    assert all(" Done when " in defect for defect in defects)
    assert not any("blur" in defect for defect in defects)


def test_heading_level_skip_positive_and_negative() -> None:
    assert find_heading_level_skips("<h1>소개</h1><h3>경력</h3>") == ["<h3> '경력' follows <h1> '소개': use sequential levels, keep the visual style"]
    assert "heading-level-skip" in _rules("<h1>a</h1><h3>b</h3>")
    assert find_heading_level_skips("<h1>a</h1><h2>b</h2><h3>c</h3><h2>d</h2>") == []
    assert find_heading_level_skips("<h3>a</h3><h2>b</h2>") == []


def test_heading_level_skip_ignores_hidden_headings() -> None:
    for hidden in ('<h3 aria-hidden="true">b</h3>', '<div aria-hidden="true"><br><h3>b</h3></div>', "<h3 hidden>b</h3>", '<h3 style="display: none">b</h3>', "<template><h3>b</h3></template>"):
        assert find_heading_level_skips(f"<h1>a</h1>{hidden}<h2>c</h2>") == []


def test_outline_removed_lets_tag_focus_rules_cover_the_classes_used_on_those_tags() -> None:
    shadow = "button:focus-visible { box-shadow: 0 0 0 2px red; }"
    assert "outline-removed" not in _rules(_style(f".btn {{ outline: none; }} {shadow}", '<button class="btn">a</button>'))
    assert "outline-removed" in _rules(_style(f".btn {{ outline: none; }} {shadow}", '<a class="btn">a</a>'))
    both = ".x { outline: 0; } :where(a, button):focus-visible { outline: 2px solid; }"
    assert "outline-removed" not in _rules(_style(both, '<a class="x">a</a><button class="x">b</button>'))
    assert "outline-removed" in _rules(_style(both, '<a class="x">a</a><input class="x">'))


@pytest.mark.parametrize("selector", ["main:focus", "section:focus", "h2:focus", "[role=main]:focus", 'div[role="main"]'])
def test_outline_removed_ignores_skip_link_targets(selector: str) -> None:
    assert "outline-removed" not in _rules(_style(f"{selector} {{ outline: none; }}"))


@pytest.mark.parametrize("replacement", [
    "a:focus { box-shadow: 0 0 0 0 red; }",
    "a:focus { box-shadow: 0 0 rgb(0, 0, 0), inset 0px 0px 0px #000; }",
    "@media print { a:focus { box-shadow: 0 0 0 2px red; } }",
])
def test_outline_removed_rejects_invisible_replacements(replacement: str) -> None:
    assert "outline-removed" in _rules(_style("a { outline: none; } " + replacement))


def test_heading_level_skip_honours_roles_implied_closes_and_hidden_selectors() -> None:
    assert find_heading_level_skips('<h1>a</h1><div role="heading" aria-level="3">b</div>') and not find_heading_level_skips('<h1>a</h1><div role="heading" aria-level="2">b</div><h3>c</h3>')
    for skipped in ('<h3 role="presentation">b</h3>', '<h3 role="none">b</h3>', "<noscript><h3>b</h3></noscript>", '<style>.x,#y{display:none}</style><div class="x"><h3>b</h3></div><h3 id="y">b</h3>'):
        assert find_heading_level_skips(f"<h1>a</h1>{skipped}<h2>c</h2>") == []
    for shown in ("<div><p hidden>x</div><h3>b</h3>", "<p hidden>x<div></div><h3>b</h3>", "<ul><li hidden>x<li><h3>b</h3></ul>", "<style>@media print{.x{display:none}}</style><h3 class=x>b</h3>"):
        assert find_heading_level_skips(f"<h1>a</h1>{shown}")


def test_clickable_key_listener_in_script_and_negative_tabindex() -> None:
    button = '<div role="button" tabindex="0" onclick="go()">Go</div>'
    assert "clickable-non-control" not in _rules(button + "<script>el.addEventListener('keydown', go)</script>")
    assert "clickable-non-control" in _rules(button + "<script>el.addEventListener('click', go)</script>")
    issues = find_craft_issues('<div role="button" tabindex="-1">Go</div><script>keyup</script>')
    assert [issue.detail for issue in issues] == ['<div role="button"> not focusable (tabindex=-1)']


@pytest.mark.parametrize("user_palette", [{"primary": "#6366f1", "size": 3}, "#6366f1", ["#6366f1", None]])
def test_user_palette_shapes(user_palette) -> None:
    assert find_craft_issues(_style("a { color: #6366f1; }"), user_palette=user_palette) == []


def test_img_sizing_css_ignores_print_and_state_rules() -> None:
    for css in ("@media print { img { height: 4rem; } }", "img:hover { height: 4rem; }", "img { aspect-ratio: auto; }"):
        assert "img-no-dimensions" in _rules(f'<style>{css}</style><img src="a.png">')
    assert "img-no-dimensions" not in _rules('<style>img { aspect-ratio: auto 16/9; }</style><img src="a.png">')


def test_replay_reports_design_colours_counted_before_the_exemption(tmp_path, monkeypatch, capsys) -> None:
    spec = importlib.util.spec_from_file_location("replay_craft", Path(__file__).parents[1] / "scripts" / "replay_craft.py")
    replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay)
    iteration = tmp_path / "run_20260101_000000" / "iterations" / "iter1"
    (iteration / "data" / "index").mkdir(parents=True)
    (tmp_path / "run_20260101_000000" / "data" / "index").mkdir(parents=True)
    (tmp_path / "run_20260101_000000" / "data" / "index" / "features.json").write_text(_features().model_dump_json(), encoding="utf-8")
    (iteration / "data" / "index" / "design.json").write_text('{"design": {"color_system": {"primary": "#6366f1"}}}', encoding="utf-8")
    (iteration / "index.html").write_text(_style("a { color: #6366f1; }"), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["replay_craft.py", "--roots", str(tmp_path)])
    assert replay.main() == 0
    out = capsys.readouterr().out
    assert "tailwind-violet: yes=1 no=0" in out
    assert not any(line.startswith("tailwind-violet ") for line in out.splitlines())


def _observed(html: str, features: FeatureModel | None = None) -> set[str]:
    return {issue.rule for issue in find_craft_observations(html, features)}


_CARD_CSS = ".box { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; }"
_TAILWIND = '<script src="https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4"></script>'
_OBSERVATIONS = [
    ("reduced-motion-missing", _style("a { transition: transform .2s; }"), _style("a { transition: transform .2s; } @media (prefers-reduced-motion: reduce) { a { transition: none; } }")),
    ("non-composited-transition", _style("a { transition: width .2s ease, color .2s; }"), _style("a { transition: transform .2s, border-width .2s; }")),
    ("100vh-used", _style("a { min-height: 100vh; }"), _style("a { min-height: 100vh; min-height: 100dvh; }")),
    ("extreme-z-index", _style("a { z-index: 9999; }"), '<style data-wra-repair="chrome">a { z-index: 99999; }</style><style>b { z-index: 100; }</style>'),
    ("inline-alert", '<button onclick="alert(1)">x</button>', "<script>modal.alert(1); showAlert(2)</script>"),
    ("infinite-attention-motion", _style(".d { animation: pulse 2s infinite; }"), _style(".d { animation: spin 1s infinite; } .e { animation: pulse 1s 2; }")),
    ("eyebrow-overuse", '<section><span class="eyebrow">A</span><h2>x</h2></section>' * 3, '<section><span class="eyebrow">A</span><h2>x</h2></section>' * 2),
    ("em-dash-generated", "<p>Fast — and small</p>", "<p>Fast - and small</p><td>—</td>"),
    ("nested-cards", _style(_CARD_CSS, '<div class="box"><div class="box">x</div></div>'), _style(_CARD_CSS, '<div class="box"><button class="box">x</button></div><div class="card"><div class="card-body">y</div></div>')),
    ("side-border-card", _style(".q { border-left: 4px solid red; background: #eee; padding: 1rem; }", '<div class="q">x</div>'), _style(".q { border-left: 2px solid red; padding-left: 1rem; }", '<div class="q">x</div>')),
]


@pytest.mark.parametrize("rule, positive, negative", _OBSERVATIONS, ids=[case[0] for case in _OBSERVATIONS])
def test_observation_rules(rule: str, positive: str, negative: str) -> None:
    assert rule in _observed(positive)
    assert rule not in _observed(negative)


def test_observations_honour_source_text_and_frameworks() -> None:
    assert "em-dash-generated" not in _observed("<p>Fast — and small</p>", _features(paragraphs=["Fast — and small"]))
    assert "undeclared-css-var" not in _rules(_TAILWIND + _style("a { color: var(--color-slate-500); }"))
    assert "undeclared-css-var" in _rules(_TAILWIND + '<a class="text-[var(--nope)]">x</a>')


def test_observations_do_not_reach_issues_or_refinable_defects() -> None:
    page = "".join(positive for _, positive, _ in _OBSERVATIONS)
    assert [case[0] for case in _OBSERVATIONS] == list(OBSERVATION_CRAFT_RULES)
    assert _observed(page) == set(OBSERVATION_CRAFT_RULES)
    assert not _rules(page) & set(OBSERVATION_CRAFT_RULES)
    assert not any(rule in defect for defect in find_refinable_craft_defects(page) for rule in OBSERVATION_CRAFT_RULES)
    assert find_refinable_craft_defects(_OBSERVATIONS[0][1]) == []


def _undeclared(html: str) -> set[str]:
    return {issue.detail for issue in find_craft_issues(html) if issue.rule == "undeclared-css-var"}


@pytest.mark.parametrize("html, expected", [
    (_style(":root{--x:red; @media(min-width:1px){--y:1}} a{color:var(--x)}"), set()),
    (_style(".c{--x:red; &:hover{color:red}} .d{color:var(--x)}"), set()),
    (_style(".c{color:var(--nope); &:hover{color:red}}"), {"--nope"}),
    ("<style>a { color: red; /* </style><style>:root{--x:red} a{color:var(--x); b: VAR(--z)}</style>", {"--z"}),
    ("<style>:root{--x:1px} a{</style><style>b{width:var(--y)}</style>", {"--y"}),
    (_style("a{width:var(--Ab)} :root{--ab:1}"), {"--Ab"}),
    (_style("a{width:var(--a); height:var(--b)}", "<script>setVar('--a', 1)</script><p onclick=\"go('--b')\">x</p>"), set()),
    (_style("a{width:var(--a)}", "<script>el.style.setProperty(name, 1)</script>"), set()),
    (_style("a{width:var(--a)}", "<script>el.style.setProperty(`--${k}`, 1)</script>"), set()),
    (_style("a{width:var(--a)}", "<script>el.style.setProperty( '--b', v)</script>"), {"--a"}),
    ('<link rel="stylesheet" href="theme.css">' + _style("a{width:var(--a)}"), set()),
    (_style("@import url('https://x.test/t.css'); a{width:var(--a)}"), set()),
    ('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=A">' + _style("a{width:var(--a)}"), {"--a"}),
    ("<link rel=stylesheet href=/v/bootstrap.rtl.min.css>" + _style("a{width:var(--bs-gap); height:var(--a)}"), {"--a"}),
    (_TAILWIND + '<p class="[--x:1px] w-[var(--x)] h-[var(--my_h)]" style="--my_h: 1px">x</p>', set()),
    (_TAILWIND + '<p class="w-(--w) bg-[--c]">x</p>', {"--w", "--c"}),
])
def test_undeclared_css_var_cases(html: str, expected: set[str]) -> None:
    assert _undeclared(html) == expected


def test_em_dash_source_whitespace_and_alert_in_strings() -> None:
    assert "em-dash-generated" not in _observed("<p>Fast — and small</p>", _features(paragraphs=["Fast —\n   and small"]))
    assert "inline-alert" not in _observed("<script>// alert(1)\n/* alert(2) */ var s = 'alert(3)', t = `alert(4)`;</script>")
    assert "inline-alert" in _observed("<script>var s = 'x'; alert(s)</script>")


def test_undeclared_css_var_positive_and_negative() -> None:
    positive, negative = _style("a { color: var(--nope); }"), _style(
        "@property --p { syntax: '<color>'; } @theme { --t: red; } a { color: var(--p); b: var(--t); c: var(--x, var(--y)); d: var(--js); e: var(--i); f: var(--injected); }",
        '<p style="--i: 1">x</p><script>el.style.setProperty("--js", 1)</script><style data-wra-repair="theme">:root { --injected: 1; }</style>')
    assert "undeclared-css-var" in _rules(positive)
    assert "undeclared-css-var" not in _rules(negative)


def test_undeclared_css_var_findings_are_aggregated_capped_and_keyed_per_variable() -> None:
    one = find_refinable_craft_defects(_style(".a { gap: var(--space-1); } .b { gap: var(--space-1); }"))
    assert len(one) == 1 and one[0].startswith("[undeclared-css-var] at `--space-1`: used 2 time(s)")
    other = find_refinable_craft_defects(_style(".z { gap: var(--space-1); }"))
    assert defect_key(one[0]) == defect_key(other[0])
    two = find_refinable_craft_defects(_style(".a { gap: var(--space-1); margin: var(--space-3); }"))
    assert len({defect_key(finding) for finding in two}) == 2
    assert len(find_refinable_craft_defects(_style("a {" + " ".join(f"p{i}: var(--v{i});" for i in range(9)) + "}"))) == 5


def test_refinable_findings_keep_distinct_selectors_apart() -> None:
    first = find_refinable_craft_defects(_style(".card-1 { transition: all .2s; }"))[0]
    second = find_refinable_craft_defects(_style(".card-2 { transition: all .4s; }"))[0]
    assert defect_key(first) != defect_key(second)
    assert defect_key(first) == defect_key(find_refinable_craft_defects(_style(".card-1 { transition: all 9s; }"))[0])


def test_refinable_findings_keep_the_done_condition_within_the_ledger_limit() -> None:
    for rule in REFINABLE_CRAFT_RULES:
        finding = _refinable_finding(CraftIssue(rule, "quality", "d", "x" * 120, "m" * 300))
        assert finding.index("Done when ") < finding.index(" Fix: ") <= MAX_FINDING_CHARS


def test_undeclared_css_var_scales_linearly() -> None:
    sheets = [
        _style("".join(f".c{i}{{color:var(--nope)}}" for i in range(4000))),
        _style("".join(f".c{i}{{color:var(--v{i})}}" for i in range(4000))),
    ]
    for html in sheets:
        start = time.perf_counter()
        assert find_refinable_craft_defects(html)
        assert time.perf_counter() - start < 1


def test_undeclared_css_var_reports_the_class_token_as_the_location() -> None:
    assert "(first in text-[var(--nope)])" in find_refinable_craft_defects(_TAILWIND + '<a class="text-[var(--nope)]">x</a>')[0]


@pytest.mark.parametrize("html", [
    '<link rel="preload" as="style" href="theme.css">' + _style("a{width:var(--a)}"),
    _style("a{width:var(--a)}", "<script>el.style.setProperty?.(name, 1)</script>"),
    _style("a{width:var(--a)}", "<script>el.style.cssText = `--${k}: 1`</script>"),
])
def test_undeclared_css_var_skips_pages_it_cannot_resolve(html: str) -> None:
    assert _undeclared(html) == set()
