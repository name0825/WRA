from pathlib import Path

import re

import pytest

from wra.core.models import FeatureModel, Framework, FrameworkConfig
from wra.designer.schema import (
    ColorSystem,
    ComponentSpec,
    Design,
    DesignSpec,
    FrameworkRecommendation,
    FrameworkRecommendations,
    InteractionSpec,
    Motion,
    ResponsiveSpec,
    SectionSpec,
    Typography,
)
from wra.generator.generator import GeneratorError, HTMLGenerator
from wra.generator.style_check import find_missing_stylesheet
from wra.generator.recovery import HTMLRecoveryError, RecoveryPolicy, classify_exception, classify_response, classify_validation_errors, strategy_for
from wra.llm.client import LLMClient


@pytest.fixture(autouse=True)
def _skip_contrast_repair(monkeypatch):
    monkeypatch.setattr("wra.generator.js_repair.default_syntax_checker", lambda html: {})
    for name in ("repair_unknown_apply_utilities", "repair_oversized_header_logo", "repair_trapped_fixed", "repair_squeezed_text", "repair_horizontal_overflow", "repair_wide_tables", "repair_edge_hugging_text", "repair_protruding_skip_link", "repair_overridden_root_theme", "repair_low_contrast"):
        monkeypatch.setattr(f"wra.generator.generator.{name}", lambda html, asset_root=None: (html, []))


class FakeLLMClient(LLMClient):
    def __init__(self, responses: list[str] | str, error: Exception | None = None) -> None:
        self.responses = [responses] if isinstance(responses, str) else responses
        self.error = error
        self.calls: list[dict] = []

    def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
        self.calls.append({"prompt": prompt, "model": model, "options": options or {}, "format": kwargs.get("format")})
        if self.error is not None:
            raise self.error
        index = min(len(self.calls) - 1, len(self.responses) - 1)
        return self.responses[index]


def test_generator_prompt_carries_viewport_overflow_rules() -> None:
    prompt = (Path(__file__).resolve().parent.parent / "prompts" / "generator" / "system.md").read_text(encoding="utf-8")

    assert "At every viewport, document `scrollWidth` must not exceed the viewport width" in prompt
    assert "marquee, full-bleed, and horizontal-track" in prompt
    assert "Never hide horizontal overflow on `html` or `body`" in prompt


def make_spec(css_name="none", js_name="none") -> DesignSpec:
    return DesignSpec(
        design=Design(
            concept="Test",
            visual_direction="Minimal",
            layout="Single column",
            color_system=ColorSystem(
                background="#fff",
                surface="#f5f5f5",
                text="#111",
                muted_text="#666",
                primary="#000",
                accent="#333",
            ),
            typography=Typography(
                heading="sans-serif",
                body="sans-serif",
                scale="standard",
                weight="400",
            ),
            framework=FrameworkRecommendations(
                css=FrameworkRecommendation(name=css_name, reason="test"),
                js=FrameworkRecommendation(name=js_name, reason="test"),
            ),
            motion=Motion(level="none"),
        ),
        sections=[
            SectionSpec(
                id="main",
                purpose="Main content",
                layout="single",
                components=[
                    ComponentSpec(type="text", purpose="Content", content_source="content.text")
                ],
            )
        ],
        responsive=ResponsiveSpec(strategy="responsive"),
        interaction=InteractionSpec(),
    )


def test_generator_collapses_duplicated_closing_html_tag(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    response = "<!DOCTYPE html>\n<html lang=\"ko\">\n<head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"><style>body{margin:0}</style></head>\n<body>\n<script>\n    </script>\n</body>\n</html>\n</html>"
    client = FakeLLMClient(response)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)

    html = generator.generate(FeatureModel(), make_spec())

    assert len(client.calls) == 1
    assert html.count("</html>") == 1
    assert html.endswith("</body>\n</html>")


def test_generator_collapses_duplicated_closing_html_tag_regardless_of_case(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    response = "<!DOCTYPE html>\n<HTML lang=\"ko\">\n<head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head>\n<body>\n</body>\n</HTML>\n</html>"
    client = FakeLLMClient(response)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)

    html = generator.generate(FeatureModel(), make_spec())

    assert html.lower().count("</html>") == 1
    assert html.endswith("</body>\n</HTML>")


def test_generator_returns_complete_html(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("```html\n<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>\n```")
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)

    html = generator.generate(FeatureModel(), make_spec())

    assert html.startswith("<!DOCTYPE html>")
    assert "<html>" in html
    assert "</html>" in html
    assert client.calls[0]["options"] == {"num_ctx": 8192}
    assert "format" not in client.calls[0]["options"]
    assert client.calls[0]["format"] is None


def test_generator_protects_and_restores_contact_literal(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body>WRAREF1</body></html>")
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)
    features = FeatureModel(content={"text": ["Contact us at sylee@example.com."]})

    html = generator.generate(features, make_spec())

    assert "WRAREF" in client.calls[0]["prompt"]
    assert "sylee@example.com" not in client.calls[0]["prompt"]
    assert "sylee@example.com" in html
    assert "WRAREF" not in html


def test_generator_injects_configured_framework_cdn(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>")
    frameworks = FrameworkConfig(
        css=[Framework(name="example-css", cdn="https://example.com/example.css")],
        js=[Framework(name="example-js", cdn="https://example.com/example.js")],
    )
    generator = HTMLGenerator(client, "generator-model", frameworks, prompt)

    html = generator.generate(FeatureModel(), make_spec("example-css", "example-js"))

    assert '<link rel="stylesheet" href="https://example.com/example.css">' in html
    assert '<script src="https://example.com/example.js"></script>' in html


def test_generator_places_framework_css_before_page_styles(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"><link rel=\"preconnect\" href=\"https://fonts.example\"><style>.btn-primary{color:#fff}</style></head><body></body></html>")
    frameworks = FrameworkConfig(
        css=[Framework(name="example-css", cdn="https://example.com/example.css")],
        js=[Framework(name="example-js", cdn="https://example.com/example.js")],
    )
    generator = HTMLGenerator(client, "generator-model", frameworks, prompt)

    html = generator.generate(FeatureModel(), make_spec("example-css", "example-js"))

    assert html.index('href="https://fonts.example"') < html.index('href="https://example.com/example.css"') < html.index("<style>")
    assert html.index("</style>") < html.index('<script src="https://example.com/example.js"></script>') < html.index("</head>")


def test_framework_css_skips_style_literals_in_head_scripts_and_comments():
    html = "<html><head><!-- <style> --><script>el.innerHTML='<style>a{}</style>'</script><style>b{}</style></head><body></body></html>"

    injected = HTMLGenerator._inject_framework_tags(html, '<link rel="stylesheet" href="https://example.com/example.css">')

    assert "el.innerHTML='<style>a{}</style>'" in injected
    assert injected.index("</script>") < injected.index('href="https://example.com/example.css"') < injected.index("<style>b{}")


def test_generator_uses_configured_script_tag_for_css_framework(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>")
    frameworks = FrameworkConfig(css=[Framework(name="TailwindCSS", cdn="https://cdn.example/tailwind.js", tag="script")])
    generator = HTMLGenerator(client, "generator-model", frameworks, prompt)

    html = generator.generate(FeatureModel(), make_spec("TailwindCSS"))

    assert '<script src="https://cdn.example/tailwind.js"></script>' in html
    assert '<link rel="stylesheet" href="https://cdn.example/tailwind.js">' not in html


def test_generator_prompt_lists_configured_frameworks_and_loading_tags(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>")
    frameworks = FrameworkConfig(css=[Framework(name="Bootstrap", cdn="https://example.com/bootstrap.css"), Framework(name="TailwindCSS", cdn="https://example.com/tailwind.js", tag="script")], js=[Framework(name="GSAP", cdn="https://example.com/gsap.js", tag="script")])
    generator = HTMLGenerator(client, "generator-model", frameworks, prompt)

    generator.generate(FeatureModel(), make_spec("TailwindCSS"))

    generated_prompt = client.calls[0]["prompt"]
    assert "Available configured frameworks:" in generated_prompt
    assert "Bootstrap" in generated_prompt
    assert "TailwindCSS" in generated_prompt
    assert "HTML loading tag: <script>" in generated_prompt
    assert "GSAP" in generated_prompt
    assert "only configured framework names may be used" in generated_prompt


def test_generator_rejects_unconfigured_framework(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient("<!DOCTYPE html><html><head></head><body></body></html>")
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)

    with pytest.raises(GeneratorError, match="not configured"):
        generator.generate(FeatureModel(), make_spec("unknown-css"))


def test_generator_rejects_incomplete_html(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("<html output>", encoding="utf-8")
    client = FakeLLMClient("<div>not a document</div>")
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)

    with pytest.raises(GeneratorError, match="HTML generation failed"):
        generator.generate(FeatureModel(), make_spec())


def test_generator_recovers_from_structure_error_using_previous_response(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}.\n{validation_errors}\nPrevious:\n{previous_response}", encoding="utf-8")
    client = FakeLLMClient(["<div>broken</div>", "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"><style>body{margin:0}</style></head><body></body></html>"])
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=2))

    html = generator.generate(FeatureModel(), make_spec())

    assert "<html>" in html
    assert len(client.calls) == 2
    assert "broken" in client.calls[1]["prompt"]


def test_generator_retries_a_page_without_any_css_and_keeps_the_styled_retry(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}.\n{validation_errors}\nPrevious:\n{previous_response}", encoding="utf-8")
    head = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">"
    bare = head + "</head><body><header class=\"site-header\">bare-page</header></body></html>"
    styled = head + "<style>.site-header{padding:1rem}</style></head><body><header class=\"site-header\">styled-page</header></body></html>"
    client = FakeLLMClient([bare, styled])
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=2))

    html = generator.generate(FeatureModel(), make_spec())

    assert "styled-page" in html
    assert len(client.calls) == 2
    assert "Fix unstyled." in client.calls[1]["prompt"]
    assert "no CSS of its own" in client.calls[1]["prompt"]


def test_generator_keeps_a_cssless_page_once_retries_are_exhausted(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    bare = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>"
    client = FakeLLMClient(bare)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery_policy=RecoveryPolicy(max_retries=1))

    html = generator.generate(FeatureModel(), make_spec())

    assert "<html>" in html
    assert len(client.calls) == 2


def test_generator_returns_first_valid_page_when_unstyled_retry_is_invalid(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}.\n{validation_errors}\nPrevious:\n{previous_response}", encoding="utf-8")
    bare = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body><header class=\"site-header\">bare-page</header></body></html>"
    client = FakeLLMClient([bare, "<div>broken</div>"])
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=1))

    html = generator.generate(FeatureModel(), make_spec())

    assert "bare-page" in html
    assert len(client.calls) == 2


def test_find_missing_stylesheet_counts_only_the_models_own_css():
    head = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\">"
    injected = "<style id=\"wra-theme\" data-wra-repair=\"skeleton\">:root{--a:#fff}</style><style data-wra-repair=\"edge\">.x{padding:1rem}</style><link href=\"https://fonts.googleapis.com/css2?family=Noto+Sans+KR\" rel=\"stylesheet\">"
    tailwind = "<script src=\"https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4.3.3/dist/index.global.js\"></script>"
    semantic = "<body><header class=\"site-header\"></header><section class=\"menu-grid\"></section></body></html>"
    utilities = "<body><div class=\"flex gap-4 p-6 text-center\"></div></body></html>"

    assert find_missing_stylesheet(head + injected + tailwind + tailwind + "</head>" + semantic)
    assert find_missing_stylesheet(head + injected + "</head>" + utilities)
    assert not find_missing_stylesheet(head + injected + tailwind + "</head>" + utilities)
    assert not find_missing_stylesheet(head + injected + "<style>.site-header{padding:1rem}</style></head>" + semantic)
    assert not find_missing_stylesheet(head + injected + "<link rel=\"stylesheet\" href=\"https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css\"></head>" + semantic)


def test_generator_returns_valid_first_attempt_untouched(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    html_response = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"><style>body{margin:0}</style></head><body></body></html>"
    client = FakeLLMClient(html_response)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)

    html = generator.generate(FeatureModel(), make_spec())

    assert re.sub(r'<style id="wra-theme"[^>]*>.*?</style>\n?', "", html, flags=re.DOTALL) == html_response
    assert len(client.calls) == 1


def test_generator_repairs_malformed_structure_after_exhausting_retries(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}.\n{validation_errors}\nPrevious:\n{previous_response}", encoding="utf-8")
    malformed = (
        "<!DOCTYPE html><html><head><meta charset=\"UTF-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head>"
        "<body><main><section><p>Hello world</p><img src=\"a.png\"></rag></main></body></html>"
    )
    client = FakeLLMClient(malformed)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=1))

    html = generator.generate(FeatureModel(), make_spec())

    assert len(client.calls) == 2
    assert "<html>" in html
    assert "</html>" in html
    assert "<p>Hello world</p>" in html
    assert '<img src="a.png">' in html
    assert "</rag>" not in html


def test_generator_does_not_repair_non_structure_failure(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}.\n{validation_errors}\nPrevious:\n{previous_response}", encoding="utf-8")
    missing_body = "<!DOCTYPE html><html><head></head></html>"
    client = FakeLLMClient(missing_body)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=1))

    with pytest.raises(GeneratorError, match="HTML generation failed"):
        generator.generate(FeatureModel(), make_spec())


def test_generator_increases_context_on_token_error_without_previous_response(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}. Previous: {previous_response}", encoding="utf-8")

    class TokenThenSuccess(FakeLLMClient):
        def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
            self.calls.append({"prompt": prompt, "model": model, "options": options or {}})
            if len(self.calls) == 1:
                raise RuntimeError("maximum context length exceeded")
            return "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>"

    client = TokenThenSuccess([])
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=2, initial_num_ctx=100, max_num_ctx=8192, growth_power=2.0))

    generator.generate(FeatureModel(), make_spec())

    assert client.calls[0]["options"]["num_ctx"] >= 100
    assert client.calls[1]["options"]["num_ctx"] >= client.calls[0]["options"]["num_ctx"]
    assert "maximum context length exceeded" not in client.calls[1]["prompt"]
    assert "Previous:" not in client.calls[1]["prompt"]


def test_generator_logs_cap_instead_of_increase_when_token_error_hits_max_context(tmp_path, caplog):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}. Previous: {previous_response}", encoding="utf-8")

    class TokenThenSuccess(FakeLLMClient):
        def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
            self.calls.append({"prompt": prompt, "model": model, "options": options or {}})
            if len(self.calls) == 1:
                raise RuntimeError("maximum context length exceeded")
            return "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>"

    client = TokenThenSuccess([])
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=2, initial_num_ctx=8192, max_num_ctx=8192, growth_power=2.0))

    with caplog.at_level("INFO", logger="wra.generator.generator"):
        generator.generate(FeatureModel(), make_spec())

    messages = [record.getMessage() for record in caplog.records if record.name == "wra.generator.generator"]
    assert any("num_ctx already at its cap 8192; retrying with concision guidance" in message for message in messages)
    assert not any("increasing num_ctx" in message for message in messages)


def test_generator_increases_context_when_html_response_is_truncated(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}. Previous: {previous_response}", encoding="utf-8")
    truncated = "<!DOCTYPE html><html><head><style>body { background: #111; color: #fff; } .panel { padding: 20px;"
    complete = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body></body></html>"
    client = FakeLLMClient([truncated, complete])
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=2, initial_num_ctx=100, max_num_ctx=8192, growth_power=2.0))

    generator.generate(FeatureModel(), make_spec())

    assert client.calls[0]["options"]["num_ctx"] >= 100
    assert client.calls[1]["options"]["num_ctx"] >= client.calls[0]["options"]["num_ctx"]
    assert "token_limit" in client.calls[1]["prompt"]
    assert truncated not in client.calls[1]["prompt"]


def test_recovery_detects_truncated_html_as_token_limit():
    truncated = "<!DOCTYPE html><html><head><style>body { background: #111; color: #fff;"
    assert classify_response(truncated) is HTMLRecoveryError.TOKEN_LIMIT
    assert classify_exception(GeneratorError("Generator LLM did not return a complete HTML document"), response=truncated) is HTMLRecoveryError.TOKEN_LIMIT


def test_recovery_keeps_short_malformed_html_as_structure_error():
    malformed = "<html><body><div>broken"
    assert classify_response(malformed) is HTMLRecoveryError.UNKNOWN
    assert classify_exception(GeneratorError("Generator LLM did not return a complete HTML document"), response=malformed) is HTMLRecoveryError.STRUCTURE


def test_recovery_classifies_content_and_structure_failures():
    assert classify_validation_errors(["missing required content: title"]) is HTMLRecoveryError.CONTENT
    assert classify_validation_errors(["duplicate id: hero"]) is HTMLRecoveryError.STRUCTURE
    assert strategy_for(HTMLRecoveryError.TOKEN_LIMIT).value == "increase_context"
    assert strategy_for(HTMLRecoveryError.CONTENT).value == "revise_response"
    assert strategy_for(HTMLRecoveryError.UNKNOWN).value == "regenerate"


def test_recovery_does_not_misroute_content_message_mentioning_html():
    assert classify_validation_errors(["content review: this html paragraph reads awkwardly"]) is HTMLRecoveryError.UNKNOWN


def test_recovery_classifies_unclosed_tag_as_structure():
    assert classify_validation_errors(["unclosed tag: <html>"]) is HTMLRecoveryError.STRUCTURE


def test_prune_features_drops_unreferenced_branches():
    features = FeatureModel(**{
        "metadata": {"title": "Title"},
        "content": {"text": ["x" * 5000], "headings": [{"level": 1, "text": "H1"}, {"level": 2, "text": "H2"}]},
        "structure": {"header": True},
    })
    spec = make_spec()
    spec.sections[0].components = [
        ComponentSpec(type="heading", purpose="Title", content_source="content.headings[1]"),
    ]

    pruned = HTMLGenerator._prune_features(features, spec)

    # An indexed reference keeps the whole collection so the index still resolves.
    assert [h["text"] for h in pruned["content"]["headings"]] == ["H1", "H2"]
    assert "text" not in pruned["content"]
    # metadata survives because the output contract reads it directly.
    assert pruned["metadata"]["title"] == "Title"
    assert "structure" not in pruned


def test_prune_features_keeps_referenced_branch_whole():
    features = FeatureModel(**{"content": {"text": ["body copy"], "headings": [{"level": 1, "text": "H1"}]}})
    spec = make_spec()

    pruned = HTMLGenerator._prune_features(features, spec)

    assert pruned["content"] == {"text": ["body copy"]}


@pytest.mark.parametrize("previous_chars,maximum,keeps_previous", [(12000, 16384, True), (60000, 4096, False)])
def test_structure_recovery_sizes_the_assembled_prompt(tmp_path, previous_chars, maximum, keeps_previous):
    from wra.llm.context import estimate_tokens

    prompt_path = tmp_path / "system.md"
    prompt_path.write_text("Generate HTML.", encoding="utf-8")
    recovery_path = tmp_path / "recovery.md"
    recovery_path.write_text("Fix {failure_type}. {validation_errors}\nPrevious: {previous_response}", encoding="utf-8")
    broken = "<div>" + "x" * previous_chars + "</div>"
    complete = '<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"></head><body></body></html>'
    client = FakeLLMClient([broken, complete])
    policy = RecoveryPolicy(max_retries=1, initial_num_ctx=2048, ceiling_num_ctx=2048, max_num_ctx=maximum, output_headroom_tokens=512)
    features = FeatureModel(metadata={"description": "SOURCE_MUST_SURVIVE"})
    HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt_path, recovery_path, policy).generate(features, make_spec())

    retry = client.calls[1]
    assert estimate_tokens(retry["prompt"]) + policy.output_headroom_tokens <= retry["options"]["num_ctx"]
    assert "SOURCE_MUST_SURVIVE" in retry["prompt"]
    assert (broken in retry["prompt"]) is keeps_previous
    if keeps_previous:
        assert retry["options"]["num_ctx"] > client.calls[0]["options"]["num_ctx"]
    else:
        assert "Previous response omitted" in retry["prompt"]


def test_generator_rejects_oversized_authoritative_input_without_calling_model(tmp_path):
    prompt_path = tmp_path / "system.md"
    prompt_path.write_text("Generate HTML.", encoding="utf-8")
    client = FakeLLMClient([])
    policy = RecoveryPolicy(initial_num_ctx=2048, max_num_ctx=2048, output_headroom_tokens=512)
    features = FeatureModel(content={"text": ["source " * 2000]})

    with pytest.raises(GeneratorError, match="Authoritative generation input"):
        HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt_path, recovery_policy=policy).generate(features, make_spec())

    assert client.calls == []


def test_generator_prompt_lists_required_facts_only_when_preserving(tmp_path):
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    html = "<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"><style>body{margin:0}</style></head><body></body></html>"
    client = FakeLLMClient(html)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)
    features = FeatureModel(business={"address": "대구광역시 중구 달구벌대로 100", "contact": ["팩스: 053-242-7499"]})

    generator.generate(features, make_spec())
    generator.generate(features, make_spec(), preserve_facts=True)

    assert "Required facts" not in client.calls[0]["prompt"]
    assert "Required facts" in client.calls[1]["prompt"]
    assert "- 대구광역시 중구 달구벌대로 100" in client.calls[1]["prompt"]
    assert "- 팩스: WRAREF" in client.calls[1]["prompt"]


def test_generator_repairs_dead_links_and_profile_labels_of_a_brief_page(tmp_path):
    from wra.core.models import BriefRecord, RecordSection
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    body = '<main><a href="#" data-wra-field="웹사이트">웹사이트</a><a href="https://github.com/name0825">GitHub 저장소 확인하기</a></main>'
    client = FakeLLMClient(f"<!DOCTYPE html><html><head><meta charset=\"UTF-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\"></head><body>{body}</body></html>")
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt)
    records = [RecordSection(id="s9", heading="연락처", records=[BriefRecord(id="s9.0", fields={"웹사이트": "https://morirt.xyz"})])]

    repaired = generator.generate(FeatureModel(records=records), make_spec())
    untouched = HTMLGenerator(FakeLLMClient(client.responses), "generator-model", FrameworkConfig(), prompt).generate(FeatureModel(), make_spec())

    assert 'href="https://morirt.xyz"' in repaired and "GitHub 프로필 확인하기" in repaired
    assert 'href="#"' in untouched and "GitHub 저장소 확인하기" in untouched


def test_generator_prompt_lists_at_risk_facts_only_when_given() -> None:
    facts = [{"fact": "2026.03", "source_line": "- date: 2026.03 ~ | title: 복학"}, {"fact": "https://github.com/name0825/homelab", "restore_as": '<a href="https://github.com/name0825/homelab">'}]

    prompt = HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True, None, None, None, None, None, facts)

    assert "Earlier rejected attempts at this page dropped these brief facts" in prompt
    assert '"fact":"2026.03"' in prompt and "restore_as" in prompt
    assert "Earlier rejected attempts" not in HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True)
    assert "Earlier rejected attempts" not in HTMLGenerator._build_prompt("TEMPLATE", FeatureModel(), make_spec(), [], "", None, True, None, None, None, None, None, [])


def _edit_generator(tmp_path, maximum: int, client: FakeLLMClient) -> HTMLGenerator:
    prompt_path = tmp_path / "system.md"
    prompt_path.write_text("Generate HTML.", encoding="utf-8")
    policy = RecoveryPolicy(initial_num_ctx=1024, ceiling_num_ctx=1024, max_num_ctx=maximum, output_headroom_tokens=16384)
    return HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt_path, recovery_policy=policy)


_EDITED = '<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><style>body{margin:0}</style></head><body></body></html>'


def test_edit_headroom_is_sized_from_the_page_being_edited(tmp_path) -> None:
    from wra.llm.context import estimate_tokens

    previous = "<p>x</p>" * 1500
    prompt = HTMLGenerator._build_prompt("Generate HTML.", FeatureModel(), make_spec(), [], "", None, False, None, None, previous, {})
    maximum = estimate_tokens(prompt) + int(estimate_tokens(previous) * 1.5) + 200
    assert estimate_tokens(prompt) + 16384 > maximum

    client = FakeLLMClient(_EDITED)
    _edit_generator(tmp_path, maximum, client).generate(FeatureModel(), make_spec(), previous_html=previous, spec_changes={})

    assert len(client.calls) == 1 and client.calls[0]["options"]["num_ctx"] <= maximum


def test_a_small_page_edit_keeps_a_minimum_headroom(tmp_path) -> None:
    from wra.llm.context import estimate_tokens

    previous = "<p>x</p>" * 10
    prompt = HTMLGenerator._build_prompt("Generate HTML.", FeatureModel(), make_spec(), [], "", None, False, None, None, previous, {})
    client = FakeLLMClient(_EDITED)

    with pytest.raises(GeneratorError, match="Authoritative generation input"):
        _edit_generator(tmp_path, estimate_tokens(prompt) + 4000, client).generate(FeatureModel(), make_spec(), previous_html=previous, spec_changes={})

    assert client.calls == []


def test_an_oversized_edit_still_raises_and_a_non_edit_call_keeps_the_configured_headroom(tmp_path) -> None:
    from wra.llm.context import estimate_tokens

    previous = "<p>x</p>" * 1500
    prompt = HTMLGenerator._build_prompt("Generate HTML.", FeatureModel(), make_spec(), [], "", None, False, None, None, previous, {})
    maximum = estimate_tokens(prompt) + int(estimate_tokens(previous) * 1.5) + 200
    client = FakeLLMClient(_EDITED)

    with pytest.raises(GeneratorError, match="Authoritative generation input"):
        _edit_generator(tmp_path, maximum, client).generate(FeatureModel(), make_spec(), previous_html="<p>x</p>" * 4500, spec_changes={})
    with pytest.raises(GeneratorError, match="Authoritative generation input"):
        _edit_generator(tmp_path, maximum, client).generate(FeatureModel(), make_spec())

    assert client.calls == []


def test_required_facts_block_labels_only_the_ambiguous_values():
    features = FeatureModel(business={"phone": ["053-242-7000"], "email": ["info@example.com"], "contact": ["영업시간: 09:00 - 18:00"]})

    block = HTMLGenerator._required_facts_block(features)

    assert "- 053-242-7000" in block and "- info@example.com" in block
    assert "전화:" not in block and "이메일:" not in block
    assert "- 영업시간: 09:00 - 18:00" in block
    assert "do not add or translate a label" in block

