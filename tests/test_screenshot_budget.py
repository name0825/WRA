import io
import json

import pytest
from ollama import ResponseError
from PIL import Image

from wra.browser.models import BrowserConfig, BrowserEvaluationResult, BrowserViewportResult
from wra.core.models import FeatureModel
from wra.evaluator.llm import LLMEvaluator
from wra.evaluator.screenshots import MAX_IMAGE_SHRINKS, generate_with_image_shrink, is_image_budget_error, screenshot_pixels
from wra.evaluator.visual_check import VisualInspector
from wra.llm.client import LLMClient
from tests.test_llm_evaluator import _evaluation_response, make_spec


def _over_limit() -> ResponseError:
    return ResponseError("Request images exceed 32 megapixels in total", 413)


def _png(tmp_path, name: str, size=(2000, 2000)) -> str:
    path = tmp_path / name
    Image.new("RGB", size, (255, 255, 255)).save(path)
    return str(path)


def _pixels(images) -> int:
    total = 0
    for image in images:
        with Image.open(io.BytesIO(image) if isinstance(image, bytes) else image) as opened:
            total += opened.width * opened.height
    return total


def test_shrink_helper_retries_a_413_with_at_most_half_the_pixels(tmp_path) -> None:
    paths = [_png(tmp_path, "a.png")]
    seen = []

    def generate(images):
        seen.append(images)
        if len(seen) == 1:
            raise _over_limit()
        return "ok"

    response, used = generate_with_image_shrink(generate, paths, list(paths), None, "test")
    assert response == "ok"
    assert len(seen) == 2
    assert _pixels(seen[0]) == screenshot_pixels(paths)
    assert _pixels(seen[1]) <= screenshot_pixels(paths) // 2
    assert used is seen[1]


def test_shrink_helper_does_not_retry_other_errors(tmp_path) -> None:
    paths = [_png(tmp_path, "a.png")]
    calls = []

    def generate(images):
        calls.append(images)
        raise ResponseError("boom", 500)

    with pytest.raises(ResponseError):
        generate_with_image_shrink(generate, paths, list(paths), None, "test")
    assert len(calls) == 1
    assert not is_image_budget_error(RuntimeError("413"))


def test_shrink_helper_gives_up_after_the_maximum_shrinks(tmp_path) -> None:
    paths = [_png(tmp_path, "a.png", (6000, 6000))]
    calls = []

    def generate(images):
        calls.append(images)
        raise _over_limit()

    with pytest.raises(ResponseError):
        generate_with_image_shrink(generate, paths, list(paths), None, "test")
    assert len(calls) == MAX_IMAGE_SHRINKS + 1


class RejectOnceClient(LLMClient):
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[dict] = []

    def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
        self.calls.append({"prompt": prompt, **kwargs})
        if len(self.calls) == 1:
            raise _over_limit()
        return self.response


def _browser(tmp_path) -> BrowserEvaluationResult:
    return BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="desktop", width=2000, height=2000, screenshot_path=_png(tmp_path, "desktop.png"))])


def test_llm_evaluator_survives_one_413_with_smaller_images(tmp_path) -> None:
    prompt_path = tmp_path / "system.md"
    prompt_path.write_text("Evaluate this page.", encoding="utf-8")
    client = RejectOnceClient(_evaluation_response())
    evaluator = LLMEvaluator(client, "evaluator-model", prompt_path=prompt_path, min_num_ctx=1000, max_num_ctx=32768, ceiling_num_ctx=32768, max_retries=1, growth_power=2.0)
    browser = _browser(tmp_path)
    result = evaluator.evaluate(FeatureModel(), make_spec(), "<html></html>", browser_result=browser)
    assert result.overall_score == 8
    assert len(client.calls) == 2
    assert _pixels(client.calls[1]["images"]) <= 2_000_000


def test_visual_inspector_survives_one_413_with_smaller_images(tmp_path) -> None:
    prompt_path = tmp_path / "visual.md"
    prompt_path.write_text("Inspect the screenshots.", encoding="utf-8")
    client = RejectOnceClient(json.dumps({"defects": []}))
    inspector = VisualInspector(client, prompt_path=prompt_path)
    assert inspector.inspect(_browser(tmp_path), "<html></html>", "vision-model") == []
    assert not inspector.last_check_failed
    assert len(client.calls) == 2
    assert _pixels(client.calls[1]["images"]) <= 2_000_000


def test_browser_config_defaults_evaluation_max_pixels_below_the_endpoint_cap() -> None:
    assert BrowserConfig().evaluation_max_pixels == 30_000_000
