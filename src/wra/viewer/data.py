from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any

from wra.core.publication import WINDOWS_DEVICE_NAMES, is_slug, published_html_path

MAX_JSON_BYTES = 20 * 1024 * 1024
DEFAULT_ASSET_FOLDER = "assets"
RESERVED_ASSET_ROOTS = {"final", "original", "iteration", "iterations", "data"}
ARTIFACTS = {"design": "design.json", "validation": "validation.json", "evaluation": "evaluation.json", "browser": "browser.json"}
SCORE_KEYS = ("design_completeness", "visual_hierarchy", "design_consistency", "content_preservation", "ux", "readability", "responsive_design", "originality", "html_quality")


@dataclass(frozen=True)
class Iteration:
    number: int
    directory: Path
    slug: str
    evaluation: dict[str, Any] | None
    validation: dict[str, Any] | None

    @property
    def name(self) -> str:
        return f"iter{self.number}"

    @property
    def score(self) -> float | None:
        return _number((self.evaluation or {}).get("overall_score"))

    @property
    def valid(self) -> bool | None:
        return None if self.validation is None else self.validation.get("valid")

    @property
    def has_html(self) -> bool:
        return artifact_file(self.directory.parent.parent, self.directory / f"{self.slug}.html") is not None


@dataclass(frozen=True)
class Run:
    run_id: str
    directory: Path
    result: dict[str, Any] | None
    features: dict[str, Any] | None
    iterations: list[Iteration] = field(default_factory=list)
    slug: str = ""
    slugs: list[str] = field(default_factory=list)

    @property
    def best_iteration(self) -> int | None:
        return _number((self.page_result or {}).get("best_iteration"))

    @property
    def best_score(self) -> float | None:
        return _number((self.page_result or {}).get("best_score"))

    @property
    def site_iteration(self) -> int | None:
        return _number((self.result or {}).get("best_iteration", self.best_iteration))

    @property
    def site_score(self) -> float | None:
        return _number((self.result or {}).get("best_score", self.best_score))

    @property
    def site_evaluation_stale(self) -> bool:
        pages = _pages(self.result)
        return bool((self.result or {}).get("evaluation_stale")) or any(isinstance(page, dict) and page.get("evaluation_stale") is True for page in pages.values())

    @property
    def page_result(self) -> dict[str, Any] | None:
        pages = _pages(self.result)
        page = pages.get(self.slug)
        return page if isinstance(page, dict) and page else (self.result if not pages else None)

    @property
    def title(self) -> str:
        return self._feature_field("metadata", "title")

    @property
    def site_type(self) -> str:
        return self._feature_field("site", "type")

    def _feature_field(self, section: str, key: str) -> str:
        block = (self.features or {}).get(section)
        value = block.get(key) if isinstance(block, dict) else None
        return value if isinstance(value, str) and value else "-"

    @property
    def has_final(self) -> bool:
        return final_file(self.directory, self.slug, self.result) is not None

    @property
    def has_original(self) -> bool:
        return artifact_file(self.directory, self.directory / "data" / self.slug / "original.html") is not None

    @property
    def publication_status(self) -> str:
        if self.result is None:
            return "미완료"
        published = sum(final_file(self.directory, slug, self.result) is not None for slug in self.slugs)
        if published and published == len(self.slugs):
            return "final"
        if published:
            return "부분 발행"
        return "실패" if self.result.get("failed_pages") else "미완료"


def _artifact_path(root: Path, path: Path) -> Path | None:
    try:
        base = root.resolve()
        expected = base / path.relative_to(root)
        resolved = expected.resolve()
        return resolved if resolved == expected and resolved.is_relative_to(base) else None
    except (OSError, RuntimeError, ValueError):
        return None


def artifact_file(root: Path, path: Path) -> Path | None:
    target = _artifact_path(root, path)
    return target if target is not None and target.is_file() else None


def final_file(run_dir: Path, slug: str, result: dict[str, Any] | None) -> Path | None:
    pages = _pages(result)
    if pages and slug not in pages:
        return None
    target = published_html_path(run_dir, slug, pages.get(slug))
    return target if target is not None and target.is_file() else None


def _number(value: Any) -> Any:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return value if math.isfinite(float(value)) else None
    except OverflowError:
        return None


def _pages(result: dict[str, Any] | None) -> dict[str, Any]:
    pages = (result or {}).get("pages")
    return pages if isinstance(pages, dict) else {}


def read_json(path: Path, *, root: Path | None = None) -> dict[str, Any] | None:
    path = artifact_file(root or path.parent, path)
    if path is None:
        return None
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    except (ValueError, RecursionError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def page_slugs(run_dir: Path, result: dict[str, Any] | None) -> list[str]:
    """The run's pages, entry first: the order the pipeline recorded them in.

    Falling back to the directory listing puts them in alphabetical order, which
    is not the entry page's order, so the recorded entry is pulled to the front
    when the run says which one it is.
    """
    recorded = [slug for slug in _pages(result) if is_slug(slug)]
    data_dir = _artifact_path(run_dir, run_dir / "data")
    found = sorted(item.name for item in data_dir.iterdir() if is_slug(item.name) and _artifact_path(data_dir, item) and item.is_dir()) if data_dir and data_dir.is_dir() else []
    slugs = recorded + [slug for slug in found if slug not in recorded]
    entry = (result or {}).get("entry")
    if entry in slugs:
        slugs = [entry] + [slug for slug in slugs if slug != entry]
    return slugs


def load_iterations(run_dir: Path, slug: str) -> list[Iteration]:
    iterations_dir = _artifact_path(run_dir, run_dir / "iterations")
    if iterations_dir is None or not iterations_dir.is_dir():
        return []
    iterations = []
    for directory in iterations_dir.iterdir():
        if not directory.name.startswith("iter") or _artifact_path(iterations_dir, directory) is None or not directory.is_dir():
            continue
        try:
            number = int(directory.name.removeprefix("iter"))
        except ValueError:
            continue
        data_dir = directory / "data" / slug
        if _artifact_path(run_dir, data_dir) is None or not data_dir.is_dir():
            continue
        iterations.append(Iteration(number, directory, slug, read_json(data_dir / "evaluation.json", root=run_dir), read_json(data_dir / "validation.json", root=run_dir)))
    return sorted(iterations, key=lambda item: item.number)


def load_run(output_root: Path, run_id: str, slug: str | None = None) -> Run | None:
    run_dir = safe_run_dir(output_root, run_id)
    if run_dir is None:
        return None
    result = read_json(run_dir / "result.json", root=run_dir)
    slugs = page_slugs(run_dir, result)
    selected = slug if slug in slugs else (slugs[0] if slugs else "")
    features = read_json(run_dir / "data" / selected / "features.json", root=run_dir) if selected else None
    return Run(run_id, run_dir, result, features, load_iterations(run_dir, selected), selected, slugs)


def list_runs(output_root: Path) -> list[Run]:
    if not output_root.is_dir():
        return []
    runs = [load_run(output_root, directory.name) for directory in output_root.iterdir() if directory.is_dir()]
    return sorted((run for run in runs if run is not None), key=lambda run: run.run_id, reverse=True)


def safe_run_dir(output_root: Path, run_id: str) -> Path | None:
    if not run_id or ":" in run_id or "/" in run_id or "\\" in run_id or run_id in {".", ".."}:
        return None
    run_dir = _artifact_path(output_root, output_root / run_id)
    if run_dir is None or not run_dir.is_dir():
        return None
    return run_dir


def asset_folder(run_dir: Path) -> str:
    """The folder under the run that holds its media, as the run recorded it.

    A run directory is not trusted, so a recorded value that is not a plain
    relative folder resolving inside the run falls back to `assets`.
    """
    recorded = (read_json(run_dir / "result.json", root=run_dir) or {}).get("asset_directory")
    if not isinstance(recorded, str) or not recorded or not recorded.isprintable() or recorded[0] in "/\\" or ":" in recorded or "\\" in recorded:
        return DEFAULT_ASSET_FOLDER
    parts = recorded.split("/")
    if any(part in {"", ".", ".."} or part.endswith((".", " ")) or part.startswith(" ") for part in parts):
        return DEFAULT_ASSET_FOLDER
    if parts[0].lower() in RESERVED_ASSET_ROOTS or parts[0].startswith("."):
        return DEFAULT_ASSET_FOLDER
    base = run_dir.resolve()
    try:
        resolved = (base / recorded).resolve()
    except (OSError, ValueError):
        return DEFAULT_ASSET_FOLDER
    if base not in resolved.parents:
        return DEFAULT_ASSET_FOLDER
    root = resolved.relative_to(base).parts[0]
    return DEFAULT_ASSET_FOLDER if root.lower() in RESERVED_ASSET_ROOTS or root.startswith(".") else recorded


def iteration_artifacts(iteration: Iteration) -> list[str]:
    data_dir = iteration.directory / "data" / iteration.slug
    return [key for key, filename in ARTIFACTS.items() if read_json(data_dir / filename, root=iteration.directory.parent.parent) is not None]


def criteria_scores(evaluation: dict[str, Any] | None) -> list[tuple[str, float | None, str]]:
    if not evaluation:
        return []
    rows = []
    for key in SCORE_KEYS:
        entry = evaluation.get(key)
        if isinstance(entry, dict):
            rows.append((key, _number(entry.get("score")), entry.get("feedback") or ""))
    return rows


def score_band(score: float | None, high: float, mid: float) -> str:
    if score is None:
        return "none"
    if score >= high:
        return "high"
    return "mid" if score >= mid else "low"
