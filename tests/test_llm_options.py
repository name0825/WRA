import pytest
from pydantic import ValidationError

from wra.core.config import load_config
from wra.core.models import LLMOptions, ModelSpec, OllamaConfig, WRAConfig
from wra.llm import ollama as ollama_module
from wra.llm.ollama import OllamaClient
from wra.llm.role_options import RoleOptionsClient
from support import sample_config_data
from test_ollama_client import FakeUnderlyingClient


def _single_config(**single) -> WRAConfig:
    data = sample_config_data()
    data["models"] = {**data["models"], "single": {"enabled": True, "name": "pinned:26b", **single}}
    return WRAConfig.model_validate(data)


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate(self, prompt, model, options=None, images=None, *, think=None, format=None, timeout=None):
        self.calls.append({"model": model, "options": options, "images": images, "think": think, "format": format, "timeout": timeout})
        return "ok"


@pytest.mark.parametrize("field,value", [("top_p", 1.5), ("min_p", -0.1), ("top_k", 0), ("num_predict", 0), ("repeat_penalty", -1), ("repeat_last_n", -2), ("num_gpu", -1), ("num_thread", 0), ("num_batch", 0), ("temperature", -0.1)])
def test_llm_options_rejects_out_of_range(field, value) -> None:
    with pytest.raises(ValidationError):
        LLMOptions(**{field: value})


def test_as_dict_omits_none_and_non_option_fields() -> None:
    spec = ModelSpec(name="m", think=False, top_k=40, stop=["x"])
    assert spec.as_dict() == {"top_k": 40, "stop": ["x"]}
    assert OllamaConfig(base_url="http://h", temperature=0.5, seed=3).as_dict() == {"temperature": 0.5}


def test_stop_accepts_a_single_string() -> None:
    assert OllamaConfig(base_url="http://h", stop="<|user|>").stop == ["<|user|>"]
    assert ModelSpec(name="m").as_dict() == {}


def test_flat_keys_accepted_on_ollama_and_model_spec() -> None:
    assert OllamaConfig(base_url="http://h", top_p=0.9).top_p == 0.9
    assert ModelSpec(name="m", presence_penalty=-0.5).presence_penalty == -0.5


def test_bad_role_options_key_rejected() -> None:
    with pytest.raises(ValidationError):
        _single_config(role_options={"bogus": {"temperature": 0.1}})


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("key,value", [("name", "other:7b"), ("num_ctx", 8192), ("think", True), ("timeout", 30.0), ("temprature", 0.1)])
def test_role_options_non_option_key_rejected(enabled, key, value) -> None:
    with pytest.raises(ValidationError, match=rf"role_options\.vision: unknown option\(s\) '{key}'; allowed: temperature, num_predict"):
        _single_config(enabled=enabled, role_options={"vision": {key: value}})


@pytest.mark.parametrize("enabled", [True, False])
def test_role_options_valid_option_keys_accepted(enabled) -> None:
    config = _single_config(enabled=enabled, role_options={"vision": {"temperature": 0.1, "top_k": 5}})
    assert config.models.single.role_options["vision"].as_dict() == {"temperature": 0.1, "top_k": 5}


def test_single_mode_bad_role_option_key_reports_only_role_options_error() -> None:
    with pytest.raises(ValidationError) as exc:
        _single_config(role_options={"vision": {"name": "other"}})
    errors = exc.value.errors()
    assert len(errors) == 1
    assert "role_options.vision: unknown option(s) 'name'" in errors[0]["msg"]


def test_single_mode_folds_flat_options_and_role_options() -> None:
    config = _single_config(temperature=0.5, top_p=0.9, role_options={"evaluator": {"temperature": 0.2}, "generator": {"num_predict": -1}})
    assert config.models.evaluator[0].as_dict() == {"temperature": 0.2, "top_p": 0.9}
    assert config.models.generator[0].as_dict() == {"temperature": 0.5, "top_p": 0.9, "num_predict": -1}
    assert config.models.analyzer[0].as_dict() == {"temperature": 0.5, "top_p": 0.9}


def test_single_mode_excluded_role_keeps_own_pool_options() -> None:
    data = sample_config_data()
    data["models"] = {**data["models"], "evaluator": [{"name": "judge:26b", "top_k": 7}], "single": {"enabled": True, "name": "pinned:26b", "temperature": 0.5, "exclude_roles": ["evaluator"], "role_options": {"generator": {"temperature": 0.1}}}}
    config = WRAConfig.model_validate(data)
    assert config.models.evaluator[0].as_dict() == {"top_k": 7}
    assert config.models.generator[0].as_dict() == {"temperature": 0.1}


@pytest.mark.parametrize("enabled", [True, False])
def test_role_options_for_excluded_role_rejected(enabled) -> None:
    with pytest.raises(ValidationError, match="role_options.evaluator has no effect: evaluator is in exclude_roles"):
        _single_config(enabled=enabled, exclude_roles=["evaluator"], role_options={"evaluator": {"temperature": 0.1}})


@pytest.mark.parametrize("value", ["hot", 0.5, ["temperature"]])
def test_role_options_non_mapping_entry_rejected(value) -> None:
    with pytest.raises(ValidationError, match="role_options.evaluator"):
        _single_config(role_options={"evaluator": value})


def test_role_options_non_mapping_container_rejected() -> None:
    with pytest.raises(ValidationError, match="role_options must be a mapping"):
        _single_config(role_options=["evaluator"])


def test_vision_analyzer_receives_effective_options() -> None:
    from wra.cli import build_vision_analyzer

    data = sample_config_data()
    data["ollama"] = {**data["ollama"], "temperature": 0.7, "top_p": 0.8}
    data["input"] = {**data.get("input", {}), "vision": {"enabled": True}}
    data["models"] = {**data["models"], "vision": [{"name": "eye:7b", "temperature": 0.2}]}
    config = WRAConfig.model_validate(data)
    analyzer = build_vision_analyzer(config, RecordingClient())
    assert analyzer._llm_options == {"temperature": 0.2, "top_p": 0.8}


def test_role_client_looks_up_by_model_name_and_per_call_wins() -> None:
    inner = RecordingClient()
    client = RoleOptionsClient(inner, [ModelSpec(name="a", temperature=0.5, top_k=3), ModelSpec(name="b", temperature=0.9)])

    client.generate("p", "a", {"temperature": 0.1, "num_ctx": 8}, ["img"], think=True, format="f", timeout=5.0)
    client.generate("p", "b")
    client.generate("p", "unknown")

    assert inner.calls[0] == {"model": "a", "options": {"temperature": 0.1, "top_k": 3, "num_ctx": 8}, "images": ["img"], "think": True, "format": "f", "timeout": 5.0}
    assert inner.calls[1]["options"] == {"temperature": 0.9}
    assert inner.calls[2]["options"] is None


def test_role_client_rejects_same_name_with_different_options() -> None:
    with pytest.raises(ValueError, match="more than once"):
        RoleOptionsClient(RecordingClient(), [ModelSpec(name="a", temperature=0.1), ModelSpec(name="a", temperature=0.2)], "generator")
    RoleOptionsClient(RecordingClient(), [ModelSpec(name="a", temperature=0.1), ModelSpec(name="a", temperature=0.1, think=True)])


def test_precedence_global_spec_role_call(monkeypatch) -> None:
    monkeypatch.setattr(ollama_module, "Client", FakeUnderlyingClient)
    config = _single_config(temperature=0.5, role_options={"evaluator": {"temperature": 0.2}})
    base = OllamaClient("http://h", default_options=OllamaConfig(base_url="http://h", temperature=0.7, top_p=0.8).as_dict())
    client = RoleOptionsClient(base, config.models.evaluator)

    client.generate("p", "pinned:26b")
    client.generate("p", "pinned:26b", {"temperature": 0.1})
    spec_only = RoleOptionsClient(base, [ModelSpec(name="m", temperature=0.5)])
    spec_only.generate("p", "m")

    calls = base._get_client(None).calls
    assert calls[0]["options"] == {"temperature": 0.2, "top_p": 0.8}
    assert calls[1]["options"] == {"temperature": 0.1, "top_p": 0.8}
    assert calls[2]["options"] == {"temperature": 0.5, "top_p": 0.8}


def test_shipped_models_yaml_loads() -> None:
    config = load_config()
    assert config.ollama.as_dict() is not None
