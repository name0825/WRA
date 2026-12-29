"""Single-variable prompt A/B: A is the current prompts/ and config, B replaces only the allowed prompt files.

Usage: python scripts/prompt_ab_bench.py prepare <dest> --candidate <dir> --allow <rel> [<rel> ...] [--cases <name> ...] [--input <name>=<dir> ...] [--repeats 3] [--iterations 3] [--mode auto|refine|edit|redesign] [--seed 42]
       python scripts/prompt_ab_bench.py run <dest> [--retry]
       python scripts/prompt_ab_bench.py report <dest>
"""
import argparse
import difflib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from scripts.aggregate_quality_bench import aggregate_run
from scripts.design_prompt_bench import call_summary, digest, exclusive, inventory, observe_calls, read_json, runtime_hashes, write_json
from scripts.run_bench import SAMPLES, copied_sources, git_info, wait_for_model
from wra.core.config import CONFIG_FILES, load_raw
from wra.core.inputs import discover
from wra.core.models import WRAConfig

PROMPTS = ROOT / "prompts"
CONFIG = ROOT / "config"
BUNDLES = ("A", "B")
STAGED = ("config", "prompts", "input")
REPO_CACHE = ROOT / ".cache"
CACHE = ".cache"
CACHES = ("vision", "http", "frameworks")
VISION_CACHE = ".cache/vision"
SEEDED = "seeded.json"
DISCARDING = "discarding.json"
REUSE_NOTE = "The second job of a pair reuses the first job's cached vision results, so its calls, tokens and elapsed time can be lower; scores are unaffected."
REFINER_MODES = ("auto", "refine")
SHARED_REFINER_PROMPT = "refiner/script_repair.md"
UNAVAILABLE = "unavailable"
HOVER_LINE = re.compile(r"Browser hover contrast check: failures=(\d+)")
HOVER_FAILED = "Browser hover contrast check failed"
REPAIR_CHECKED = "Contrast repair hover check:"
REPAIR_FAILED = ("Contrast hover repair failed", "skipping contrast repair", "Repair pass repair_low_contrast failed")
REPAIR_MARKER = re.compile(r'\sdata-wra-contrast-hover="\d+"')
MULTI_PAGE_REASON = "more than one page: shared chrome is stripped of repair markers"
COMPLETED_LINE = re.compile(r"Iteration (\d+) completed for page '(.*)': validation=")
STARTED_LINE = re.compile(r"Iteration \d+(?: of page .* ended| started|, page \d+/\d+)")


def experiment_hashes() -> dict:
    own = [Path(__file__).resolve(), ROOT / "scripts" / "run_bench.py", ROOT / "scripts" / "aggregate_quality_bench.py"]
    return {**runtime_hashes(), **{path.relative_to(ROOT).as_posix(): digest(path) for path in own}}


def candidate_changes(candidate: Path, allow: list[str]) -> dict:
    if not allow or len(set(allow)) != len(allow):
        raise ValueError("--allow must list distinct prompt files")
    if len({name.startswith("evaluator/") for name in allow}) != 1:
        raise ValueError("evaluator prompts must be measured separately from other prompts")
    if not candidate.is_dir():
        raise ValueError(f"candidate is not a directory: {candidate}")
    files = inventory(candidate)
    if set(files) != set(allow):
        raise ValueError(f"candidate files {sorted(files)} differ from --allow {sorted(allow)}")
    changes = {}
    for name in sorted(allow):
        current = PROMPTS / name
        if not current.is_file():
            raise ValueError(f"{name} does not exist in prompts/")
        if current.read_text(encoding="utf-8") == (candidate / name).read_text(encoding="utf-8"):
            raise ValueError(f"{name} is unchanged")
        diff = difflib.unified_diff(current.read_text(encoding="utf-8").splitlines(), (candidate / name).read_text(encoding="utf-8").splitlines(), f"A/{name}", f"B/{name}", lineterm="")
        changes[name] = {"baseline": digest(current), "candidate": files[name], "diff": "\n".join(diff)}
    return changes


def case_sources(cases: list[str] | None, inputs: list[str]) -> dict:
    names = list(cases) if cases is not None else ([] if inputs else list(SAMPLES))
    sources = {}
    for name in names:
        if name not in SAMPLES:
            raise ValueError(f"unknown case: {name}")
        sources[name] = SAMPLES[name] or copied_sources(name)
    for item in inputs:
        name, separator, directory = item.partition("=")
        if not separator or not directory or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9_-])?", name):
            raise ValueError(f"--input must be NAME=DIR with a folder-safe name: {item}")
        names.append(name)
        sources[name] = Path(directory).resolve()
    if not names or len({name.lower() for name in names}) != len(names):
        raise ValueError("case names must be a non-empty list of distinct names")
    for name, source in sources.items():
        if isinstance(source, list):
            missing = [str(path) for _, path in source if not path.is_file()]
            if missing:
                raise ValueError(f"{name}: source file missing: {', '.join(missing)}")
        elif not source.is_dir() or not discover(source).files:
            raise ValueError(f"{name}: input directory is missing or empty: {source}")
    return sources


def job_config(base: dict, work: Path, mode: str, iterations: int, seed: int) -> dict:
    configs = yaml.safe_load(yaml.safe_dump(base))
    config = configs["config.yaml"]
    config.setdefault("input", {})["directory"] = str(work / "input")
    config.setdefault("content", {})["freedom"] = "madmax"
    pipeline = config.setdefault("pipeline", {})
    pipeline["max_iterations"] = iterations
    pipeline["evaluation_threshold"] = 10.1
    pipeline.setdefault("termination", {}).update({"enabled": True, "patience": 0})
    pipeline.setdefault("revision", {})["mode"] = mode
    pipeline.setdefault("output", {})["save_mode"] = "all"
    config.setdefault("browser", {})["enabled"] = True
    config.setdefault("logging", {})["directory"] = "log"
    configs["models.yaml"].setdefault("ollama", {})["seed"] = seed
    vision = config["input"].setdefault("vision", {})
    if vision.get("cache_directory", VISION_CACHE):
        vision["cache_directory"] = VISION_CACHE
    resolved = WRAConfig.model_validate(load_raw(overrides=configs))
    loop = resolved.pipeline
    actual = (Path(resolved.input.directory), resolved.content.freedom, loop.max_iterations, loop.evaluation_threshold, loop.termination.enabled, loop.termination.patience, loop.revision.mode, loop.output.save_mode, resolved.browser.enabled, resolved.ollama.seed)
    if actual != (work / "input", "madmax", iterations, 10.1, True, 0, mode, "all", True, seed):
        raise ValueError(f"{work}: invalid resolved settings: {actual}")
    return configs


def prepare(destination, candidate, allow, cases=None, inputs=(), repeats=3, iterations=3, mode="redesign", seed=42) -> dict:
    destination, candidate = Path(destination).resolve(), Path(candidate).resolve()
    allow = [Path(name).as_posix() for name in allow]
    if repeats < 1 or iterations < 1:
        raise ValueError("repeats and iterations must be at least 1")
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")
    changes = candidate_changes(candidate, allow)
    sources = case_sources(cases, list(inputs))
    if any(destination.is_relative_to(path) for path in [PROMPTS, candidate, *(s for s in sources.values() if isinstance(s, Path))]):
        raise ValueError("Destination must not be inside a copied directory")
    base = {name: yaml.safe_load((CONFIG / name).read_text(encoding="utf-8")) for name in CONFIG_FILES}
    planned = []
    for repeat in range(1, repeats + 1):
        for name in sources:
            for bundle in BUNDLES:
                work = destination / f"r{repeat}" / bundle / name
                planned.append((repeat, bundle, name, work, job_config(base, work, mode, iterations, seed + repeat - 1)))
    refiner_only = [name for name in changes if name.startswith("refiner/") and name != SHARED_REFINER_PROMPT]
    warnings = [f"mode {mode} never builds the refiner, so {', '.join(refiner_only)} is not used"] if refiner_only and mode not in REFINER_MODES else []
    configured = (base["config.yaml"].get("input", {}).get("vision") or {}).get("cache_directory", VISION_CACHE)
    cache_sources = {name: REPO_CACHE / name for name in CACHES}
    if configured != VISION_CACHE:
        cache_sources["vision"] = ROOT / configured if configured else None
    destination.mkdir(parents=True)
    (destination / CACHE).mkdir()
    for name, source in cache_sources.items():
        if source is not None and source.is_dir():
            shutil.copytree(source, destination / CACHE / name, ignore=shutil.ignore_patterns("*.tmp"))
    cache_hashes = inventory(destination / CACHE)
    jobs = []
    for repeat, bundle, name, work, configs in planned:
        (work / "config").mkdir(parents=True)
        for config_name, value in configs.items():
            (work / "config" / config_name).write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")
        shutil.copytree(destination / CACHE, work / CACHE)
        if inventory(work / CACHE) != cache_hashes:
            raise RuntimeError(f"{work}: staged cache differs from the snapshot")
        shutil.copytree(PROMPTS, work / "prompts")
        if bundle == "B":
            for relative in changes:
                shutil.copyfile(candidate / relative, work / "prompts" / relative)
        source = sources[name]
        if isinstance(source, list):
            (work / "input").mkdir()
            for filename, path in source:
                shutil.copy(path, work / "input" / filename)
        else:
            shutil.copytree(source, work / "input")
        jobs.append({"repeat": repeat, "bundle": bundle, "case": name, "prompt_hashes": inventory(work / "prompts"), "input_hashes": inventory(work / "input"), "config_hashes": inventory(work / "config")})
    record = {"allow": sorted(changes), "changes": changes, "cases": list(sources), "repeats": repeats, "iterations": iterations, "mode": mode, "seeds": [seed + k for k in range(repeats)], "git": git_info(), "warnings": warnings, "cache_hashes": cache_hashes, "runtime_hashes": experiment_hashes(), "jobs": jobs}
    write_json(destination / "preflight.json", record)
    return record


def work_dir(destination: Path, job: dict) -> Path:
    return destination / f"r{job['repeat']}" / job["bundle"] / job["case"]


def job_key(job: dict) -> str:
    return f"r{job['repeat']}/{job['bundle']}/{job['case']}"


def verify(destination: Path) -> dict:
    record = read_json(destination / "preflight.json")
    if experiment_hashes() != record["runtime_hashes"]:
        raise ValueError("Runtime changed after preparation")
    if inventory(destination / CACHE) != record["cache_hashes"]:
        raise ValueError("cache snapshot changed after preparation")
    for job in record["jobs"]:
        work = work_dir(destination, job)
        for folder in STAGED:
            if inventory(work / folder) != job[f"{folder.removesuffix('s')}_hashes"]:
                raise ValueError(f"{job_key(job)}: {folder} changed after preparation")
        if job_status(work) == "pending":
            if not (work / CACHE).is_dir():
                install_cache(work)
            current = inventory(work / CACHE)
            allowed = {**record["cache_hashes"], **seeded_entries(work)}
            if any(current.get(name) != value for name, value in record["cache_hashes"].items()) or any(allowed.get(name) != value for name, value in current.items()):
                raise ValueError(f"{job_key(job)}: cache changed after preparation")
    return record


def seeded_entries(work: Path) -> dict:
    path = work / SEEDED
    return read_json(path) if path.is_file() else {}


def seed_cache(work: Path, partner: Path) -> None:
    present = inventory(work / CACHE)
    missing = {name: value for name, value in inventory(partner / CACHE).items() if name not in present and not name.endswith(".tmp")}
    write_json(work / SEEDED, {**seeded_entries(work), **missing})
    for name in missing:
        target = work / CACHE / name
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = work / f"seed.{uuid.uuid4().hex}.tmp"
        shutil.copyfile(partner / CACHE / name, temporary)
        os.replace(temporary, target)


def install_cache(work: Path) -> None:
    temporary = work / f"cache.{uuid.uuid4().hex}.tmp"
    shutil.copytree(work.parents[2] / CACHE, temporary)
    os.replace(temporary, work / CACHE)


def ordered(jobs: list[dict]) -> list[dict]:
    pairs = {}
    for job in jobs:
        pairs.setdefault((job["repeat"], job["case"]), {})[job["bundle"]] = job
    return [pair[bundle] for index, pair in enumerate(pairs.values()) for bundle in (BUNDLES if index % 2 == 0 else BUNDLES[::-1])]


def leftovers(work: Path) -> list[Path]:
    return [path for path in work.iterdir() if path.name not in STAGED and not path.name.startswith("discarded_") and not path.name.endswith(".tmp")]


def job_status(work: Path) -> str:
    try:
        receipt = read_json(work / "receipt.json")
    except (OSError, ValueError):
        return "interrupted" if any(path.name not in (CACHE, SEEDED) for path in leftovers(work)) else "pending"
    return "succeeded" if receipt.get("exit_code") == 0 else "failed"


def discard(work: Path) -> None:
    marker = work / DISCARDING
    if not marker.is_file():
        number = 1
        while (work / f"discarded_{number}").exists():
            number += 1
        write_json(marker, {"number": number})
    target = work / f"discarded_{read_json(marker)['number']}"
    target.mkdir(exist_ok=True)
    for path in leftovers(work):
        if path != marker and not (target / path.name).exists():
            path.rename(target / path.name)
    if not (work / CACHE).is_dir():
        install_cache(work)
    marker.rename(target / DISCARDING)


def model_target(work: Path) -> tuple[str, str] | None:
    data = yaml.safe_load((work / "config" / "models.yaml").read_text(encoding="utf-8"))
    single = data["models"].get("single") or {}
    if not single.get("enabled"):
        return None
    return data["ollama"]["base_url"], single["name"]


def run(destination, retry=False, runner=subprocess.run, waiter=wait_for_model) -> dict:
    destination = Path(destination).resolve()
    statuses = {}
    with exclusive(destination / "orchestrator.lock"):
        for job in ordered(verify(destination)["jobs"]):
            key, work = job_key(job), work_dir(destination, job)
            with exclusive(destination / "worker.lock"):
                if (work / DISCARDING).is_file():
                    discard(work)
                status = job_status(work)
                if status in ("failed", "interrupted") and retry:
                    discard(work)
                    status = "pending"
            if status != "pending":
                statuses[key] = status
                if status != "succeeded":
                    print(f"{key}: {status}, left as is (use --retry)", flush=True)
                continue
            partner = work_dir(destination, {**job, "bundle": BUNDLES[1 - BUNDLES.index(job["bundle"])]})
            if job_status(partner) == "succeeded":
                seed_cache(work, partner)
            verify(destination)
            target = model_target(work)
            if target is not None:
                waiter(*target)
            command = [sys.executable, str(Path(__file__).resolve()), "worker", str(work)]
            env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
            print(f"{key}: running", flush=True)
            with (work / "run.out").open("x", encoding="utf-8") as output:
                completed = runner(command, cwd=work, env=env, stdout=output, stderr=subprocess.STDOUT)
            status = job_status(work)
            if completed.returncode and status == "succeeded":
                raise RuntimeError(f"{key}: worker exit code contradicts its receipt")
            statuses[key] = status
            print(f"{key}: {status}", flush=True)
    return statuses


def validate_outputs(work: Path) -> str:
    runs = list((work / "output").glob("run_*"))
    if len(runs) != 1:
        raise RuntimeError(f"Expected exactly one output run, got {len(runs)}")
    result = read_json(runs[0] / "result.json")
    if result.get("failed_pages"):
        raise RuntimeError(f"Pages failed: {', '.join(sorted(result['failed_pages']))}")
    return runs[0].name


def worker(work) -> int:
    work = Path(work).resolve()
    destination = work.parents[2]
    if Path.cwd().resolve() != work:
        raise RuntimeError("Worker must run in its isolated working directory")
    with exclusive(destination / "worker.lock"):
        if (work / "receipt.json").exists():
            raise RuntimeError("Worker receipt already exists; refusing duplicate execution")
        started = time.monotonic()
        receipt = {"exit_code": 1, "run": None, "error": None}
        try:
            from wra import cli
            with observe_calls(work / "calls.jsonl"):
                try:
                    cli.main()
                except SystemExit as error:
                    if error.code not in (None, 0):
                        raise
            receipt.update(run=validate_outputs(work), exit_code=0)
        except BaseException as error:
            receipt["error"] = f"{type(error).__name__}: {error}"
            print(receipt["error"], flush=True)
        finally:
            receipt["elapsed_seconds"] = time.monotonic() - started
            receipt["calls"] = call_summary(work / "calls.jsonl")
            write_json(work / "receipt.json", receipt)
        return receipt["exit_code"]


def hover_by_iteration(path: Path) -> dict:
    found, current, checked, failed = {}, None, False, False
    if not path.is_file():
        return found
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if match := COMPLETED_LINE.search(line):
            found[(int(match.group(1)), match.group(2))] = (current, checked and not failed)
            current, checked, failed = None, False, False
        elif STARTED_LINE.search(line):
            current, checked, failed = None, False, False
        elif match := HOVER_LINE.search(line):
            current = int(match.group(1))
        elif HOVER_FAILED in line:
            current = None
        elif REPAIR_CHECKED in line:
            checked = True
        elif any(text in line for text in REPAIR_FAILED):
            failed = True
    return found


def complete(values: list, reduce):
    return reduce(values) if values and all(value is not None for value in values) else None


def token_totals(path: Path) -> tuple[int | None, int | None]:
    if not path.is_file():
        return None, None
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    finished = [event for event in events if event["event"] == "finished" and not event.get("probe")]
    return tuple(complete([event.get(key) for event in finished], sum) for key in ("prompt_tokens", "eval_tokens"))


def job_metrics(work: Path) -> dict:
    receipt = read_json(work / "receipt.json")
    run_dir = work / "output" / receipt["run"]
    result = read_json(run_dir / "result.json")
    pages = result["pages"]
    selected = {item["page"]: item for item in aggregate_run(work.name, str(run_dir), work)["iterations"] if item["selected"]}
    hover = hover_by_iteration(work / "run.out")
    scores, content, floors, defects, repairs = [], [], [], [], []
    for slug, page in pages.items():
        item = selected.get(slug)
        iteration = item["iteration"] if item else None
        scores.append(item["overall_score"] if item else None)
        content.append(item["criteria"].get("content_preservation") if item else None)
        floor = page.get("floor_met")
        floor_path = run_dir / "iterations" / f"iter{iteration}" / "data" / slug / "floor.json"
        if floor is None and floor_path.is_file():
            floor = read_json(floor_path).get("passed")
        floors.append(floor)
        remaining, checked = hover.get((iteration, slug), (None, False))
        defects.append(remaining)
        html_path = run_dir / "iterations" / f"iter{iteration}" / f"{slug}.html"
        repairs.append(len(REPAIR_MARKER.findall(html_path.read_text(encoding="utf-8"))) if checked and html_path.is_file() else None)
    prompt_tokens, output_tokens = token_totals(work / "calls.jsonl")
    floor_passed = result.get("floor_met")
    if floor_passed is None:
        floor_passed = complete(floors, all)
    reason = MULTI_PAGE_REASON if len(pages) > 1 else None
    return {"score": complete(scores, statistics.fmean), "content_preservation": complete(content, statistics.fmean), "floor_passed": floor_passed, "hover_defects_after_repair": complete(defects, sum), "hover_repairs": None if reason else complete(repairs, sum), "hover_repairs_reason": reason, "elapsed_seconds": receipt.get("elapsed_seconds"), "prompt_tokens": prompt_tokens, "output_tokens": output_tokens}


def stats(values: list) -> dict:
    known = [value for value in values if value is not None]
    return {
        "n": len(known),
        "unavailable": len(values) - len(known),
        "mean": statistics.fmean(known) if known else UNAVAILABLE,
        "median": statistics.median(known) if known else UNAVAILABLE,
        "sd": statistics.stdev(known) if len(known) > 1 else UNAVAILABLE,
    }


def summarize(jobs: list[dict]) -> dict:
    done = [job for job in jobs if job["status"] == "succeeded"]
    summary = {name: stats([job["metrics"].get(name) for job in done]) for name in ("score", "content_preservation", "hover_defects_after_repair", "hover_repairs", "elapsed_seconds", "prompt_tokens", "output_tokens")}
    floors = [job["metrics"].get("floor_passed") for job in done]
    known = [value for value in floors if value is not None]
    summary["floor_pass_rate"] = {"n": len(known), "unavailable": len(floors) - len(known), "rate": sum(known) / len(known) if known else UNAVAILABLE}
    for name in ("probe_attempts", "transport_resends", "failed_http_attempts"):
        recorded = [job["calls"][name] for job in jobs if job["calls"]]
        summary[name] = sum(recorded) if recorded else UNAVAILABLE
    summary["jobs"] = len(jobs)
    summary["succeeded"] = len(done)
    summary["not_succeeded"] = len(jobs) - len(done)
    summary["retries"] = sum(job["retries"] for job in jobs)
    return summary


def paired(jobs: list[dict], metric: str) -> dict:
    values = {}
    for job in jobs:
        if job["status"] == "succeeded" and job["metrics"].get(metric) is not None:
            values.setdefault((job["repeat"], job["case"]), {})[job["bundle"]] = job["metrics"][metric]
    diffs = [pair["B"] - pair["A"] for pair in values.values() if len(pair) == 2]
    result = stats(diffs)
    return {"n": result["n"], "mean": result["mean"], "sd": result["sd"]}


def text_report(report: dict) -> str:
    def short(value):
        return f"{value:.3f}" if isinstance(value, float) else str(value)

    def block(title, summary):
        lines = [title]
        for name, value in summary.items():
            shown = " ".join(f"{key}={short(item)}" for key, item in value.items()) if isinstance(value, dict) else short(value)
            lines.append(f"  {name}: {shown}")
        return lines

    lines = [f"allow: {', '.join(report['allow'])}"]
    lines += [f"NOTE: {note}" for note in report["notes"]]
    for warning in report["warnings"]:
        lines.append(f"WARNING: {warning}")
    for bundle, summary in report["bundles"].items():
        lines += block(f"bundle {bundle}", summary)
    for case, bundles in report["cases"].items():
        for bundle, summary in bundles.items():
            lines += block(f"case {case} bundle {bundle}", summary)
    lines += block("paired B-A", report["paired"])
    lines.append("excluded jobs: " + (", ".join(f"{key} ({status})" for key, status in report["excluded"].items()) or "none"))
    return "\n".join(lines) + "\n"


def job_run(destination: Path, job: dict) -> Path:
    work = work_dir(destination, job)
    return work / "output" / read_json(work / "receipt.json")["run"]


def job_features(destination: Path, job: dict) -> dict | None:
    try:
        return {path.parent.name: read_json(path) for path in job_run(destination, job).glob("data/*/features.json")} or None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def feature_warnings(destination: Path, jobs: list[dict]) -> list[str]:
    pairs = {}
    for job in jobs:
        if job["status"] == "succeeded":
            pairs.setdefault((job["repeat"], job["case"]), []).append(job)
    warnings = []
    for (repeat, case), pair in pairs.items():
        if len(pair) != 2:
            continue
        first, second = (job_features(destination, job) for job in pair)
        if first is None or second is None:
            warnings.append(f"r{repeat}/{case}: source analysis (features.json) could not be compared")
        elif first != second:
            warnings.append(f"r{repeat}/{case}: source analysis (features.json) differs between A and B")
    return warnings


def unused_refiner_warnings(destination: Path, record: dict, jobs: list[dict]) -> list[str]:
    refiner_only = [name for name in record["allow"] if name.startswith("refiner/") and name != SHARED_REFINER_PROMPT]
    finished = [job for job in jobs if job["bundle"] == "B" and job["status"] == "succeeded"]
    if record["mode"] not in REFINER_MODES or not refiner_only or not finished:
        return []
    for job in finished:
        for path in job_run(destination, job).glob("iterations/iter*/data/*/route.json"):
            route = read_json(path)
            if route.get("path") == "refine" or route.get("refine_failed"):
                return []
    return [f"no finished B iteration took the refine path, so {', '.join(refiner_only)} was never used"]


def build_report(destination) -> str:
    destination = Path(destination).resolve()
    record = read_json(destination / "preflight.json")
    jobs = []
    for job in record["jobs"]:
        work = work_dir(destination, job)
        status = job_status(work)
        metrics, error, calls = {}, None, None
        if (work / "calls.jsonl").is_file():
            calls = call_summary(work / "calls.jsonl")
        if status == "succeeded":
            try:
                metrics = job_metrics(work)
            except (OSError, ValueError, KeyError, TypeError) as failure:
                error = f"{type(failure).__name__}: {failure}"
        jobs.append({"key": job_key(job), "repeat": job["repeat"], "bundle": job["bundle"], "case": job["case"], "status": status, "metrics": metrics, "metrics_error": error, "calls": calls, "retries": len(list(work.glob("discarded_*")))})
    excluded = {job["key"]: job["status"] for job in jobs if job["status"] != "succeeded"}
    warnings = ["Evaluator noise is about sd 0.3; no adopt/reject verdict is given.", *record.get("warnings", [])]
    warnings += feature_warnings(destination, jobs) + unused_refiner_warnings(destination, record, jobs)
    if any(name.startswith("evaluator/") for name in record["allow"]):
        warnings.append("Evaluator prompts changed: scores of A and B are not comparable.")
    if record["repeats"] < 3:
        warnings.append(f"Fewer than 3 repeats ({record['repeats']}).")
    if excluded:
        warnings.append(f"{len(excluded)} of {len(jobs)} jobs are missing or not successful.")
    warnings += [f"{job['key']}: metrics unreadable ({job['metrics_error']})" for job in jobs if job["metrics_error"]]
    warnings += [f"{job['key']}: hover_repairs unavailable ({job['metrics']['hover_repairs_reason']})" for job in jobs if job["metrics"].get("hover_repairs_reason")]
    report = {
        "allow": record["allow"],
        "warnings": warnings,
        "notes": [REUSE_NOTE],
        "bundles": {bundle: summarize([job for job in jobs if job["bundle"] == bundle]) for bundle in BUNDLES},
        "cases": {case: {bundle: summarize([job for job in jobs if job["bundle"] == bundle and job["case"] == case]) for bundle in BUNDLES} for case in record["cases"]},
        "paired": {name: paired(jobs, name) for name in ("score", "content_preservation", "hover_defects_after_repair", "hover_repairs")},
        "excluded": excluded,
        "jobs": jobs,
    }
    write_json(destination / "report.json", report)
    text = text_report(report)
    (destination / "report.txt").write_text(text, encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("prepare")
    setup.add_argument("destination", type=Path)
    setup.add_argument("--candidate", type=Path, required=True)
    setup.add_argument("--allow", nargs="+", required=True)
    setup.add_argument("--cases", nargs="+")
    setup.add_argument("--input", nargs="+", action="extend", default=[])
    setup.add_argument("--repeats", type=int, default=3)
    setup.add_argument("--iterations", type=int, default=3)
    setup.add_argument("--mode", choices=("auto", "refine", "edit", "redesign"), default="redesign")
    setup.add_argument("--seed", type=int, default=42)
    execute = actions.add_parser("run")
    execute.add_argument("destination", type=Path)
    execute.add_argument("--retry", action="store_true")
    actions.add_parser("report").add_argument("destination", type=Path)
    actions.add_parser("worker").add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    if args.action == "prepare":
        record = prepare(args.destination, args.candidate, args.allow, args.cases, args.input, args.repeats, args.iterations, args.mode, args.seed)
        for warning in record["warnings"]:
            print(f"WARNING: {warning}")
        print(f"Prepared {len(record['jobs'])} jobs in {args.destination.resolve()}")
    elif args.action == "run":
        statuses = run(args.destination, args.retry)
        if any(status != "succeeded" for status in statuses.values()):
            raise SystemExit(1)
    elif args.action == "report":
        print(build_report(args.destination), end="")
    else:
        raise SystemExit(worker(args.destination))


if __name__ == "__main__":
    main()
