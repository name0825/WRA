from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import logging
import re
import shutil
from statistics import fmean
from typing import Any

logger = logging.getLogger(__name__)

DATA_DIRECTORY = "data"
ITERATIONS_DIRECTORY = "iterations"

# Generated pages address media as `<asset_directory>/<file>`, which only
# resolves from the run directory itself. A copy saved deeper in the tree needs
# the same media reached by a longer path, and rewriting the reference beats
# duplicating a megabyte of images into every iteration.
_SRCSET_RE = re.compile(r"""(srcset\s*=\s*)(["'])([^"']*)\2""", re.I)


def reroot_assets(html: str, prefix: str, asset_directory: str = "assets") -> str:
    """Point every `<asset_directory>/...` reference at the run directory from `prefix` deep."""
    if not prefix:
        return html
    asset_root = f"{asset_directory}/"
    escaped = re.escape(asset_root)
    attribute_re = re.compile(rf"""((?:src|href|poster|data-src)\s*=\s*["'])({escaped})""", re.I)
    url_re = re.compile(rf"""(url\(\s*["']?)({escaped})""", re.I)

    def prefix_srcset(match: re.Match[str]) -> str:
        candidates = []
        for candidate in match.group(3).split(","):
            piece = candidate.strip()
            if piece.startswith(asset_root):
                piece = prefix + piece
            if piece:
                candidates.append(piece)
        return f"{match.group(1)}{match.group(2)}{', '.join(candidates)}{match.group(2)}"

    html = attribute_re.sub(lambda match: match.group(1) + prefix + match.group(2), html)
    html = url_re.sub(lambda match: match.group(1) + prefix + match.group(2), html)
    return _SRCSET_RE.sub(prefix_srcset, html)


@dataclass(frozen=True)
class IterationOutput:
    iteration: int
    slug: str
    html_path: Path | None
    design_spec_path: Path | None
    validation_path: Path | None
    evaluation_path: Path | None
    browser_path: Path | None


@dataclass
class _Best:
    iteration: int
    score: float | None
    html: str
    browser_source: Path | None
    floor_violations: list[str] | None = None
    evaluation_stale: bool = False


def outranks(score: float | None, violations: int, best_score: float | None, best_violations: int) -> bool:
    if score is None:
        return False
    if best_score is None:
        return True
    if (violations == 0) != (best_violations == 0):
        return violations == 0
    if violations != best_violations:
        return violations < best_violations
    return score > best_score


def _site_entries(history: Mapping[int, Mapping[str, _Best]], slugs: Sequence[str], iteration: int) -> dict[str, _Best] | None:
    """Each page as it stood at `iteration`: its latest scored result up to then, so a page that stopped early or missed an iteration carries its last one."""
    entries: dict[str, _Best] = {}
    for slug in slugs:
        found = next((history[earlier][slug] for earlier in sorted(history, reverse=True) if earlier <= iteration and slug in history[earlier]), None)
        if found is None:
            return None
        entries[slug] = found
    return entries


def select_site_iteration(history: Mapping[int, Mapping[str, _Best]], slugs: Sequence[str]) -> int | None:
    """The iteration whose pages, taken together, make the best site: fewest unmet floors, then highest mean score, then highest lowest score, then earliest."""
    if len(slugs) < 2:
        return None
    chosen: int | None = None
    chosen_key: tuple | None = None
    for iteration in sorted(history):
        entries = _site_entries(history, slugs, iteration)
        if entries is None:
            continue
        scores = [entry.score for entry in entries.values()]
        key = (sum(len(entry.floor_violations or ()) for entry in entries.values()), -fmean(scores), -min(scores), iteration)
        if chosen_key is None or key < chosen_key:
            chosen, chosen_key = iteration, key
    return chosen


class OutputManager:
    """Persist a run's artifacts: source material per page, results per iteration.

        run_dir/
          <slug>.html              the best iteration of each page
          assets/                  media shared by every page
          data/<slug>/             that page's source material and best evidence
          iterations/iter<N>/
            <slug>.html            every page as it stood at iteration N
            data/<slug>/           that iteration's design, scores, and validation
    """

    def __init__(self, run_dir: str | Path, save_mode: str, asset_directory: str = "assets") -> None:
        if save_mode not in {"all", "best"}:
            raise ValueError("output.save_mode must be 'all' or 'best'")
        self.run_dir = Path(run_dir)
        self.save_mode = save_mode
        self.asset_directory = asset_directory
        self._best: dict[str, _Best] = {}
        self._history: dict[int, dict[str, _Best]] = {}
        self._site: int | None = None
        self._completed = False
        self._site_pages: dict[str, _Best] = {}
        self._order: list[str] = []
        self._failed: dict[str, str] = {}
        logger.debug("Output manager initialized: run_dir=%s save_mode=%s", self.run_dir, save_mode)

    def register_pages(self, slugs: list[str]) -> None:
        """Record the run's pages, entry first, before any of them is redesigned.

        Written straight away rather than at the end: until it exists, nothing on
        disk says which page is the entry, and a reader is left guessing from
        directory names in alphabetical order.
        """
        self._order = list(slugs)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.write_result()
        logger.info("Run pages registered: %s", self._order)

    def record_failure(self, slug: str, message: str) -> None:
        """Note in result.json that a page's iteration raised, so the loss is not silent."""
        self._failed[slug] = message
        self.write_result()

    def iteration_dir(self, iteration: int) -> Path:
        return self.run_dir / ITERATIONS_DIRECTORY / f"iter{iteration}"

    def page_data_dir(self, slug: str) -> Path:
        return self.run_dir / DATA_DIRECTORY / slug

    def save_iteration(self, iteration: int, slug: str, html: str, design_spec: Any | None = None, validation: Any | None = None, evaluation: Any | None = None, browser: Any | None = None, score: float | None = None, path: str | None = None, refine_failed: bool = False, adoptable: bool = True, floor_violations: Sequence[str] | None = None) -> IterationOutput:
        logger.info("Saving iteration artifacts: iteration=%d page=%s mode=%s score=%s", iteration, slug, self.save_mode, score if score is not None else "n/a")
        html_path = design_spec_path = validation_path = evaluation_path = browser_path = None
        if self.save_mode == "all":
            iteration_dir = self.iteration_dir(iteration)
            data_dir = iteration_dir / DATA_DIRECTORY / slug
            data_dir.mkdir(parents=True, exist_ok=True)
            html_path = iteration_dir / f"{slug}.html"
            # Two levels below the run directory: iterations/iter<N>/<slug>.html
            html_path.write_text(reroot_assets(html, "../../", self.asset_directory), encoding="utf-8")
            if design_spec is not None:
                design_spec_path = data_dir / "design.json"
                self._write_json(design_spec_path, design_spec)
            if validation is not None:
                validation_path = data_dir / "validation.json"
                self._write_json(validation_path, validation)
            if evaluation is not None:
                evaluation_path = data_dir / "evaluation.json"
                self._write_json(evaluation_path, evaluation)
            if browser is not None:
                browser_path = data_dir / "browser"
                self._copy_browser_artifacts(browser, browser_path)
                self._write_json(data_dir / "browser.json", browser)
            if path is not None:
                self._write_json(data_dir / "route.json", {"path": path, "refine_failed": refine_failed})
            if floor_violations is not None:
                self._write_json(data_dir / "floor.json", {"passed": not floor_violations, "violations": list(floor_violations)})
            logger.debug("Iteration artifacts saved: %s", iteration_dir)

        best = self._best.get(slug)
        # An iteration with no score failed validation and was never evaluated.
        # It must not replace a scored page: `_publish` writes the best straight
        # to the run root, so accepting it overwrites the good page with a
        # broken one -- and disagrees with the loop, which keeps the old best.
        if score is not None:
            entry = _Best(iteration=iteration, score=score, html=html, browser_source=self._browser_source(browser), floor_violations=list(floor_violations) if floor_violations is not None else None)
            self._history.setdefault(iteration, {})[slug] = entry
            if best is None or adoptable and outranks(score, len(floor_violations or ()), best.score, len(best.floor_violations or ())):
                self._best[slug] = entry
                logger.info("New best iteration for page '%s': iteration=%d score=%s", slug, iteration, score)
                # Publish now rather than at the end of the run. Termination is
                # normally disabled, so every run ends by being stopped, and a stop
                # that is not a clean interrupt never reaches finalize: a run killed
                # after two hours of iterating left `result.json` holding nulls and
                # no page at the run root. Once a site iteration is chosen, only
                # `complete_iteration` changes what is published.
                if self._site is None:
                    self._publish(slug)

        return IterationOutput(iteration, slug, html_path, design_spec_path, validation_path, evaluation_path, browser_path)

    @property
    def site_iteration(self) -> int | None:
        return self._site

    @property
    def iteration_completed(self) -> bool:
        return self._completed

    def page_iteration(self, slug: str) -> int | None:
        """The iteration a page is published from."""
        current = self._current(slug)
        return current.iteration if current is not None else None

    def complete_iteration(self, iteration: int) -> None:
        """Choose the one iteration the whole site is published from, once every page has had its turn.

        Pages are redesigned one after another, so each one's own best would
        otherwise come from a different iteration and the published site
        would mix designs that were never meant to sit together.
        """
        self._completed = True
        if len(self._order) < 2:
            return
        chosen = select_site_iteration(self._history, self._order)
        if chosen is None or chosen == self._site:
            return
        self._site = chosen
        self._site_pages = _site_entries(self._history, self._order, chosen)
        logger.info("Site iteration after iteration %d: %d", iteration, chosen)
        for slug in self._order:
            self._write_page(slug)
        self.write_result()

    def _current(self, slug: str) -> _Best | None:
        return self._site_pages.get(slug) or self._best.get(slug)

    def _publish(self, slug: str, fallback_html: str | None = None) -> Path:
        """Write a page's current best to the run root, with the run summary."""
        final_path = self._write_page(slug, fallback_html)
        self.write_result()
        return final_path

    def _write_page(self, slug: str, fallback_html: str | None = None) -> Path:
        best = self._current(slug)
        html = best.html if best is not None else fallback_html
        if html is None:
            raise ValueError(f"No HTML result is available to finalize for page '{slug}'")
        final_path = self.run_dir / f"{slug}.html"
        # Written beside `assets/`, so its references need no rerooting.
        final_path.write_text(html, encoding="utf-8")
        if best is not None:
            browser_dir = self.page_data_dir(slug) / "browser"
            if browser_dir.exists():
                shutil.rmtree(browser_dir)
            if best.browser_source is not None:
                browser_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(best.browser_source, browser_dir)
        return final_path

    def replace_best_html(self, slug: str, html: str, floor_violations: Sequence[str]) -> None:
        best = self._current(slug)
        if best is not None:
            best.html = html
            best.floor_violations = list(floor_violations)
            best.evaluation_stale = True

    def finalize(self, slug: str, fallback_html: str | None = None) -> Path:
        final_path = self._publish(slug, fallback_html=fallback_html)
        best = self._current(slug)
        logger.info("Output finalized: page=%s final=%s best_iteration=%s best_score=%s", slug, final_path, best.iteration if best else None, best.score if best else None)
        return final_path

    def write_result(self) -> Path:
        path = self.run_dir / "result.json"
        order = self._order or list(self._best)
        pages = {}
        for slug in order:
            best = self._current(slug)
            pages[slug] = {"best_iteration": best.iteration if best else None, "best_score": best.score if best else None}
            if best is not None and best.floor_violations is not None:
                pages[slug]["floor_met"] = not best.floor_violations
                pages[slug]["floor_violations"] = list(best.floor_violations)
            if best is not None and best.evaluation_stale:
                pages[slug]["evaluation_stale"] = True
        entry = next(iter(pages), None)
        result = {
            "save_mode": self.save_mode,
            "asset_directory": self.asset_directory,
            "pages": pages,
            # The entry page: the first one registered, and the one a reader
            # should be shown by default.
            "entry": entry,
            # Its numbers, repeated for a quick read of the run.
            "best_iteration": pages[entry]["best_iteration"] if entry else None,
            "best_score": pages[entry]["best_score"] if entry else None,
        }
        if self._failed:
            result["failed_pages"] = dict(self._failed)
        if self._site is not None:
            scores = [page["best_score"] for page in pages.values()]
            result["best_iteration"] = self._site
            result["best_score"] = fmean(scores)
            result["min_score"] = min(scores)
            if all("floor_met" in page for page in pages.values()):
                result["floor_met"] = all(page["floor_met"] for page in pages.values())
            if any(page.get("evaluation_stale") for page in pages.values()):
                result["evaluation_stale"] = True
        else:
            if entry and "floor_met" in pages[entry]:
                result["floor_met"] = pages[entry]["floor_met"]
            if entry and pages[entry].get("evaluation_stale"):
                result["evaluation_stale"] = True
        self._write_json(path, result)
        return path

    @staticmethod
    def _browser_source(browser: Any | None) -> Path | None:
        if browser is None or not getattr(browser, "enabled", False):
            return None
        paths = [getattr(viewport, "screenshot_path", None) for viewport in getattr(browser, "viewports", [])]
        valid = [Path(path) for path in paths if path]
        return valid[0].parent if valid else None

    @staticmethod
    def _copy_browser_artifacts(browser: Any | None, destination: Path) -> Path | None:
        source = OutputManager._browser_source(browser)
        if source is None or not source.exists():
            return None
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, destination, dirs_exist_ok=True)
        return destination

    @staticmethod
    def _write_json(path: Path, value: Any) -> None:
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        elif hasattr(value, "__dataclass_fields__"):
            value = asdict(value)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
