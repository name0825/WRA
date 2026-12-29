import argparse
import json
import shutil
import statistics
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from playwright.sync_api import sync_playwright
from replay_craft import final_iter_dir, read_files_from

from wra.browser.contrast import CONTRAST_CANDIDATES_SCRIPT, contrast_failures, effective_background, measure_hover_contrast
from wra.browser.craft_audit import audit_issues, measure_craft_audit
from wra.browser.evaluator import CLIPPED_TEXT_SCRIPT, TEXT_OCCLUSION_SCRIPT, _localize_framework_cdns, _localize_google_fonts
from wra.browser.framework_cache import DEFAULT_CACHE_DIR
from wra.browser.guard import launch_guarded
from wra.browser.http_cache import DEFAULT_HTTP_CACHE_DIR
from wra.browser.craft_measure import _FINISH_ANIMATIONS, CRAFT_VIEWPORT, JS_OFF_SCRIPT, measure_craft, measure_focus_invisible, measure_reduced_motion_hidden
from wra.browser.reveal import reveal_animated_content
from wra.core.config import load_config
from wra.core.publication import is_slug, published_html_path
from wra.designer.schema import DesignSpec
from wra.generator.contrast_repair import repair_low_contrast
from wra.generator.focus_repair import repair_invisible_focus
from wra.generator.generator import _guarded
from wra.generator.hangul_wrap import measure_small_hangul_tracking, repair_hangul_wrap, repair_small_hangul_tracking
from wra.generator.motion_repair import _MOTION, _REDUCE_RULE, _page_css, repair_reduced_motion
from wra.generator.page_render import configure_preview_localization, new_guarded_page, page_loader
from wra.generator.theme_tokens import ensure_theme_skeleton
from wra.validator.craft import find_heading_level_skips
from wra.validator.visual import find_refinable_browser_defects
from wra.browser.models import BrowserEvaluationResult

TIMEOUT_MS = 10000


def _html_files(run_dir: Path, include_iterations: bool, index_only: bool = False) -> list[tuple[Path, Path]]:
    result_path = run_dir / "result.json"
    try:
        raw_manifest = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else None
    except (OSError, ValueError) as exc:
        print(f"{run_dir.name}: could not read result.json: {exc}", file=sys.stderr)
        raw_manifest = None
    manifest = raw_manifest if isinstance(raw_manifest, dict) else {}
    pages = manifest.get("pages")
    if not isinstance(pages, dict) or not pages:
        pages = {path.stem: None for path in sorted(run_dir.glob("*.html")) if is_slug(path.stem)}
    entry = manifest.get("entry", "index")
    files = []
    for slug, page in pages.items():
        if index_only and slug != entry:
            continue
        path = published_html_path(run_dir, slug, page)
        if path is not None and path.is_file():
            files.append((path, run_dir / f"{slug}.html"))
    if include_iterations:
        files.extend((path, path) for path in sorted(run_dir.glob("iterations/iter*/*.html")))
    return files


_BACKGROUND_SCRIPT = "() => [document.body, document.documentElement].map((el) => getComputedStyle(el).backgroundColor)"
_DARK_SCHEME_SCRIPT = "() => [getComputedStyle(document.documentElement).colorScheme, document.querySelector('meta[name=color-scheme]')?.content].some((value) => /dark/.test(value || ''))"


def _rest_contrast(page) -> dict[int, float]:
    reveal_animated_content(page, TIMEOUT_MS)
    worst: dict[int, float] = {}
    for width in (CRAFT_VIEWPORT["width"], 390):
        page.set_viewport_size({"width": width, "height": CRAFT_VIEWPORT["height"]})
        for candidate in page.query_selector("html").evaluate(CONTRAST_CANDIDATES_SCRIPT)["candidates"]:
            for failure in contrast_failures([candidate]):
                position = candidate["position"]
                worst[position] = min(failure.ratio, worst.get(position, failure.ratio))
    page.set_viewport_size(CRAFT_VIEWPORT)
    return worst


def _is_dark_page(page) -> bool:
    background = effective_background(page.evaluate(_BACKGROUND_SCRIPT))
    if background is None:
        return False
    linear = [v / 255 / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in background]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2] < 0.179


def _audit_page(browser, html: str, root: Path) -> dict:
    css = _page_css(html)
    with page_loader(root) as load:
        page = new_guarded_page(browser, root)
        try:
            page.set_viewport_size(CRAFT_VIEWPORT)
            load(page, html, wait_until="load", timeout=TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=TIMEOUT_MS)
            except Exception:
                pass
            dark = _is_dark_page(page)
            baseline = page.evaluate(JS_OFF_SCRIPT.replace(_FINISH_ANIMATIONS, ""))["hidden"]
            reduced, _ = measure_reduced_motion_hidden(page)
            record = {
                "dark": dark,
                "dark_scheme": page.evaluate(_DARK_SCHEME_SCRIPT),
                "motion": bool(_MOTION.search(css)),
                "reduced_motion_query": bool(_REDUCE_RULE.search(css)),
                "reduced_hidden_chars": max(0, reduced - baseline),
                "focus_invisible": measure_focus_invisible(page),
                "heading_skips": len(find_heading_level_skips(html)),
                "small_tracking": measure_small_hangul_tracking(page),
            }
            page.set_viewport_size({"width": 390, "height": CRAFT_VIEWPORT["height"]})
            record["small_tracking_390"] = measure_small_hangul_tracking(page)
            page.set_viewport_size(CRAFT_VIEWPORT)
            record["rest"] = sorted(_rest_contrast(page).values())
            hover = measure_hover_contrast(page)
            record["hover"] = [failure.ratio for failure in hover.failures]
            record.update(hover_skipped_unknown_bg=hover.skipped_unknown_bg, hover_unhoverable=hover.unhoverable, hover_unchecked=hover.unchecked)
        finally:
            page.context.close()
    return record


def _repair_page(html: str, root: Path, design_path: Path | None) -> tuple[str, bool]:
    themed = design_path is not None and design_path.is_file()
    if themed:
        html, _ = _guarded(ensure_theme_skeleton, html, DesignSpec.model_validate_json(design_path.read_text(encoding="utf-8")))
    html, _ = _guarded(repair_hangul_wrap, html)
    html, _ = _guarded(repair_small_hangul_tracking, html, asset_root=root)
    html, _ = _guarded(repair_reduced_motion, html)
    html, _ = _guarded(repair_low_contrast, html, asset_root=root)
    html, _ = _guarded(repair_invisible_focus, html, asset_root=root)
    return html, themed


def summarize(records: list[dict]) -> dict:
    measured = [r for r in records if "error" not in r]
    summary = {"pages": len(measured), "errors": len(records) - len(measured)}
    for name in ("hover", "rest"):
        summary[f"{name}_elements"] = sum(len(r[name]) for r in measured)
        summary[f"{name}_pages"] = sum(bool(r[name]) for r in measured)
        summary[f"{name}_pages_below_3"] = sum(any(ratio < 3 for ratio in r[name]) for r in measured)
    for name in ("hover_skipped_unknown_bg", "hover_unhoverable", "hover_unchecked"):
        summary[name] = sum(r[name] for r in measured)
    dark = [r for r in measured if r["dark"]]
    motion = [r for r in measured if r["motion"]]
    summary.update(
        dark_pages=len(dark),
        dark_with_scheme=sum(r["dark_scheme"] for r in dark),
        dark_without_scheme=sum(not r["dark_scheme"] for r in dark),
        motion_pages=len(motion),
        motion_with_reduce=sum(r["reduced_motion_query"] for r in motion),
        motion_without_reduce=sum(not r["reduced_motion_query"] for r in motion),
        reduced_hidden_pages=sum(r["reduced_hidden_chars"] > 0 for r in measured),
        reduced_hidden_chars=sum(r["reduced_hidden_chars"] for r in measured),
        focus_invisible_controls=sum(len(r["focus_invisible"]) for r in measured),
        focus_invisible_pages=sum(bool(r["focus_invisible"]) for r in measured),
        heading_skips=sum(r["heading_skips"] for r in measured),
        heading_skip_pages=sum(bool(r["heading_skips"]) for r in measured),
        small_tracking_elements=sum(len(r["small_tracking"]) for r in measured),
        small_tracking_pages=sum(bool(r["small_tracking"]) for r in measured),
        small_tracking_390_elements=sum(len(r["small_tracking_390"]) for r in measured),
        small_tracking_390_pages=sum(bool(r["small_tracking_390"]) for r in measured),
    )
    seconds = [r["repair_seconds"] for r in measured if "repair_seconds" in r]
    if seconds:
        summary.update(
            theme_skeleton_skipped=sum(not r["themed"] for r in measured),
            repair_seconds_median=round(statistics.median(seconds), 2),
            repair_seconds_max=round(max(seconds), 2),
        )
    return summary


def compare(before_path: Path, after_path: Path) -> None:
    before, after = [{r["file"]: r for r in json.loads(path.read_text(encoding="utf-8"))["pages"]} for path in (before_path, after_path)]
    common = [file for file in before if file in after and "error" not in before[file] and "error" not in after[file]]
    print(json.dumps({
        "compared_pages": len(common),
        "excluded": sorted((before.keys() | after.keys()) - set(common)),
        "before": summarize([before[file] for file in common]),
        "after": summarize([after[file] for file in common]),
    }, ensure_ascii=False, indent=1))


def audit_p0(files: list[Path], repair: bool, out: Path | None) -> None:
    config = load_config()
    configure_preview_localization(config.frameworks, config.browser.localize_web_fonts)
    records: list[dict] = []
    with sync_playwright() as playwright:
        for html_file in files:
            record = {"file": html_file.as_posix()}
            try:
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                    root = Path(temp) / "page"
                    shutil.copytree(html_file.parent, root, ignore=shutil.ignore_patterns("iterations", "data"))
                    html = html_file.read_text(encoding="utf-8")
                    if repair:
                        iter_dir = final_iter_dir(html_file.parent, html_file.stem)
                        started = time.perf_counter()
                        with ThreadPoolExecutor(1) as executor:
                            html, themed = executor.submit(_repair_page, html, root, iter_dir / "data" / html_file.stem / "design.json" if iter_dir else None).result()
                        record.update(repair_seconds=round(time.perf_counter() - started, 2), themed=themed)
                    browser = launch_guarded(playwright)
                    try:
                        record.update(_audit_page(browser, html, root))
                    finally:
                        browser.close()
            except Exception as exc:
                record["error"] = str(exc)[:300]
            records.append(record)
            print(f"[{len(records)}/{len(files)}] {record['file']} {record.get('error', '')}", file=sys.stderr, flush=True)
            if out:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps({"summary": summarize(records), "pages": records}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summarize(records), ensure_ascii=False, indent=1))


def audit_p2(files: list[Path], target_checks: bool, out: Path | None) -> None:
    config = load_config()
    records: list[dict] = []
    counts: Counter[str] = Counter()
    seconds: list[float] = []
    incomplete = 0
    with sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            for html_file in files:
                record = {"file": html_file.as_posix()}
                try:
                    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                        root = Path(temp) / "page"
                        shutil.copytree(html_file.parent, root, ignore=shutil.ignore_patterns("iterations", "data"))
                        html = _localize_framework_cdns(html_file.read_text(encoding="utf-8"), config.frameworks, DEFAULT_CACHE_DIR, root, ".audit_frameworks")
                        if config.browser.localize_web_fonts:
                            html = _localize_google_fonts(html, DEFAULT_HTTP_CACHE_DIR, root, ".audit_http")
                        preview = root / ".audit_preview.html"
                        preview.write_text(html, encoding="utf-8")
                        started = time.perf_counter()
                        audit = measure_craft_audit(browser, preview.resolve().as_uri(), root.resolve(), TIMEOUT_MS, CLIPPED_TEXT_SCRIPT, TEXT_OCCLUSION_SCRIPT, target_checks)
                        seconds.append(time.perf_counter() - started)
                        record.update(seconds=round(seconds[-1], 2), issues=audit_issues(audit), audit=audit.model_dump(mode="json", exclude_defaults=True))
                        counts.update(record["issues"])
                        incomplete += bool(audit.incomplete)
                except Exception as exc:
                    record["error"] = str(exc)[:300]
                records.append(record)
                print(json.dumps(record, ensure_ascii=False), flush=True)
                if out:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(json.dumps({"pages": records}, ensure_ascii=False, indent=1), encoding="utf-8")
        finally:
            browser.close()
    print(json.dumps({
        "pages": len(seconds),
        "errors": len(records) - len(seconds),
        "files_flagged": dict(counts),
        "incomplete": incomplete,
        "added_seconds_median": round(statistics.median(seconds), 2) if seconds else None,
        "added_seconds_max": round(max(seconds), 2) if seconds else None,
    }, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", nargs="*", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--index-only", action="store_true")
    mode.add_argument("--final-only", action="store_true")
    parser.add_argument("--files-from")
    parser.add_argument("--audit-p0", action="store_true")
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--audit-p2", action="store_true")
    parser.add_argument("--target-checks", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    args = parser.parse_args()
    if args.compare:
        compare(*args.compare)
        return 0
    files = read_files_from(args.files_from) if args.files_from else []
    if args.repair and not args.audit_p0:
        parser.error("--repair needs --audit-p0")
    if args.audit_p0:
        if not files:
            files = [path for run_dir in args.runs or sorted(Path("output").glob("run_*")) for path, _ in _html_files(run_dir, False)]
        audit_p0(files, args.repair, args.out)
        return 0
    if args.audit_p2:
        if not files:
            files = [path for run_dir in args.runs or sorted(Path("output").glob("run_*")) for path, _ in _html_files(run_dir, False)]
        audit_p2(files, args.target_checks or load_config().browser.audit_target_checks, args.out)
        return 0
    skipped: list[str] = []
    frameworks = load_config().frameworks
    if files:
        targets = [(path.parent, path, path) for path in files]
    else:
        runs = args.runs or sorted(Path("output").glob("run_*"))
        targets = [(run_dir, html_file, logical_path) for run_dir in runs for html_file, logical_path in _html_files(run_dir, not (args.index_only or args.final_only), args.index_only)]

    counts: Counter[str] = Counter()
    flagged_runs: dict[str, set[str]] = {}
    measured_runs: set[str] = set()
    with sync_playwright() as playwright:
        browser = launch_guarded(playwright)
        try:
            for run_dir, html_file, logical_path in targets:
                label = f"{run_dir.name}/{logical_path.relative_to(run_dir).as_posix()}"
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                    root = Path(temp) / "run"
                    preview_dir = root / logical_path.parent.relative_to(run_dir)
                    shutil.copytree(run_dir, root, ignore=shutil.ignore_patterns("data") if preview_dir != root else shutil.ignore_patterns("data", "iterations"))
                    with tempfile.NamedTemporaryFile(dir=preview_dir, prefix=".craft_", suffix=".html", delete=False) as handle:
                        preview = Path(handle.name)
                    try:
                        html = _localize_framework_cdns(html_file.read_text(encoding="utf-8"), frameworks, DEFAULT_CACHE_DIR, preview_dir, preview.stem)
                    except Exception as exc:
                        print(json.dumps({"file": label, "skipped_cdn": str(exc)[:200]}, ensure_ascii=False), flush=True)
                        skipped.append(label)
                        continue
                    preview.write_text(html, encoding="utf-8")
                    craft = measure_craft(browser, preview.resolve().as_uri(), root.resolve(), TIMEOUT_MS)
                print(json.dumps({"file": label, "craft": craft.model_dump(mode="json") if craft else None}, ensure_ascii=False), flush=True)
                if craft is None:
                    continue
                measured_runs.add(run_dir.name)
                checks = {
                    "js_off_hidden": bool(find_refinable_browser_defects(BrowserEvaluationResult(enabled=True, craft=craft))),
                    "no_first_screen_h1": not craft.first_screen_h1,
                    "no_first_screen_cta": not craft.first_screen_cta,
                    "wrapped_button_label": bool(craft.wrapped_button_labels),
                }
                for name, hit in checks.items():
                    if hit:
                        counts[name] += 1
                        flagged_runs.setdefault(name, set()).add(run_dir.name)
        finally:
            browser.close()
    print(json.dumps({"measured_runs": len(measured_runs), "skipped_cdn": skipped,"files_flagged": dict(counts), "runs_flagged": {name: sorted(names) for name, names in flagged_runs.items()}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
