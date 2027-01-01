from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import logging
import shutil
from statistics import fmean
from typing import Any
from urllib.parse import quote

from wra.core.asset_urls import rewrite_asset_urls
from wra.validator.brief_facts import MISSING_BRIEF_FACT_PREFIX
from wra.core.publication import PUBLICATIONS, export_page, prune_snapshots, recover_publication, replace_text, snapshot_page

logger = logging.getLogger(__name__)

DATA_DIRECTORY = "data"
ITERATIONS_DIRECTORY = "iterations"
EVIDENCE_FILES = ("design.json", "validation.json", "evaluation.json", "browser.json", "route.json", "feedback.json", "floor.json")

# Generated pages address media as `<asset_directory>/<file>`, which only
# resolves from the run directory itself. A copy saved deeper in the tree needs
# the same media reached by a longer path, and rewriting the reference beats
# duplicating a megabyte of images into every iteration.
def reroot_assets(html: str, prefix: str, asset_directory: str = "assets") -> str:
    """Point every `<asset_directory>/...` reference at the run directory from `prefix` deep."""
    if not prefix:
        return html
    roots = (asset_directory.casefold() + "/", quote(asset_directory).casefold() + "/")

    def prefix_url(url: str) -> str | None:
        return prefix + url if url.casefold().startswith(roots) else None

    return rewrite_asset_urls(html, prefix_url, rewrite_css=prefix_url)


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
    iteration: int | None
    score: float | None
    html: str
    browser_source: Path | None
    floor_violations: list[str] | None = None
    evaluation_stale: bool = False
    publication: str | None = None
    evidence: dict[str, Any] | None = None
    repaired: bool = False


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
    """Each page as it stood at `iteration`: its result then, or for a page that stopped early or missed that iteration its best one up to then, ranked as `outranks` does with the earliest winning ties, except that an adopted repair replaces the best before it."""
    entries: dict[str, _Best] = {}
    for slug in slugs:
        found = None
        for earlier in sorted(history):
            if earlier > iteration:
                break
            entry = history[earlier].get(slug)
            if entry is None:
                continue
            if earlier == iteration or found is None or entry.repaired or outranks(entry.score, len(entry.floor_violations or ()), found.score, len(found.floor_violations or ())):
                found = entry
        if found is None:
            return None
        entries[slug] = found
    return entries


def select_site_iteration(history: Mapping[int, Mapping[str, _Best]], slugs: Sequence[str], shared_findings: Mapping[int, Sequence[str]] | None = None) -> int | None:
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
        key = (sum(len(entry.floor_violations or ()) for entry in entries.values()), len((shared_findings or {}).get(iteration, ())), -fmean(scores), -min(scores), iteration)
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

    def __init__(self, run_dir: str | Path, save_mode: str, asset_directory: str = "assets", shared_source_validator: Callable[[Mapping[str, str]], Sequence[str]] | None = None) -> None:
        if save_mode not in {"all", "best"}:
            raise ValueError("output.save_mode must be 'all' or 'best'")
        self.run_dir = Path(run_dir)
        self.save_mode = save_mode
        self.asset_directory = asset_directory
        self._best: dict[str, _Best] = {}
        self._history: dict[int, dict[str, _Best]] = {}
        self._site: int | None = None
        self._completed = False
        self._published: dict[str, _Best] = {}
        self.shared_source_validator = shared_source_validator
        self._shared_findings: dict[int, Sequence[str]] = {}
        self._order: list[str] = []
        self._failed: dict[str, str] = {}
        self._kept: dict[str, dict[str, Any]] = {}
        self._finished = False
        self._interrupted = False
        self._errored = False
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

    def mark_finished(self, interrupted: bool = False, errored: bool = False) -> None:
        """Note in result.json that the run is over, so its status stops reading "running"."""
        self._finished = True
        self._interrupted = interrupted
        self._errored = errored
        self.write_result()

    def record_kept(self, slug: str, kept: dict[str, Any]) -> None:
        """Note in result.json which iteration a page was published from and why."""
        self._kept[slug] = kept
        self.write_result()

    def iteration_dir(self, iteration: int) -> Path:
        return self.run_dir / ITERATIONS_DIRECTORY / f"iter{iteration}"

    def page_data_dir(self, slug: str) -> Path:
        return self.run_dir / DATA_DIRECTORY / slug

    def save_prompt(self, iteration: int, slug: str, role: str, prompt: str) -> None:
        if self.save_mode != "all":
            return
        prompt_dir = self.iteration_dir(iteration) / DATA_DIRECTORY / slug / "prompts"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        (prompt_dir / f"{role}.md").write_text(prompt, encoding="utf-8")

    def save_iteration(self, iteration: int, slug: str, html: str, design_spec: Any | None = None, validation: Any | None = None, evaluation: Any | None = None, browser: Any | None = None, score: float | None = None, path: str | None = None, refine_failed: bool = False, adoptable: bool = True, floor_violations: Sequence[str] | None = None, base_iteration: int | None = None, reason: str | None = None, hard_regression: str | None = None, fallback: str | None = None, feedback: dict | None = None, repairs: bool = False, blocked: bool = False) -> IterationOutput:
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
                self._write_json(data_dir / "route.json", {"path": path, "refine_failed": refine_failed, "base_iteration": base_iteration, "reason": reason, "hard_regression": hard_regression, "fallback": fallback})
            if feedback is not None:
                self._write_json(data_dir / "feedback.json", feedback)
            if floor_violations is not None:
                self._write_json(data_dir / "floor.json", {"passed": not floor_violations, "violations": list(floor_violations)})
            logger.debug("Iteration artifacts saved: %s", iteration_dir)

        best = self._best.get(slug)
        # An iteration with no score failed validation and was never evaluated.
        # It must not replace a scored page: `_publish` writes the best straight
        # to the run root, so accepting it overwrites the good page with a
        # broken one -- and disagrees with the loop, which keeps the old best.
        if score is not None and adoptable:
            evidence = None
            if self.save_mode == "best":
                items = {"design.json": design_spec, "validation.json": validation, "evaluation.json": evaluation, "browser.json": browser, "feedback.json": feedback}
                if path is not None:
                    items["route.json"] = {"path": path, "refine_failed": refine_failed, "base_iteration": base_iteration, "reason": reason, "hard_regression": hard_regression, "fallback": fallback}
                if floor_violations is not None:
                    items["floor.json"] = {"passed": not floor_violations, "violations": list(floor_violations)}
                evidence = {name: self._dump(value) for name, value in items.items() if value is not None}
            entry = _Best(iteration=iteration, score=score, html=html, browser_source=self._browser_source(browser), floor_violations=list(floor_violations) if floor_violations is not None else None, evidence=evidence, repaired=repairs)
            if best is None or repairs or not blocked:
                self._history.setdefault(iteration, {})[slug] = entry
            if best is None or repairs or (not blocked and outranks(score, len(floor_violations or ()), best.score, len(best.floor_violations or ()))):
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

    def shared_findings(self, iteration: int) -> Sequence[str]:
        return self._shared_findings.get(iteration, ())

    def complete_iteration(self, iteration: int) -> None:
        """Choose the one iteration the whole site is published from, once every page has had its turn.

        Pages are redesigned one after another, so each one's own best would
        otherwise come from a different iteration and the published site
        would mix designs that were never meant to sit together.
        """
        self._completed = True
        if len(self._order) < 2:
            return
        if self.shared_source_validator is not None:
            entries = _site_entries(self._history, self._order, iteration)
            if entries is not None:
                self._shared_findings[iteration] = self.shared_source_validator({slug: entry.html for slug, entry in entries.items()})
        chosen = select_site_iteration(self._history, self._order, self._shared_findings)
        if chosen is None or chosen == self._site:
            return
        logger.info("Site iteration after iteration %d: %d", iteration, chosen)
        self._commit(_site_entries(self._history, self._order, chosen), chosen)

    def _current(self, slug: str) -> _Best | None:
        return self._published.get(slug) if self._site is not None else self._best.get(slug)

    def _publish(self, slug: str, fallback_html: str | None = None) -> Path:
        """Write a page's current best to the run root, with the run summary."""
        best = self._current(slug)
        if best is None:
            if fallback_html is None:
                raise ValueError(f"No HTML result is available to finalize for page '{slug}'")
            best = _Best(None, None, fallback_html, None)
        self._commit({**self._published, slug: best}, self._site)
        return self.run_dir / f"{slug}.html"

    def _commit(self, pages: dict[str, _Best], site: int | None) -> None:
        changed = {slug: entry for slug, entry in pages.items() if self._published.get(slug) is not entry}
        if not changed and site == self._site:
            return
        previous, previous_site = self._published, self._site
        multi = len(self._order) > 1
        pending = self.run_dir / PUBLICATIONS / ".pending"
        if multi:
            recover_publication(self.run_dir)
        for slug, entry in changed.items():
            self._write_evidence(slug, entry)
            if multi:
                if entry.publication is None:
                    entry.publication = snapshot_page(self.run_dir, slug, entry.html, entry.browser_source)
            else:
                replace_text(self.run_dir / f"{slug}.html", entry.html)
                browser_dir = self.page_data_dir(slug) / "browser"
                if browser_dir.exists():
                    shutil.rmtree(browser_dir)
                if entry.browser_source is not None:
                    browser_dir.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(entry.browser_source, browser_dir)
        if multi and changed:
            pending.touch()
        self._published, self._site = pages, site
        try:
            self.write_result()
        except BaseException:
            self._published, self._site = previous, previous_site
            raise
        if multi and changed:
            for slug, entry in changed.items():
                export_page(self.run_dir, slug, entry.publication)
            pending.unlink()
            referenced = {entry.publication for entry in pages.values() if entry.publication is not None}
            prune_snapshots(self.run_dir, referenced)
            for entry in [*self._best.values(), *(entry for pages_ in self._history.values() for entry in pages_.values())]:
                if entry.publication not in referenced:
                    entry.publication = None

    def replace_best_html(self, slug: str, html: str, floor_violations: Sequence[str]) -> None:
        best = self._current(slug)
        if best is not None:
            evidence = best.evidence
            if evidence is not None:
                evidence = {**evidence, "floor.json": self._dump({"passed": not floor_violations, "violations": list(floor_violations)})}
            repaired = replace(best, html=html, floor_violations=list(floor_violations), evaluation_stale=True, publication=None, evidence=evidence)
            if self._site is None:
                self._best[slug] = repaired
            else:
                pages = {**self._published, slug: repaired}
                if self.shared_source_validator is not None:
                    self._shared_findings[self._site] = self.shared_source_validator({key: entry.html for key, entry in pages.items()})
                self._commit(pages, self._site)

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
            best = self._published.get(slug)
            pages[slug] = {"best_iteration": best.iteration if best else None, "best_score": best.score if best else None}
            if best is not None and best.publication is not None:
                pages[slug]["publication"] = best.publication
            if best is not None and best.floor_violations is not None:
                pages[slug]["floor_met"] = not best.floor_violations
                pages[slug]["floor_violations"] = list(best.floor_violations)
            if best is not None and best.evaluation_stale:
                pages[slug]["evaluation_stale"] = True
            if slug in self._kept:
                pages[slug]["kept"] = dict(self._kept[slug])
            if slug in self._failed:
                pages[slug]["stopped_reason"] = self._failed[slug]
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
        result["status"] = "failed" if self._errored else "completed" if self._finished else "running"
        if self._failed:
            result["failed_pages"] = dict(self._failed)
            if self._finished:
                result["status"] = "stopped_early" if all(slug in self._published for slug in self._failed) else "failed"
        if self._interrupted:
            result["status"] = "interrupted"
        if self._site is not None:
            scores = [page["best_score"] for page in pages.values()]
            result["best_iteration"] = self._site
            result["best_score"] = fmean(scores)
            result["min_score"] = min(scores)
            if self.shared_source_validator is not None:
                result["shared_source_findings"] = list(self._shared_findings[self._site])
            if all("floor_met" in page for page in pages.values()):
                result["floor_met"] = all(page["floor_met"] for page in pages.values()) and not any(finding.startswith(MISSING_BRIEF_FACT_PREFIX) for finding in self._shared_findings.get(self._site, ()))
            if any(page.get("evaluation_stale") for page in pages.values()):
                result["evaluation_stale"] = True
        else:
            if entry and "floor_met" in pages[entry]:
                result["floor_met"] = pages[entry]["floor_met"]
            if entry and pages[entry].get("evaluation_stale"):
                result["evaluation_stale"] = True
        replace_text(path, json.dumps(result, ensure_ascii=False, indent=2))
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

    def _write_evidence(self, slug: str, entry: _Best) -> None:
        if self.save_mode != "best" or entry.iteration is None:
            return
        data_dir = self.page_data_dir(slug)
        data_dir.mkdir(parents=True, exist_ok=True)
        for name in EVIDENCE_FILES:
            (data_dir / name).unlink(missing_ok=True)
        for name, text in (entry.evidence or {}).items():
            (data_dir / name).write_text(text, encoding="utf-8")

    @staticmethod
    def _dump(value: Any) -> str:
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        elif hasattr(value, "__dataclass_fields__"):
            value = asdict(value)
        return json.dumps(value, ensure_ascii=False, indent=2)

    @staticmethod
    def _write_json(path: Path, value: Any) -> None:
        text = OutputManager._dump(value)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
