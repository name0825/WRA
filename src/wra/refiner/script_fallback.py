import json
import logging
import re
from pathlib import Path

from wra.core.models import FeatureModel
from wra.generator.script_repair import _FOREIGN_RUN_RE, _rewrite_text_nodes, _sentence_context
from wra.llm.client import LLMClient
from wra.llm.response import normalize_json_response
from wra.validator.tokens import all_source_text, extract_visible_text, find_script_mixing_tokens

logger = logging.getLogger(__name__)


def _foreign_characters(token: str, source_text: str) -> str:
    return "".join(dict.fromkeys(character for character in "".join(_FOREIGN_RUN_RE.findall(token)) if character not in source_text))



def repair_stubborn_script_mixing(
    html: str,
    features: FeatureModel,
    llm_client: LLMClient,
    model: str,
    prompt_path: str | Path = "prompts/refiner/script_repair.md",
    *,
    attempts: int = 4,
    think: bool | None = None,
    timeout: float | None = None,
) -> tuple[str, list[str]]:
    """Clear leaked-script tokens that the first repair pass left in place.

    The first pass accepts only an LLM answer free of script mixing, and a model
    that wrote the corruption tends to repeat it. Each retry names the forbidden
    characters and the answers already refused. A token still unresolved after
    the last attempt is left unchanged.
    """
    pending = find_script_mixing_tokens(html, features)
    if not pending:
        return html, []

    visible_text = extract_visible_text(html)
    source_text = all_source_text(features)
    template = Path(prompt_path).read_text(encoding="utf-8")
    literals = {
        token: [run for run in dict.fromkeys(re.findall(r"[A-Za-z]+", token) + _FOREIGN_RUN_RE.findall(token)) if run in source_text]
        for token in pending
    }
    rejected: dict[str, list[str]] = {token: [] for token in pending}
    replacements: dict[str, str] = {}

    for _ in range(attempts):
        if not pending:
            break
        items = [
            {
                "token": token,
                "sentence": _sentence_context(visible_text, token),
                "forbidden": _foreign_characters(token, source_text),
                "rejected": rejected[token],
                "preserve_literals": literals[token],
            }
            for token in pending
        ]
        prompt = f"{template}\n\nTokens:\n{json.dumps(items, ensure_ascii=False)}"
        try:
            data = json.loads(normalize_json_response(llm_client.generate(prompt=prompt, model=model, think=think, timeout=timeout)))
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
        except Exception:
            logger.warning("Script-mixing retry call failed: %s", pending)
            continue
        unresolved = []
        for token in pending:
            replacement = data.get(token)
            if (
                isinstance(replacement, str)
                and replacement.strip()
                and replacement != token
                and not any(character in replacement for character in "<>&")
                and not find_script_mixing_tokens(replacement, features)
                and all(replacement.count(literal) >= token.count(literal) for literal in literals[token])
                and all(replacement.count(run) >= token.count(run) for run in re.findall(r"[가-힣]+", token))
            ):
                replacements[token] = replacement.strip()
                continue
            if isinstance(replacement, str):
                rejected[token].append(replacement)
            unresolved.append(token)
        pending = unresolved

    if not replacements:
        return html, []
    used: set[str] = set()
    repaired = _rewrite_text_nodes(html, replacements, used)
    return repaired, [f"'{token}' -> '{replacement}'" for token, replacement in replacements.items() if token in used]
