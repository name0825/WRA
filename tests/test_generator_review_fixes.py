import json

import pytest

from wra.core.models import FeatureModel, FrameworkConfig
from wra.generator.fixed_trap_repair import _inject_style
from wra.generator.generator import HTMLGenerator
from wra.generator.js_repair import find_inline_scripts, repair_js_syntax
from wra.generator.recovery import RecoveryPolicy
from wra.generator.reveal_repair import _selectors
from wra.generator.script_repair import repair_script_mixing
from wra.llm.client import LLMClient

from tests.test_generator import FakeLLMClient as GeneratorClient, make_spec

_VALID = '<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"></head><body></body></html>'


class _Client(LLMClient):
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls = 0

    def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
        self.calls += 1
        return self.response


def _checker(errors: dict[str, str], omit: set[str] = frozenset()):
    def checker(html: str) -> dict[str, str | None]:
        return {source: errors.get(source) for _, _, source in find_inline_scripts(html) if source not in omit}

    return checker


def test_js_repair_rejects_replacement_the_checker_did_not_report_on() -> None:
    broken, fixed = "var x = 1 +;", "var x = 1+1;"
    html = f"<html><body><script>{broken}</script></body></html>"

    repaired, repairs = repair_js_syntax(html, _Client(f"```javascript\n{fixed}\n```"), "m", checker=_checker({broken: "SyntaxError: bad"}, omit={fixed}))

    assert repaired == html
    assert repairs == []


def test_js_repair_rejects_replacement_containing_closing_script_tag() -> None:
    broken, fixed = "var x = 1 +;", "var x = '</SCRIPT>';"
    html = f"<html><body><script>{broken}</script></body></html>"

    def checker(page: str) -> dict[str, str | None]:
        return {source: ("SyntaxError: bad" if source == broken else None) for _, _, source in find_inline_scripts(page)} | {fixed: None}

    repaired, repairs = repair_js_syntax(html, _Client(f"```javascript\n{fixed}\n```"), "m", checker=checker)

    assert repaired == html
    assert repairs == []


@pytest.mark.parametrize("close", ["</head>", "</head >"])
def test_inject_style_skips_head_close_inside_script_and_comment(close) -> None:
    html = f"<html><head><!-- </head> --><script>var s='</head>';</script>{close}<body></body></html>"

    injected = _inject_style(html, "a{}")

    assert "<!-- </head> --><script>var s='</head>';</script>" in injected
    assert injected.index('<style data-wra-repair="fixed-trap">') > injected.index("</script>")
    assert injected.index('<style data-wra-repair="fixed-trap">') < injected.index(close + "<body>")


def test_framework_tags_skip_head_close_inside_script() -> None:
    html = "<html><head><script>var s='</head>';</script></head ><body></body></html>"

    injected = HTMLGenerator._inject_framework_tags(html, '<script src="https://example.com/x.js"></script>')

    assert "var s='</head>';" in injected
    assert injected.index('src="https://example.com/x.js"') > injected.index("var s=")
    assert injected.index('src="https://example.com/x.js"') < injected.index("</head >")


@pytest.mark.parametrize(
    "response",
    [
        f"```html\n{_VALID}\n```\nNote: the page ends with </html>.",
        f"Here you go:\n```html\n{_VALID}\n```\nThe closing tag is </html>.",
        _VALID.replace("<body></body>", "<body><script>document.write('</html>')</script></body>") + "\nNote: </html>",
    ],
)
def test_extract_html_ignores_text_after_the_document(response) -> None:
    html = HTMLGenerator._extract_html(response)

    assert "Note" not in html and "closing tag" not in html
    assert html.endswith("</body></html>")


def test_extract_html_falls_back_when_a_nested_fence_truncates_the_fenced_block() -> None:
    page = "<!DOCTYPE html><html><head></head><body><pre>```js\nconsole.log(1)\n```</pre></body></html>"

    html = HTMLGenerator._extract_html(f"```html\n{page}\n```")

    assert html == page


def test_generator_keeps_reply_when_a_repair_pass_raises(tmp_path, monkeypatch) -> None:
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")

    def broken_pass(html, asset_root=None):
        raise RuntimeError("pass bug")

    monkeypatch.setattr("wra.generator.generator.repair_wide_tables", broken_pass)
    client = GeneratorClient(_VALID)
    generator = HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery_policy=RecoveryPolicy(max_retries=2))

    html = generator.generate(FeatureModel(), make_spec())

    assert "<html>" in html
    assert len(client.calls) == 1


def test_generator_classifies_failed_call_without_the_previous_reply(tmp_path, monkeypatch) -> None:
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    seen: list = []

    def spy(exc, response=None):
        seen.append(response)
        from wra.generator.recovery import HTMLRecoveryError

        return HTMLRecoveryError.UNKNOWN

    monkeypatch.setattr("wra.generator.generator.classify_exception", spy)
    responses = iter(["<html><head></head><body>" + "x" * 50, None])

    class Client(GeneratorClient):
        def generate(self, prompt, model, options=None, **kwargs):
            self.calls.append({"prompt": prompt})
            value = next(responses)
            if value is None:
                raise RuntimeError("connection reset")
            return value

    generator = HTMLGenerator(Client([]), "generator-model", FrameworkConfig(), prompt, recovery_policy=RecoveryPolicy(max_retries=1))

    with pytest.raises(Exception):
        generator.generate(FeatureModel(), make_spec())

    assert seen[-1] is None


def test_script_repair_reports_only_tokens_actually_replaced() -> None:
    html = "<!DOCTYPE html><html><body><p>빵집<b>幸福</b>빵집입니다.</p></body></html>"
    features = FeatureModel(content={"text": ["빵집입니다."]})
    client = _Client(json.dumps({"빵집幸福빵집입니다.": "빵집입니다."}, ensure_ascii=False))

    repaired, rewrites = repair_script_mixing(html, features, client, "m")

    assert client.calls == 1
    assert repaired == html
    assert rewrites == []


@pytest.mark.parametrize(
    "culprit, expected",
    [
        ({"id": "", "classes": ["md:opacity-0"]}, ".md\\:opacity-0"),
        ({"id": "", "classes": ["w-1/2"]}, ".w-1\\/2"),
        ({"id": "1hero", "classes": []}, "#\\31 hero"),
    ],
)
def test_reveal_selectors_are_css_escaped(culprit, expected) -> None:
    counts = {token: 1 for token in culprit["classes"]}

    assert _selectors({"culprits": [culprit], "counts": counts}) == [expected]
