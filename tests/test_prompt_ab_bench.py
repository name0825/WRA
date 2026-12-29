import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import prompt_ab_bench as bench
from wra.core.models import EVALUATION_DIMENSIONS


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    prompts = tmp_path / "prompts"
    for name in ("designer/system.md", "generator/system.md", "evaluator/llm.md"):
        (prompts / name).parent.mkdir(parents=True, exist_ok=True)
        (prompts / name).write_text(name + "\n", encoding="utf-8")
    config = tmp_path / "config"
    config.mkdir()
    for name in ("config.yaml", "models.yaml"):
        shutil.copy(bench.ROOT / "config" / f"{name}.sample", config / name)
    shutil.copy(bench.ROOT / "config" / "frameworks.yaml", config / "frameworks.yaml")
    candidate = tmp_path / "candidate"
    (candidate / "designer").mkdir(parents=True)
    (candidate / "designer" / "system.md").write_text("changed\n", encoding="utf-8")
    inputs = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "index.html").write_text("<title>x</title>", encoding="utf-8")
        inputs.append(f"{name}={tmp_path / name}")
    monkeypatch.setattr(bench, "PROMPTS", prompts)
    monkeypatch.setattr(bench, "CONFIG", config)
    monkeypatch.setattr(bench, "git_info", lambda: {})
    monkeypatch.setattr(bench, "REPO_CACHE", tmp_path / "repo_cache")
    (tmp_path / "repo_cache" / "http").mkdir(parents=True)
    (tmp_path / "repo_cache" / "http" / "staged.css").write_text("staged", encoding="utf-8")
    (tmp_path / "repo_cache" / "other").mkdir()
    (tmp_path / "repo_cache" / "other" / "x").write_text("x", encoding="utf-8")
    return SimpleNamespace(prompts=prompts, candidate=candidate, inputs=inputs, dest=tmp_path / "dest", tmp=tmp_path)


def make(experiment, **options):
    settings = {"allow": ["designer/system.md"], "inputs": experiment.inputs, "repeats": 2, **options}
    return bench.prepare(experiment.dest, experiment.candidate, **settings)


def fake_runner(fail=(), calls=None):
    def runner(command, cwd, env, stdout, stderr):
        work = Path(cwd)
        key = work.relative_to(work.parents[2]).as_posix()
        if calls is not None:
            calls.append(key)
        stdout.write("log\n")
        code = 1 if key in fail else 0
        (work / "receipt.json").write_text(json.dumps({"exit_code": code, "run": "run_1", "elapsed_seconds": 1.0}), encoding="utf-8")
        return SimpleNamespace(returncode=code)

    return runner


def run(experiment, **options):
    return bench.run(experiment.dest, waiter=lambda *args: None, **options)


def fake_result(work, score, floor=True, hover=2, tokens=10, repairs=0, checked=True, failure=None, run_floor=None, slugs=("index",)):
    run_dir = work / "output" / "run_1"
    data = run_dir / "iterations" / "iter1" / "data" / "index"
    data.mkdir(parents=True)
    (run_dir / "iterations" / "iter1" / "index.html").write_text("<style>[data-wra-contrast-hover=\"1\"]{}</style>" + "<a data-wra-contrast-hover=\"1\">x</a>" * repairs, encoding="utf-8")
    evaluation = {name: {"score": score} for name in EVALUATION_DIMENSIONS}
    (data / "evaluation.json").write_text(json.dumps({**evaluation, "overall_score": score}), encoding="utf-8")
    page = {"best_iteration": 1, "best_score": score}
    if floor is not None:
        page["floor_met"] = floor
    result = {"pages": {slug: page for slug in slugs}}
    if run_floor is not None:
        result["floor_met"] = run_floor
    (run_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    lines = ["x | Iteration 1 started: pages=1", "x | Browser hover contrast check: failures=9", "x | Iteration 1 started: pages=1"]
    if checked:
        lines.append("x | Contrast repair hover check: skipped_unknown_bg=0")
    if failure:
        lines.append(f"x | {failure}")
    if hover is not None:
        lines.append(f"x | Browser hover contrast check: failures={hover} skipped_unknown_bg=0")
    lines.append("x | Iteration 1 completed for page 'index': validation=True score=1")
    (work / "run.out").write_text("\n".join(lines), encoding="utf-8")
    events = [{"event": "started", "logical_call": {"id": "a", "role": "r"}, "probe": False}, {"event": "finished", "probe": False, "prompt_tokens": tokens, "eval_tokens": tokens, "elapsed_seconds": 1.0}]
    (work / "calls.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    (work / "receipt.json").write_text(json.dumps({"exit_code": 0, "run": "run_1", "elapsed_seconds": 2.0}), encoding="utf-8")


@pytest.mark.parametrize("allow", [["generator/system.md"], ["designer/system.md", "generator/system.md"], ["designer/system.md", "designer/system.md"], []])
def test_allow_violations_leave_no_destination(experiment, allow):
    with pytest.raises(ValueError):
        make(experiment, allow=allow)
    assert not experiment.dest.exists()


def test_evaluator_mixing_and_unchanged_candidate(experiment):
    with pytest.raises(ValueError, match="evaluator"):
        make(experiment, allow=["designer/system.md", "evaluator/llm.md"])
    (experiment.candidate / "designer" / "system.md").write_bytes((experiment.prompts / "designer" / "system.md").read_bytes())
    with pytest.raises(ValueError, match="unchanged"):
        make(experiment)
    assert not experiment.dest.exists()


def test_invalid_input_and_counts_and_existing_destination(experiment):
    for options in ({"inputs": ["../x=" + str(experiment.tmp / "one")]}, {"inputs": experiment.inputs[:1] * 2}, {"cases": ["nope"]}, {"repeats": 0}, {"iterations": 0}):
        with pytest.raises(ValueError):
            make(experiment, **options)
        assert not experiment.dest.exists()
    experiment.dest.mkdir()
    with pytest.raises(FileExistsError):
        make(experiment)


def test_layout_differs_only_in_allowed_prompts_and_paths(experiment):
    record = make(experiment)
    assert record["cases"] == ["one", "two"]
    assert record["seeds"] == [42, 43]
    assert "+changed" in record["changes"]["designer/system.md"]["diff"]
    for repeat, seed in ((1, 42), (2, 43)):
        for name in ("one", "two"):
            a, b = (experiment.dest / f"r{repeat}" / bundle / name for bundle in ("A", "B"))
            assert bench.inventory(a / "prompts") == bench.inventory(experiment.prompts)
            assert [path for path, value in bench.inventory(b / "prompts").items() if bench.inventory(a / "prompts")[path] != value] == ["designer/system.md"]
            assert bench.inventory(a / "input") == bench.inventory(b / "input")
            configs = [{file: yaml.safe_load((work / "config" / file).read_text(encoding="utf-8")) for file in bench.CONFIG_FILES} for work in (a, b)]
            assert [Path(value["config.yaml"]["input"].pop("directory")) for value in configs] == [a / "input", b / "input"]
            assert configs[0] == configs[1]
            assert configs[0]["models.yaml"]["ollama"]["seed"] == seed
            assert configs[0]["config.yaml"]["content"]["freedom"] == "madmax"
            assert configs[0]["config.yaml"]["browser"]["enabled"] is True


def test_default_cases_are_all_samples(experiment):
    assert list(bench.case_sources(["bakery"], [])) == ["bakery"]
    assert list(bench.case_sources(None, experiment.inputs)) == ["one", "two"]


def test_order_alternates_across_pairs(experiment):
    make(experiment)
    calls = []
    assert set(run(experiment, runner=fake_runner(calls=calls)).values()) == {"succeeded"}
    assert calls == ["r1/A/one", "r1/B/one", "r1/B/two", "r1/A/two", "r2/A/one", "r2/B/one", "r2/B/two", "r2/A/two"]


@pytest.mark.parametrize("folder", ["prompts", "input", "config"])
def test_tamper_stops_run(experiment, folder):
    make(experiment)
    next((experiment.dest / "r2" / "B" / "two" / folder).rglob("*.*")).write_text("tampered", encoding="utf-8")
    calls = []
    with pytest.raises(ValueError, match="changed after preparation"):
        run(experiment, runner=fake_runner(calls=calls))
    assert calls == []


def test_failure_resume_and_retry_keep_leftovers(experiment):
    make(experiment, repeats=1)
    calls = []
    statuses = run(experiment, runner=fake_runner(fail={"r1/A/one"}, calls=calls))
    assert statuses["r1/A/one"] == "failed"
    assert len(calls) == 4
    interrupted = experiment.dest / "r1" / "B" / "one"
    (interrupted / "receipt.json").unlink()
    calls.clear()
    statuses = run(experiment, runner=fake_runner(calls=calls))
    assert calls == []
    assert statuses["r1/B/one"] == "interrupted"
    statuses = run(experiment, retry=True, runner=fake_runner(calls=calls))
    assert calls == ["r1/A/one", "r1/B/one"]
    assert set(statuses.values()) == {"succeeded"}
    assert (experiment.dest / "r1" / "A" / "one" / "discarded_1" / "receipt.json").is_file()
    assert (interrupted / "discarded_1" / "run.out").is_file()


def test_model_wait_uses_job_config(experiment):
    models = yaml.safe_load((bench.CONFIG / "models.yaml").read_text(encoding="utf-8"))
    models["models"]["single"].update({"enabled": True, "name": "m"})
    (bench.CONFIG / "models.yaml").write_text(yaml.safe_dump(models), encoding="utf-8")
    make(experiment, repeats=1)
    waited = []
    bench.run(experiment.dest, runner=fake_runner(), waiter=lambda *args: waited.append(args))
    assert waited == [(models["ollama"]["base_url"], "m")] * 4


def test_report_without_finished_jobs(experiment):
    make(experiment)
    text = bench.build_report(experiment.dest)
    report = bench.read_json(experiment.dest / "report.json")
    assert report["paired"]["score"] == {"n": 0, "mean": "unavailable", "sd": "unavailable"}
    assert report["bundles"]["A"]["floor_pass_rate"]["rate"] == "unavailable"
    assert report["bundles"]["A"]["probe_attempts"] == "unavailable"
    assert len(report["excluded"]) == 8
    assert "Fewer than 3 repeats" in text


def test_report_pairs_excludes_and_keeps_unavailable(experiment):
    make(experiment, repeats=1)
    works = {name: experiment.dest / "r1" / name for name in ("A/one", "B/one", "A/two", "B/two")}
    fake_result(works["A/one"], 6.0, floor=True, hover=0)
    fake_result(works["B/one"], 7.5, floor=False, hover=3)
    fake_result(works["A/two"], 8.0, floor=None, hover=None)
    bench.build_report(experiment.dest)
    report = bench.read_json(experiment.dest / "report.json")
    assert report["paired"]["score"] == {"n": 1, "mean": 1.5, "sd": "unavailable"}
    assert report["excluded"] == {"r1/B/two": "pending"}
    first = report["bundles"]["A"]
    assert first["score"]["mean"] == 7.0
    assert first["floor_pass_rate"] == {"n": 1, "unavailable": 1, "rate": 1.0}
    assert (first["hover_defects_after_repair"]["n"], first["hover_defects_after_repair"]["unavailable"], first["hover_defects_after_repair"]["mean"]) == (1, 1, 0)
    assert first["prompt_tokens"]["mean"] == 10
    assert report["cases"]["one"]["B"]["hover_defects_after_repair"]["mean"] == 3
    assert not any("not comparable" in warning for warning in report["warnings"])


@pytest.mark.parametrize("failed_pages,code", [(None, 0), ({"index": "stopped"}, 1)])
def test_worker_records_receipt_from_its_own_directory(experiment, monkeypatch, failed_pages, code):
    from wra import cli
    make(experiment, repeats=1)
    work = experiment.dest / "r1" / "A" / "one"

    def main():
        run_dir = Path("output") / "run_1"
        run_dir.mkdir(parents=True)
        (run_dir / "result.json").write_text(json.dumps({"pages": {}, "failed_pages": failed_pages}), encoding="utf-8")

    monkeypatch.setattr(cli, "main", main)
    with pytest.raises(RuntimeError, match="isolated"):
        bench.worker(work)
    monkeypatch.chdir(work)
    assert bench.worker(work) == code
    receipt = bench.read_json(work / "receipt.json")
    assert (receipt["exit_code"], receipt["run"]) == (code, None if code else "run_1")
    with pytest.raises(RuntimeError, match="duplicate"):
        bench.worker(work)


@pytest.mark.parametrize("options,repairs,floor", [
    ({"repairs": 2, "hover": 0}, 2, True),
    ({"repairs": 0}, 0, True),
    ({"repairs": 2, "checked": False}, None, True),
    ({"repairs": 2, "failure": "Contrast hover repair failed, keeping the rest repairs only"}, None, True),
    ({"repairs": 2, "failure": "Playwright launch failed, skipping contrast repair"}, None, True),
    ({"repairs": 2, "failure": "Repair pass repair_low_contrast failed; keeping the HTML it was given"}, None, True),
    ({"repairs": 2, "slugs": ("index", "about")}, None, True),
    ({"run_floor": False}, 0, False),
])
def test_hover_repairs_and_run_level_floor(experiment, options, repairs, floor):
    make(experiment, repeats=1)
    work = experiment.dest / "r1" / "A" / "one"
    fake_result(work, 7.0, **options)
    metrics = bench.job_metrics(work)
    assert metrics["hover_repairs"] == repairs
    assert metrics["floor_passed"] is floor
    if "slugs" in options:
        assert metrics["hover_repairs_reason"] == bench.MULTI_PAGE_REASON
    elif options.get("repairs") == 2 and repairs == 2:
        assert metrics["hover_defects_after_repair"] == 0


def test_report_pairs_hover_repairs(experiment):
    make(experiment, repeats=1)
    fake_result(experiment.dest / "r1" / "A" / "one", 7.0, repairs=1, hover=0)
    fake_result(experiment.dest / "r1" / "B" / "one", 7.0, repairs=4, hover=0)
    bench.build_report(experiment.dest)
    report = bench.read_json(experiment.dest / "report.json")
    assert report["paired"]["hover_repairs"]["mean"] == 3
    assert report["paired"]["hover_defects_after_repair"]["mean"] == 0


def cache_runner(fail=(), seen=None):
    base = fake_runner(fail=fail)

    def runner(command, cwd, env, stdout, stderr):
        work = Path(cwd)
        key = work.relative_to(work.parents[2]).as_posix()
        if seen is not None:
            seen[key] = {path: (work / ".cache" / path).read_text(encoding="utf-8") for path in bench.inventory(work / ".cache")}
        own = work / ".cache" / "vision" / f"{work.parent.name}.json"
        own.parent.mkdir(exist_ok=True)
        own.write_text(key, encoding="utf-8")
        shared = work / ".cache" / "http" / "shared.css"
        if not shared.exists():
            shared.write_text(key, encoding="utf-8")
        return base(command, cwd, env, stdout, stderr)

    return runner


def test_cache_is_staged_identically(experiment):
    record = make(experiment, repeats=1)
    assert list(record["cache_hashes"]) == ["http/staged.css"]
    for work in experiment.dest.glob("r1/*/*"):
        assert bench.inventory(work / ".cache") == record["cache_hashes"]


def test_seeding_only_from_succeeded_partner_without_overwrite(experiment):
    make(experiment, repeats=1)
    seen = {}
    run(experiment, runner=cache_runner(fail={"r1/B/two"}, seen=seen))
    assert seen["r1/B/one"]["vision/A.json"] == "r1/A/one"
    assert seen["r1/B/one"]["http/shared.css"] == "r1/A/one"
    assert set(seen["r1/B/two"]) == {"http/staged.css"}
    assert set(seen["r1/A/two"]) == {"http/staged.css"}
    assert (experiment.dest / "r1" / "B" / "two" / ".cache" / "http" / "shared.css").read_text(encoding="utf-8") == "r1/B/two"
    assert "vision/A.json" in bench.read_json(experiment.dest / "r1" / "B" / "one" / "seeded.json")


def test_retry_restores_staged_cache_plus_partner(experiment):
    make(experiment, repeats=1)
    run(experiment, runner=cache_runner(fail={"r1/A/one"}))
    seen = {}
    run(experiment, retry=True, runner=cache_runner(seen=seen))
    assert set(seen["r1/A/one"]) == {"http/staged.css", "http/shared.css", "vision/B.json"}
    assert seen["r1/A/one"]["http/shared.css"] == "r1/B/one"
    assert (experiment.dest / "r1" / "A" / "one" / "discarded_1" / ".cache" / "vision" / "A.json").is_file()


@pytest.mark.parametrize("target", ["http/staged.css", "http/extra.css"])
def test_cache_tamper_stops_run(experiment, target):
    make(experiment, repeats=1)
    (experiment.dest / "r1" / "B" / "two" / ".cache" / target).write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="cache changed"):
        run(experiment, runner=fake_runner())


def test_vision_cache_key_covers_prompt(tmp_path):
    from wra.analyzer.vision import VisionAnalyzer
    from wra.core.models import VisionConfig
    image = tmp_path / "a.png"
    image.write_bytes(b"x")
    analyzer = VisionAnalyzer(None, "m", VisionConfig())
    assert analyzer._cache_path("one", image) != analyzer._cache_path("two", image)


def test_features_mismatch_warning(experiment):
    make(experiment, repeats=1)
    for name, features in (("A/one", "a"), ("B/one", "b"), ("A/two", "a"), ("B/two", None)):
        work = experiment.dest / "r1" / name
        fake_result(work, 7.0)
        if features:
            data = work / "output" / "run_1" / "data" / "index"
            data.mkdir(parents=True)
            (data / "features.json").write_text(json.dumps({"title": features}), encoding="utf-8")
    bench.build_report(experiment.dest)
    warnings = bench.read_json(experiment.dest / "report.json")["warnings"]
    assert "r1/one: source analysis (features.json) differs between A and B" in warnings
    assert "r1/two: source analysis (features.json) could not be compared" in warnings


def test_newline_only_candidate_is_rejected(experiment):
    (experiment.candidate / "designer" / "system.md").write_bytes(b"designer/system.md\r\n")
    (experiment.prompts / "designer" / "system.md").write_bytes(b"designer/system.md\n")
    with pytest.raises(ValueError, match="unchanged"):
        make(experiment)
    assert not experiment.dest.exists()


def refiner_experiment(experiment, mode, name="system.md"):
    for root, text in ((experiment.prompts, "old\n"), (experiment.candidate, "new\n")):
        (root / "refiner").mkdir(exist_ok=True)
        (root / "refiner" / name).write_text(text, encoding="utf-8")
    (experiment.candidate / "designer" / "system.md").unlink()
    return make(experiment, allow=[f"refiner/{name}"], mode=mode, repeats=1)


@pytest.mark.parametrize("mode,name,warned", [("redesign", "system.md", True), ("edit", "system.md", True), ("refine", "system.md", False), ("redesign", "script_repair.md", False)])
def test_refiner_warning_by_mode(experiment, mode, name, warned):
    record = refiner_experiment(experiment, mode, name)
    bench.build_report(experiment.dest)
    report = bench.read_json(experiment.dest / "report.json")
    assert bool(record["warnings"]) is warned
    assert any("never builds the refiner" in warning for warning in report["warnings"]) is warned


@pytest.mark.parametrize("route,warned", [("edit", True), ("refine", False)])
def test_unused_refiner_warning_in_auto(experiment, route, warned):
    assert refiner_experiment(experiment, "auto")["warnings"] == []
    work = experiment.dest / "r1" / "B" / "one"
    fake_result(work, 7.0)
    (work / "output" / "run_1" / "iterations" / "iter1" / "data" / "index" / "route.json").write_text(json.dumps({"path": route}), encoding="utf-8")
    bench.build_report(experiment.dest)
    report = bench.read_json(experiment.dest / "report.json")
    assert any("never used" in warning for warning in report["warnings"]) is warned


def interrupt_call(monkeypatch, owner, name, when):
    original = getattr(owner, name)
    active = [True]

    def interrupted(*args, **kwargs):
        if active[0] and when(*args):
            active[0] = False
            if name in ("copyfile", "copytree"):
                partial = Path(args[1])
                if name == "copytree":
                    partial.mkdir()
                    partial = partial / "partial.css"
                partial.write_text("par", encoding="utf-8")
            raise KeyboardInterrupt
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, interrupted)


@pytest.mark.parametrize("owner,name,when", [
    ("shutil", "copyfile", lambda source, target: Path(target).name.startswith("seed.")),
    ("os", "replace", lambda source, target: Path(source).name.startswith("seed.")),
    ("bench", "write_json", lambda path, value: path.name == "seeded.json"),
])
def test_interrupted_seeding_recovers_on_plain_rerun(experiment, monkeypatch, owner, name, when):
    make(experiment, repeats=1)
    owners = {"shutil": bench.shutil, "os": bench.os, "bench": bench}
    interrupt_call(monkeypatch, owners[owner], name, when)
    with pytest.raises(KeyboardInterrupt):
        run(experiment, runner=cache_runner())
    seen = {}
    assert set(run(experiment, runner=cache_runner(seen=seen)).values()) == {"succeeded"}
    assert seen["r1/B/one"]["http/shared.css"] == "r1/A/one"


@pytest.mark.parametrize("owner,name,when", [
    ("path", "rename", lambda source, target: source.name == "run.out"),
    ("shutil", "copytree", lambda source, target: Path(target).name.startswith("cache.")),
    ("os", "replace", lambda source, target: Path(source).name.startswith("cache.")),
    ("path", "rename", lambda source, target: source.name == "discarding.json"),
])
def test_interrupted_discard_recovers_on_plain_rerun(experiment, monkeypatch, owner, name, when):
    make(experiment, repeats=1)
    run(experiment, runner=cache_runner(fail={"r1/A/one"}))
    owners = {"shutil": bench.shutil, "os": bench.os, "path": Path}
    interrupt_call(monkeypatch, owners[owner], name, when)
    with pytest.raises(KeyboardInterrupt):
        run(experiment, retry=True, runner=cache_runner())
    assert set(run(experiment, runner=cache_runner()).values()) == {"succeeded"}
    discarded = experiment.dest / "r1" / "A" / "one" / "discarded_1"
    assert (discarded / "receipt.json").is_file() and (discarded / "run.out").is_file()
    assert (discarded / ".cache" / "vision" / "A.json").is_file()
    assert not (discarded.parent / "discarded_2").exists()


def test_missing_cache_on_pending_job_is_restored(experiment):
    make(experiment, repeats=1)
    shutil.rmtree(experiment.dest / "r1" / "A" / "two" / ".cache")
    seen = {}
    assert set(run(experiment, runner=cache_runner(seen=seen)).values()) == {"succeeded"}
    assert "http/staged.css" in seen["r1/A/two"]


def test_refine_mode_that_never_refines_warns(experiment):
    refiner_experiment(experiment, "refine")
    work = experiment.dest / "r1" / "B" / "one"
    fake_result(work, 7.0)
    text = bench.build_report(experiment.dest)
    assert "never used" in text
    assert f"NOTE: {bench.REUSE_NOTE}" in text
