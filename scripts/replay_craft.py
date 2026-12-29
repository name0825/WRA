import argparse
import json
import os
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

from wra.core.models import FeatureModel
from wra.validator.craft import OBSERVATION_CRAFT_RULES, _colors_in, _hue_and_saturation, find_craft_issues, find_craft_observations

_RUN_DATE_RE = re.compile(r"^run_(\d{8})_")
_PALETTE_RULES = ("tailwind-violet", "purple-blue-gradient")


def find_runs(roots: list[str], since: str | None) -> list[Path]:
    runs: list[Path] = []
    for root in roots:
        for dirpath, dirnames, _ in os.walk(root):
            for name in list(dirnames):
                if name.startswith("run_"):
                    dirnames.remove(name)
                    match = _RUN_DATE_RE.match(name)
                    if since and (not match or match.group(1) < since):
                        continue
                    runs.append(Path(dirpath) / name)
    return sorted(runs)


def read_files_from(list_path: str) -> list[Path]:
    return [Path(line.strip()) for line in Path(list_path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def final_iter_dir(run_dir: Path, slug: str) -> Path | None:
    try:
        page = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))["pages"][slug]
        iteration = (page.get("kept") or {}).get("iteration") or page["best_iteration"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return run_dir / "iterations" / f"iter{iteration}" if iteration else None


def design_palette(iter_dir: Path, slug: str) -> set[str] | None:
    path = iter_dir / "data" / slug / "design.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    design = data.get("design", data) if isinstance(data, dict) else {}
    colors = design.get("color_system") or design.get("palette") if isinstance(design, dict) else None
    if not colors:
        return None
    values = colors.values() if isinstance(colors, dict) else colors
    found: set[str] = set()
    for value in values:
        if isinstance(value, str):
            found.update(_colors_in(value))
    return found or None


def in_palette(rule: str, detail: str, palette: set[str] | None) -> str:
    if palette is None:
        return "unknown"
    if rule == "tailwind-violet":
        return "yes" if detail.lower() in palette else "no"
    purples = [c for c in _colors_in(detail) if 260 <= _hue_and_saturation(c)[0] <= 300 and _hue_and_saturation(c)[1] >= 0.3]
    return "yes" if purples and all(c in palette for c in purples) else "no"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--roots", nargs="+", default=["output", "bench"])
    parser.add_argument("--since", default=None)
    parser.add_argument("--files-from", default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--include-observations", action="store_true")
    args = parser.parse_args()

    if args.files_from:
        pages = [(path.parent, path, final_iter_dir(path.parent, path.stem)) for path in read_files_from(args.files_from)]
        runs = sorted({run for run, _, _ in pages})
    else:
        runs = find_runs(args.roots, args.since)
        pages = [(run, path, path.parent) for run in runs for path in sorted(run.glob("iterations/iter*/*.html"))]
    scanned = 0
    skipped = defaultdict(int)
    hits: dict[str, int] = defaultdict(int)
    pages_hit: dict[str, set[str]] = defaultdict(set)
    category: dict[str, str] = {}
    examples: dict[str, list[dict]] = defaultdict(list)
    palette_counts: dict[str, dict[str, int]] = {r: defaultdict(int) for r in _PALETTE_RULES}
    features_cache: dict[Path, FeatureModel | None] = {}

    for run, html_path, iter_dir in pages:
        slug = html_path.stem
        features_path = run / "data" / slug / "features.json"
        if features_path not in features_cache:
            try:
                features_cache[features_path] = FeatureModel.model_validate_json(features_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                features_cache[features_path] = None
                skipped["features_missing"] += 1
            except Exception:
                features_cache[features_path] = None
                skipped["features_invalid"] += 1
        features = features_cache[features_path]
        if features is None:
            skipped["pages"] += 1
            continue
        try:
            html = html_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            skipped["html_unreadable"] += 1
            skipped["pages"] += 1
            continue
        scanned += 1
        page_id = html_path.as_posix()
        palette = design_palette(iter_dir, slug) if iter_dir else None
        for issue in find_craft_issues(html, features):
            if issue.rule in _PALETTE_RULES:
                palette_counts[issue.rule][in_palette(issue.rule, issue.detail, palette)] += 1
        observations = find_craft_observations(html, features) if args.include_observations else []
        for issue in find_craft_issues(html, features, user_palette=palette) + observations:
            hits[issue.rule] += 1
            pages_hit[issue.rule].add(page_id)
            category[issue.rule] = issue.category
            sample = {
                "rule": issue.rule,
                "category": issue.category,
                "run": run.name,
                "iter": iter_dir.name if iter_dir else None,
                "slug": slug,
                "path": page_id,
                "detail": issue.detail,
            }
            if issue.rule in _PALETTE_RULES:
                sample["in_design_palette"] = in_palette(issue.rule, issue.detail, palette)
            examples[issue.rule].append(sample)

    lines = [
        f"runs={len(runs)} pages_scanned={scanned} pages_skipped={skipped['pages']} "
        f"(features_missing_files={skipped['features_missing']} features_invalid_files={skipped['features_invalid']} "
        f"html_unreadable={skipped['html_unreadable']})",
        "",
        f"{'rule':<28}{'category':<12}{'hits':>8}{'pages':>8}{'%pages':>9}",
    ]
    def row(rule: str, kind: str) -> str:
        pct = 100 * len(pages_hit.get(rule, ())) / scanned if scanned else 0
        return f"{rule:<28}{kind:<12}{hits.get(rule, 0):>8}{len(pages_hit.get(rule, ())):>8}{pct:>8.1f}%"

    for rule in sorted(hits, key=lambda r: -len(pages_hit[r])):
        if rule not in OBSERVATION_CRAFT_RULES:
            lines.append(row(rule, category[rule]))
    if args.include_observations:
        lines += ["", "observations (log-only):"]
        lines += [row(rule, "observe") for rule in sorted(OBSERVATION_CRAFT_RULES, key=lambda r: -len(pages_hit.get(r, ())))]
    lines.append("")
    lines.append("in_design_palette (hit counts before that exemption; design.json color_system of the same iteration):")
    for rule in _PALETTE_RULES:
        counts = palette_counts[rule]
        lines.append(f"  {rule}: yes={counts['yes']} no={counts['no']} unknown={counts['unknown']}")
    report = "\n".join(lines)
    print(report)

    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "table.txt").write_text(report + "\n", encoding="utf-8")
        rng = random.Random(0)
        with (out / "samples.jsonl").open("w", encoding="utf-8") as fh:
            for rule in sorted(examples):
                picked = rng.sample(examples[rule], min(args.samples, len(examples[rule])))
                for sample in picked:
                    fh.write(json.dumps(sample, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
