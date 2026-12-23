import json

import httpx
import pytest

from wra.core.models import FeatureModel, FrameworkConfig
from wra.creator.creator import Creator, CreatorError
from wra.designer.planner import DesignPlanner
from wra.designer.recovery import RecoveryPolicy as DesignPolicy
from wra.generator.generator import GeneratorError, HTMLGenerator
from wra.generator.recovery import RecoveryPolicy
from wra.llm.recovery import is_timeout_error
from wra.refiner.refiner import HTMLRefiner, RefinerError

from test_creator import ASSETS, BRIEF, DRAFT, PROMPT
from test_designer import make_design_spec
from test_generator import make_spec
from test_refiner import _evaluation

TIMEOUT = httpx.ReadTimeout("timed out")


class SequenceClient:
    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def generate(self, prompt, model, options=None, **kwargs):
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _generator(client, tmp_path) -> HTMLGenerator:
    prompt = tmp_path / "system.md"
    prompt.write_text("Generate HTML.", encoding="utf-8")
    recovery = tmp_path / "recovery.md"
    recovery.write_text("Fix {failure_type}.\n{validation_errors}\nPrevious:\n{previous_response}", encoding="utf-8")
    return HTMLGenerator(client, "generator-model", FrameworkConfig(), prompt, recovery, RecoveryPolicy(max_retries=4))


def test_timeouts_are_recognised_through_a_cause_and_connection_errors_are_not():
    wrapped = RuntimeError("transport")
    wrapped.__cause__ = TIMEOUT

    assert is_timeout_error(TIMEOUT) and is_timeout_error(wrapped)
    assert not is_timeout_error(ConnectionError("refused"))
    assert not is_timeout_error(httpx.ConnectTimeout("connect"))


def test_generator_stops_after_two_consecutive_timeouts(tmp_path):
    client = SequenceClient(TIMEOUT)

    with pytest.raises(GeneratorError, match="after 2 attempts"):
        _generator(client, tmp_path).generate(FeatureModel(), make_spec())

    assert client.calls == 2


def test_generator_keeps_going_when_timeouts_are_not_consecutive(tmp_path):
    client = SequenceClient(TIMEOUT, "<div>broken</div>", TIMEOUT, "<div>broken</div>")

    with pytest.raises(GeneratorError, match="after 5 attempts"):
        _generator(client, tmp_path).generate(FeatureModel(), make_spec())

    assert client.calls == 5


def test_planner_stops_after_two_consecutive_timeouts():
    client = SequenceClient(TIMEOUT)

    with pytest.raises(RuntimeError, match="after 1 retries"):
        DesignPlanner(client, "designer-model", recovery_policy=DesignPolicy(max_retries=4)).plan(FeatureModel())

    assert client.calls == 2


def test_planner_keeps_going_after_a_single_timeout():
    client = SequenceClient(TIMEOUT, "{broken", TIMEOUT, json.dumps(make_design_spec()))

    DesignPlanner(client, "designer-model", recovery_policy=DesignPolicy(max_retries=4)).plan(FeatureModel())

    assert client.calls == 4


def test_creator_stops_after_two_consecutive_timeouts():
    client = SequenceClient(TIMEOUT)

    with pytest.raises(CreatorError, match=r"after 2 attempt\(s\)"):
        Creator(llm_client=client, model="test", prompt_path=PROMPT, max_retries=4).create(BRIEF, ASSETS)

    assert client.calls == 2


def test_creator_keeps_going_after_a_single_timeout():
    client = SequenceClient(TIMEOUT, "not json", TIMEOUT, json.dumps(DRAFT))

    Creator(llm_client=client, model="test", prompt_path=PROMPT, max_retries=4).create(BRIEF, ASSETS)

    assert client.calls == 4


def _refine(client, tmp_path) -> str:
    prompt = tmp_path / "system.md"
    prompt.write_text("Refine HTML.", encoding="utf-8")
    return HTMLRefiner(client, "refiner-model", prompt, max_retries=4).refine(FeatureModel(), "<!DOCTYPE html><html><head></head><body></body></html>", _evaluation())


@pytest.mark.parametrize("outcomes, attempts", [((TIMEOUT,), 2), ((TIMEOUT, "<div>broken</div>", TIMEOUT, "<div>broken</div>"), 5)])
def test_refiner_stops_only_after_two_consecutive_timeouts(tmp_path, outcomes, attempts):
    client = SequenceClient(*outcomes)

    with pytest.raises(RefinerError, match=rf"after {attempts} attempt\(s\)"):
        _refine(client, tmp_path)

    assert client.calls == attempts
