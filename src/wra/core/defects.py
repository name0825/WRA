import json
import re
from typing import Any

SELECTOR = re.compile(r"`([^`]+)`")
MAX_HISTORY_ITEMS = 30
MAX_FINDING_CHARS = 300
MAX_CHANGE_CHARS = 600


def defect_key(finding: str) -> str:
    head = SELECTOR.split(finding, maxsplit=1)[0]
    prefix = re.sub(r"\s+", " ", re.sub(r"\d+", "", head)).strip().lower()[:80]
    selectors = sorted({re.sub(r"\d+", "", selector) for selector in SELECTOR.findall(finding)})
    return f"{prefix}|{','.join(selectors)}"


def update_ledger(ledger: dict[str, dict], findings: list[str], iteration: int, inspection_findings: list[str] | None = None) -> dict[str, dict]:
    current: dict[str, str] = {}
    for finding in findings:
        current.setdefault(defect_key(finding), finding)
    updated: dict[str, dict] = {}
    for key, finding in current.items():
        before = ledger.get(key)
        if before is None:
            updated[key] = {"finding": finding, "status": "new", "iterations": 1, "source": "deterministic"}
        elif before["status"] == "fixed":
            updated[key] = {"finding": finding, "status": "reintroduced", "iterations": 1, "source": "deterministic"}
        else:
            updated[key] = {"finding": finding, "status": "persisting", "iterations": before["iterations"] + 1, "source": "deterministic"}
    for key, before in ledger.items():
        if key in current or before["source"] == "inspection":
            continue
        updated[key] = before if before["status"] == "fixed" else {**before, "status": "fixed", "fixed_in": iteration}
    for finding in inspection_findings or []:
        updated.setdefault(f"inspection:{defect_key(finding)}", {"finding": finding, "status": "inspection", "iterations": 1, "source": "inspection"})
    return updated


def defect_history(ledger: dict[str, dict], iteration: int, limit: int | None = MAX_HISTORY_ITEMS) -> list[dict]:
    """Open defects plus those fixed by the iteration just recorded, open ones first."""
    open_items = [entry for entry in ledger.values() if entry["status"] != "fixed"]
    fixed_items = [entry for entry in ledger.values() if entry["status"] == "fixed" and entry.get("fixed_in") == iteration]
    return [{"defect": entry["finding"][:MAX_FINDING_CHARS], "status": entry["status"], "iterations": entry["iterations"]} for entry in (open_items + fixed_items)[:limit]]


def defect_history_block(history: list[dict] | None) -> str:
    if not history:
        return ""
    return (
        "Defect history across iterations (persisting: still present; new: just appeared; reintroduced: came back after a fix; fixed: resolved; inspection: a visual inspector's observation, worded differently each run, so match it by meaning). "
        "Fix every open defect and do not bring a fixed one back:\n"
        f"{json.dumps(history, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )


def spec_diff(before: Any, after: Any) -> dict[str, dict]:
    changes: dict[str, dict] = {}
    _walk("", _plain(before), _plain(after), changes)
    return changes


def _plain(spec: Any) -> Any:
    return spec.model_dump(mode="json") if hasattr(spec, "model_dump") else spec


def _walk(path: str, before: Any, after: Any, changes: dict[str, dict]) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in [*before, *(key for key in after if key not in before)]:
            _walk(f"{path}.{key}" if path else str(key), before.get(key), after.get(key), changes)
    elif before != after:
        changes[path] = {"before": _clip(before), "after": _clip(after)}


def _clip(value: Any) -> Any:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value if len(text) <= MAX_CHANGE_CHARS else text[:MAX_CHANGE_CHARS] + "..."
