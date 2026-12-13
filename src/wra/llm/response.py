import json
import re
from typing import Any


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_THINK_OPEN_RE = re.compile(r"<think>.*$", re.IGNORECASE | re.DOTALL)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


def _json_object_candidates(response: str) -> list[str]:
    """Return complete JSON object candidates embedded in arbitrary text."""
    candidates: list[str] = []
    decoder = json.JSONDecoder()
    start = 0

    while True:
        index = response.find("{", start)
        if index < 0:
            break
        try:
            _, end = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            start = index + 1
            continue
        candidates.append(response[index:index + end].strip())
        start = index + 1

    return candidates


def json_root_text(response: str) -> str:
    """The text the model meant as its JSON object, with its wrappers removed.

    Reasoning blocks, Markdown fences, and prose all sit in front of the object
    the caller asked for. A truncation check has to look past them: a response
    cut off mid-object still starts with "```json" or "Here is the spec".
    """
    normalized = response.lstrip("\ufeff").strip()
    normalized = _THINK_BLOCK_RE.sub("", normalized).strip()
    normalized = _THINK_OPEN_RE.sub("", normalized).strip()

    opening = None if normalized.startswith("{") else re.search(r"```(?:json)?[^\S\n]*\r?\n?", normalized, flags=re.IGNORECASE)
    if opening:
        after = normalized[opening.end():]
        # Valid JSON strings cannot contain raw newlines, so a closing fence on
        # its own line never appears inside a JSON string literal.
        closing = re.search(r"(?:^|\r?\n)[ \t]*```", after)
        if closing:
            return after[:closing.start()].strip()
        # Handle single-line fenced JSON like ```{"a": "```"}``` without
        # stripping an incomplete string that happened to stop on ```.
        trimmed = after.rstrip()
        if trimmed.endswith("```") and trimmed[:-3].rstrip().endswith("}"):
            return trimmed[:-3].strip()
        index = after.find("{")
        if index >= 0:
            return after[index:].strip()
        return after.strip()

    if not normalized.startswith("{"):
        index = normalized.find("{")
        if index >= 0:
            return normalized[index:].strip()
    return normalized


def normalize_json_response(response: str) -> str:
    """Normalize common LLM wrappers around a JSON object.

    LLMs can return Markdown fences, reasoning, prose, or even a malformed
    first JSON attempt followed by a corrected JSON attempt. Prefer a complete
    JSON object from a fenced block; otherwise find complete JSON objects in
    the surrounding text. Malformed/truncated JSON is left untouched so the
    caller can report a real parsing failure.
    """
    normalized = response.lstrip("\ufeff").strip()
    normalized = _THINK_BLOCK_RE.sub("", normalized).strip()
    normalized = _THINK_OPEN_RE.sub("", normalized).strip()

    fenced_candidates: list[str] = []
    for match in _JSON_FENCE_RE.finditer(normalized):
        candidate = match.group(1).strip()
        try:
            data: Any = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            fenced_candidates.append(candidate)

    if fenced_candidates:
        return max(fenced_candidates, key=len)

    candidates = _json_object_candidates(normalized)
    valid_candidates: list[str] = []
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            valid_candidates.append(candidate)

    if valid_candidates:
        return max(valid_candidates, key=len)

    return normalized
