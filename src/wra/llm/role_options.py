from collections.abc import Sequence
from typing import Any

from wra.core.models import ModelSpec

from .client import LLMClient


class RoleOptionsClient(LLMClient):
    """Applies each pooled model's configured sampling options to its requests."""

    def __init__(self, inner: LLMClient, pool: Sequence[ModelSpec], role: str = "") -> None:
        self._inner = inner
        self._options_by_model: dict[str, dict[str, Any]] = {}
        for spec in pool:
            options = spec.as_dict()
            previous = self._options_by_model.setdefault(spec.name, options)
            if previous != options:
                raise ValueError(f"models.{role or 'pool'}: model {spec.name!r} is listed more than once with different options")

    def generate(
        self,
        prompt: str,
        model: str,
        options: dict[str, Any] | None = None,
        images: list[str | bytes] | None = None,
        *,
        think: bool | None = None,
        format: str | dict | None = None,
        timeout: float | None = None,
    ) -> str:
        merged = {**self._options_by_model.get(model, {}), **(options or {})}
        return self._inner.generate(prompt, model, merged or None, images, think=think, format=format, timeout=timeout)
