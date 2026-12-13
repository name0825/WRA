import json

from wra.core.models import FeatureModel
from wra.llm.client import LLMClient
from wra.refiner.script_fallback import repair_stubborn_script_mixing

TOKEN = "정보통신공학도를深造하고"
HTML = f"<!DOCTYPE html><html><body><p>현재 {TOKEN} 있으며, 학습합니다.</p></body></html>"
FEATURES = FeatureModel(content={"text": ["현재 정보통신공학도 학습합니다."]})


class SequenceClient(LLMClient):
    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.prompts: list[str] = []

    def generate(self, prompt: str, model: str, options=None, **kwargs) -> str:
        self.prompts.append(prompt)
        return self.replies[min(len(self.prompts), len(self.replies)) - 1]


def _reply(value: str) -> str:
    return json.dumps({TOKEN: value}, ensure_ascii=False)


def test_a_clean_page_costs_no_call() -> None:
    client = SequenceClient([])
    repaired, rewrites = repair_stubborn_script_mixing("<html><body><p>정보통신공학도</p></body></html>", FEATURES, client, "m")

    assert rewrites == [] and client.prompts == []


def test_retries_until_the_model_stops_echoing_the_corruption() -> None:
    client = SequenceClient([_reply(TOKEN), _reply("정보통신공학과를进修하고"), _reply("정보통신공학도를 심화하고")])
    repaired, rewrites = repair_stubborn_script_mixing(HTML, FEATURES, client, "m")

    assert "현재 정보통신공학도를 심화하고 있으며" in repaired
    assert rewrites == [f"'{TOKEN}' -> '정보통신공학도를 심화하고'"]
    assert len(client.prompts) == 3
    assert "深造" in client.prompts[1] and "进修" in client.prompts[2]


def test_leaves_the_page_unchanged_when_every_attempt_keeps_the_corruption() -> None:
    client = SequenceClient([_reply(TOKEN)])
    repaired, rewrites = repair_stubborn_script_mixing(HTML, FEATURES, client, "m", attempts=2)

    assert repaired == HTML
    assert rewrites == []
    assert len(client.prompts) == 2


def test_a_replacement_that_drops_a_hangul_run_of_the_token_is_rejected() -> None:
    html = "<!DOCTYPE html><html><body><p>서울特別시 시청</p></body></html>"
    features = FeatureModel(content={"text": ["서울시 시청"]})
    client = SequenceClient([
        json.dumps({"서울特別시": "N/A"}, ensure_ascii=False),
        json.dumps({"서울特別시": "서울"}, ensure_ascii=False),
        json.dumps({"서울特別시": "서울특별시"}, ensure_ascii=False),
    ])
    repaired, rewrites = repair_stubborn_script_mixing(html, features, client, "m")

    assert "서울특별시 시청" in repaired
    assert rewrites == ["'서울特別시' -> '서울특별시'"]
    assert len(client.prompts) == 3
