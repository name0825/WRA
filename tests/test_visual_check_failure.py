import json

from wra.browser.models import BrowserEvaluationResult, BrowserViewportResult
from wra.evaluator.visual_check import VisualInspector
from wra.llm.client import LLMClient


class _Client(LLMClient):
    def __init__(self, response: str) -> None:
        self.response = response

    def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
        return self.response


def _inspector(tmp_path, response: str) -> VisualInspector:
    prompt_path = tmp_path / "visual.md"
    prompt_path.write_text("Inspect the screenshots.", encoding="utf-8")
    return VisualInspector(_Client(response), prompt_path=prompt_path)


def _browser() -> BrowserEvaluationResult:
    return BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="desktop", width=1440, height=900, screenshot_path="desktop.png")])


def test_unparseable_reply_is_flagged_as_a_failed_check(tmp_path):
    inspector = _inspector(tmp_path, "not json")

    assert inspector.inspect(_browser(), "<html></html>", model="vision-model") == []
    assert inspector.last_check_failed is True


def test_clean_reply_is_not_flagged(tmp_path):
    inspector = _inspector(tmp_path, json.dumps({"defects": []}))

    assert inspector.inspect(_browser(), "<html></html>", model="vision-model") == []
    assert inspector.last_check_failed is False


def test_flag_resets_on_the_next_successful_call(tmp_path):
    inspector = _inspector(tmp_path, "not json")
    inspector.inspect(_browser(), "<html></html>", model="vision-model")
    inspector._llm_client.response = json.dumps({"defects": []})

    inspector.inspect(_browser(), "<html></html>", model="vision-model")

    assert inspector.last_check_failed is False
