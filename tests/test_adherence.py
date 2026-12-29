import pytest

from wra.browser.models import BrowserCraftMeasurements, BrowserEvaluationResult
from wra.core.defects import defect_key
from wra.core.iteration import PreparedPage, _adherence_findings
from wra.core.models import FeatureModel, Framework, FrameworkConfig
from wra.designer.schema import (
    ColorSystem,
    Design,
    DesignSpec,
    FrameworkRecommendation,
    FrameworkRecommendations,
    InteractionSpec,
    Motion,
    ResponsiveSpec,
    Typography,
)
from wra.validator.adherence import DIRECTIVE_PREFIX, FRAMEWORK_THEME_PREFIX, ROLE_PREFIX, find_directive_deviations, find_token_role_deviations, find_unapplied_design_tokens, token_usage

FRAMEWORKS = FrameworkConfig(css=[Framework(name="Tailwind CSS", cdn="https://cdn.example/tailwind.js", tag="script")])


def _spec(css_name: str = "Tailwind CSS", primary: str = "#60A5FA", background: str = "#0F172A") -> DesignSpec:
    return DesignSpec(
        design=Design(
            concept="Test",
            visual_direction="Minimal",
            layout="Single column",
            color_system=ColorSystem(background=background, surface="#1E293B", text="#E2E8F0", muted_text="#94A3B8", primary=primary, accent="#34D399"),
            typography=Typography(heading="sans-serif", body="sans-serif", scale="standard", weight="400"),
            framework=FrameworkRecommendations(
                css=FrameworkRecommendation(name=css_name, reason="test"),
                js=FrameworkRecommendation(name="None", reason="test"),
            ),
            motion=Motion(level="none"),
        ),
        responsive=ResponsiveSpec(strategy="responsive"),
        interaction=InteractionSpec(),
    )


def test_a_framework_page_without_any_designed_colour_is_flagged() -> None:
    html = '<html><head><style>body{color:#111;background:#fff}</style></head><body class="bg-white">x</body></html>'

    findings = find_unapplied_design_tokens(html, _spec(), FRAMEWORKS)

    assert len(findings) == 1 and findings[0].startswith(FRAMEWORK_THEME_PREFIX)


def test_one_designed_colour_in_css_class_or_script_is_enough() -> None:
    in_css = "<style>body{background:#0f172a}</style>"
    in_class = '<div class="bg-[#60a5fa]">x</div>'
    in_rgb = "<style>a{color:rgb(96,165,250)}</style>"

    for html in (in_css, in_class, in_rgb):
        assert find_unapplied_design_tokens(html, _spec(), FRAMEWORKS) == []


def test_a_design_without_a_catalogued_framework_is_not_checked() -> None:
    assert find_unapplied_design_tokens("<p>x</p>", _spec(css_name="Unknown"), FRAMEWORKS) == []


def test_named_colours_are_not_parseable_and_raise_no_finding() -> None:
    spec = _spec(primary="blue", background="navy")
    spec.design.color_system.surface = spec.design.color_system.text = "white"
    spec.design.color_system.muted_text = spec.design.color_system.accent = "gray"

    assert find_unapplied_design_tokens("<p>x</p>", spec, FRAMEWORKS) == []


HTML = """<html><head><link href="https://fonts.googleapis.com/css2?family=Pretendard&family=JetBrains+Mono" rel="stylesheet">
<style>:root{--bg:#0F172A;--fg:#e2e8f0} body{font-family:"Pretendard",sans-serif}</style></head>
<body><img src="assets/logo.svg" alt=""><nav><a>About</a><a>Skills</a></nav></body></html>"""


def test_a_page_that_follows_every_directive_has_no_findings() -> None:
    assert find_directive_deviations(HTML, ["#0f172a", "#E2E8F0"], ["Pretendard", "JetBrains Mono"], "logo.svg", ["About", "skills"]) == []


def test_the_logo_is_checked_by_its_output_path() -> None:
    assert find_directive_deviations(HTML, [], [], "assets/logo.svg", []) == []
    findings = find_directive_deviations(HTML, [], [], "assets/other/logo.svg", [])
    assert len(findings) == 1 and "assets/other/logo.svg" in findings[0]


def test_each_missed_directive_group_yields_one_finding() -> None:
    findings = find_directive_deviations(HTML, ["#0f172a", "#ff0000"], ["Inter"], "brand.svg", ["Contact"])

    assert len(findings) == 4
    assert all(finding.startswith(DIRECTIVE_PREFIX) for finding in findings)
    assert "#ff0000" in findings[0] and "#0f172a" not in findings[0]
    assert "Inter" in findings[1]
    assert "brand.svg" in findings[2]
    assert "Contact" in findings[3]


def test_empty_directives_yield_nothing() -> None:
    assert find_directive_deviations("<p>x</p>", [], [], None, []) == []


def test_the_injected_theme_block_does_not_count_as_the_page_using_the_design() -> None:
    bootstrap = FrameworkConfig(css=[Framework(name="Bootstrap", cdn="https://cdn.example/bootstrap.css", tag="link")])
    themed = '<html><head><style id="wra-theme">:root{--color-primary:#60A5FA;}body{background:var(--color-bg)}</style><style>h1{margin:0}</style></head><body class="container">x</body></html>'

    assert find_unapplied_design_tokens(themed, _spec("Bootstrap"), bootstrap)

    used = themed.replace("h1{margin:0}", "h1{color:var(--color-primary)}")
    assert find_unapplied_design_tokens(used, _spec("Bootstrap"), bootstrap) == []
    assert find_directive_deviations(themed, ["#60A5FA"], [], None, []) == []


_OVERRIDING_CSS = (
    ":root{--color-bg:#fff;--color-surface:#eee;--color-text:#111;--color-muted:#555;--color-primary:#f00;--color-accent:#0f0;--font-heading:Lobster;--font-body:Lobster}"
    "body{background:var(--color-bg);color:var(--color-text);font-family:var(--font-body)}a{color:var(--color-primary)}h1{font-family:var(--font-heading)}"
)


def _designed_fonts(css_name: str = "Unknown") -> DesignSpec:
    spec = _spec(css_name=css_name)
    spec.design.typography.heading = "Playfair Display, serif"
    spec.design.typography.body = "Inter, sans-serif"
    return spec


@pytest.mark.parametrize("css_name", ["Unknown", "Tailwind CSS"])
def test_author_css_redefining_every_token_is_flagged(css_name: str) -> None:
    findings = find_unapplied_design_tokens(f"<style>{_OVERRIDING_CSS}</style>", _designed_fonts(css_name), FRAMEWORKS)

    assert len(findings) == 1 and findings[0].startswith(FRAMEWORK_THEME_PREFIX)


def test_literal_rules_over_every_base_role_are_flagged() -> None:
    html = "<style>body{background:#fff;color:#111;font-family:Lobster}h1,h2{font-family:Lobster}a{color:#f00}</style>"

    assert find_unapplied_design_tokens(html, _designed_fonts(), FRAMEWORKS)


def test_one_token_left_in_effect_is_not_flagged() -> None:
    html = "<style>body{background:#fff;color:#111}a{color:#f00}</style>"

    assert find_unapplied_design_tokens(html, _designed_fonts(), FRAMEWORKS) == []
    assert token_usage(html, _designed_fonts())["--color-bg"]["applied"] is False


def _measured(**values: object) -> dict:
    return {"bodyBackground": "rgb(15, 23, 42)", "bodyColor": "rgb(226, 232, 240)", "bodyFont": "Inter, sans-serif", "headingFonts": ['"Playfair Display", serif'],
            "linkColors": ["rgb(96, 165, 250)"], "buttonColors": ["rgb(96, 165, 250)"], **values}


def test_measured_roles_that_follow_the_design_raise_nothing() -> None:
    assert find_token_role_deviations(_measured(), _designed_fonts()) == []


@pytest.mark.parametrize("values", [
    {"linkColors": ["rgba(255, 0, 0, 0.5)", "color(srgb 1 0 0)"]},
    {"buttonColors": ["rgb(37, 99, 235)"]},
    {"linkColors": ["rgb(0, 0, 238)"]},
    {"buttonColors": ["rgb(255, 0, 255)"]},
    {"bodyBackground": "rgba(0, 0, 0, 0)"},
    {"bodyFont": '"Noto Sans KR", sans-serif', "headingFonts": ["system-ui"]},
])
def test_derived_brand_default_and_fallback_values_are_not_flagged(values: dict) -> None:
    assert find_token_role_deviations(_measured(**values), _designed_fonts(), ["#ff00ff"]) == []


def test_measured_deviations_are_reported_per_role() -> None:
    findings = find_token_role_deviations(_measured(bodyBackground="rgb(255, 255, 255)", headingFonts=["Lobster, cursive"], buttonColors=["rgb(220, 20, 60)"]), _designed_fonts())

    assert [finding.split("`")[1] for finding in findings] == ["body background", "primary button", "heading font"]
    assert all(finding.startswith(ROLE_PREFIX) for finding in findings)
    assert len({defect_key(finding) for finding in findings}) == 3


def _page() -> PreparedPage:
    return PreparedPage(slug="about", relative="about.html", html="", data_dir=".", features=FeatureModel(), directives=None, created=False, run_root=".", is_entry=False)


def test_a_sibling_page_is_checked_against_the_shared_design_system() -> None:
    own = _spec(css_name="Tailwind CSS", primary="#111111", background="#222222")
    lead = _spec()
    system = {"color_system": lead.design.color_system.model_dump(), "typography": lead.design.typography.model_dump(), "framework": lead.design.framework.model_dump(),
              "motion": lead.design.motion.model_dump(), "breakpoints": []}
    html = "<style>body{background:#222222;color:#111111}</style>"

    assert _adherence_findings(_page(), html, own, FRAMEWORKS) == []
    assert _adherence_findings(_page(), html, own, FRAMEWORKS, system)


def test_role_deviations_need_a_browser_result() -> None:
    browser = BrowserEvaluationResult(enabled=True, viewports=[], craft=BrowserCraftMeasurements(token_roles=_measured(bodyBackground="rgb(255, 255, 255)")))
    html = "<style>body{color:#e2e8f0}</style>"

    assert _adherence_findings(_page(), html, _spec(), FRAMEWORKS) == []
    assert _adherence_findings(_page(), html, _spec(), FRAMEWORKS, browser=browser)


@pytest.mark.parametrize("block", ["@media print", "@media (prefers-color-scheme: dark)"])
def test_print_and_colour_scheme_rules_do_not_count_as_overrides(block: str) -> None:
    html = "<style>" + block + "{body{background:#fff;color:#111;font-family:Lobster}h1{font-family:Lobster}a{color:#f00}}</style>"

    assert find_unapplied_design_tokens(html, _designed_fonts(), FRAMEWORKS) == []


def test_a_role_whose_designed_colour_is_unparsable_is_skipped() -> None:
    spec = _spec(primary="navy")

    assert find_token_role_deviations(_measured(linkColors=["rgb(0, 0, 128)"], buttonColors=["rgb(0, 0, 128)"]), spec) == []


@pytest.mark.parametrize("head", [
    '<style>/* injected as <style id="wra-theme" data-wra-repair="skeleton"> */ h1{color:#60A5FA}</style>',
    '<!-- injected as <style id="wra-theme" data-wra-repair="skeleton"> --><style>h1{color:#60A5FA}</style>',
])
def test_author_css_after_a_theme_comment_still_counts(head: str) -> None:
    html = f"<html><head>{head}</head><body>x</body></html>"

    assert token_usage(html, _spec())["--color-primary"]["literal"] == 1
