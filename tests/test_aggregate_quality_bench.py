import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aggregate_quality_bench", ROOT / "scripts" / "aggregate_quality_bench.py")
aggregate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aggregate)


def item(path, score, iteration=1, page="index", refine_failed=None):
    return {"page": page, "iteration": iteration, "path": path, "overall_score": score, "refine_failed": refine_failed, "fallback": None, "html_similarity_to_base": None, "class_jaccard_to_base": None, "defects_fixed": None, "defects_new": None, "defects_persisting": None}


def test_path_summary_counts_means_and_refine_failures():
    runs = [{"run": "run_1", "iterations": [item("initial", 6.0), item("refine", 8.0, 2), item("redesign", 5.0, 3, refine_failed=True), item("unrecorded", 4.0, 4)]}]

    summary = aggregate.path_summary(runs)

    assert summary["initial"] == {"count": 1, "mean_overall": 6.0, "refine_failed_count": 0}
    assert summary["refine"]["mean_overall"] == 8.0
    assert summary["redesign"]["refine_failed_count"] == 1
    assert summary["unrecorded"]["count"] == 1


def test_path_summary_does_not_count_the_same_run_iteration_twice():
    runs = [{"run": "run_1", "iterations": [item("initial", 6.0)]}, {"run": "run_1", "iterations": [item("initial", 6.0)]}]

    assert aggregate.path_summary(runs)["initial"]["count"] == 1


def test_path_summary_is_per_mode_so_initial_results_are_not_merged():
    rewrite = [{"run": "run_a", "iterations": [item("initial", 6.0)]}]
    refine = [{"run": "run_b", "iterations": [item("initial", 8.0)]}]

    assert aggregate.path_summary(rewrite)["initial"]["mean_overall"] == 6.0
    assert aggregate.path_summary(refine)["initial"]["mean_overall"] == 8.0


def test_scores_text_marks_kept_iteration_and_higher_reverted_one():
    iterations = [
        {**item("initial", 7.25, 1), "selected": False},
        {**item("redesign", 7.625, 2), "selected": True},
        {**item("redesign", 8.25, 3), "selected": False},
    ]
    assert aggregate.scores_text(iterations) == "i1=7.25, i2=7.625*, i3=8.25 (not kept)"


def test_scores_text_without_recorded_selection_is_unmarked():
    assert aggregate.scores_text([item("initial", 7.0, 1), item("refine", 8.0, 2)]) == "i1=7, i2=8"


def test_scores_text_compares_against_the_kept_iteration_of_the_same_page():
    iterations = [
        {**item("initial", 6.0, 1, page="a"), "selected": True},
        {**item("redesign", 6.5, 2, page="a"), "selected": False},
        {**item("initial", 8.0, 1, page="b"), "selected": True},
        {**item("redesign", 7.0, 2, page="b"), "selected": False},
    ]
    assert aggregate.scores_text(iterations) == "a:i1=6*, a:i2=6.5 (not kept), b:i1=8*, b:i2=7"


def test_class_jaccard_compares_class_name_sets():
    assert aggregate.class_jaccard('<div class="a b"></div>', '<div class="b c"></div>') == 1 / 3
    assert aggregate.class_jaccard("<p>x</p>", "<p>y</p>") is None


def test_html_similarity_is_line_ratio():
    assert aggregate.html_similarity("a\nb\nc\nd", "a\nb\nx\nd") == 0.75


def test_defect_counts_maps_statuses_and_ignores_inspection():
    history = [
        {"defect": "d1", "status": "fixed", "iterations": 1},
        {"defect": "d2", "status": "new", "iterations": 1},
        {"defect": "d3", "status": "reintroduced", "iterations": 1},
        {"defect": "d4", "status": "persisting", "iterations": 2},
        {"defect": "d5", "status": "inspection", "iterations": 1},
    ]
    assert aggregate.defect_counts(history) == {"defects_fixed": 1, "defects_new": 2, "defects_persisting": 1}


def test_revision_metrics_uses_recorded_base_and_next_iteration_feedback(tmp_path):
    htmls = {1: '<div class="a b">one</div>\n', 2: '<div class="b c">two</div>\n', 3: '<div class="b c">three</div>\n'}
    for number, html in htmls.items():
        (tmp_path / "iterations" / f"iter{number}").mkdir(parents=True)
        (tmp_path / "iterations" / f"iter{number}" / "index.html").write_text(html, encoding="utf-8")
    feedback = tmp_path / "iterations" / "iter3" / "data" / "index"
    feedback.mkdir(parents=True)
    history = [{"defect": "d1", "status": "fixed", "iterations": 1}, {"defect": "d2", "status": "new", "iterations": 1}, {"defect": "d3", "status": "persisting", "iterations": 2}]
    (feedback / "feedback.json").write_text(json.dumps({"defect_history": history}), encoding="utf-8")
    (feedback / "route.json").write_text(json.dumps({"base_iteration": 2}), encoding="utf-8")

    second = aggregate.revision_metrics(tmp_path, "index", 2, htmls[2], {"path": "redesign", "base_iteration": 1})
    assert second["base_inferred"] is False
    assert second["class_jaccard_to_base"] == 1 / 3
    assert (second["defects_fixed"], second["defects_new"], second["defects_persisting"]) == (1, 1, 1)

    third = aggregate.revision_metrics(tmp_path, "index", 3, htmls[3], {"path": "edit"})
    assert (third["base_iteration"], third["base_inferred"], third["defects_fixed"]) == (2, True, None)


def write_iteration(tmp_path, number, html=None, feedback=None, route=None):
    folder = tmp_path / "iterations" / f"iter{number}"
    if html is not None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "index.html").write_text(html, encoding="utf-8")
    if feedback is not None or route is not None:
        (folder / "data" / "index").mkdir(parents=True, exist_ok=True)
    if feedback is not None:
        (folder / "data" / "index" / "feedback.json").write_text(json.dumps(feedback), encoding="utf-8")
    if route is not None:
        (folder / "data" / "index" / "route.json").write_text(json.dumps(route), encoding="utf-8")


def test_revision_metrics_prefers_the_iterations_own_ledger_over_the_next_feedback(tmp_path):
    html = '<div class="a">two</div>\n'
    write_iteration(tmp_path, 1, '<div class="a">one</div>\n')
    write_iteration(tmp_path, 2, html, feedback={"ledger_after": [{"defect": "d1", "status": "fixed", "iterations": 1}]})
    write_iteration(tmp_path, 3, feedback={"defect_history": [{"defect": "d2", "status": "new", "iterations": 3}]}, route={"base_iteration": 2})

    metrics = aggregate.revision_metrics(tmp_path, "index", 2, html, {"path": "redesign", "base_iteration": 1})
    assert (metrics["defects_fixed"], metrics["defects_new"], metrics["defects_persisting"]) == (1, 0, 0)


def test_revision_metrics_ignores_a_next_iteration_built_on_another_base(tmp_path):
    html = '<div class="a">two</div>\n'
    write_iteration(tmp_path, 1, '<div class="a">one</div>\n')
    write_iteration(tmp_path, 2, html)
    write_iteration(tmp_path, 3, feedback={"defect_history": [{"defect": "d1", "status": "fixed", "iterations": 1}]}, route={"base_iteration": 1})

    metrics = aggregate.revision_metrics(tmp_path, "index", 2, html, {"path": "redesign", "base_iteration": 1})
    assert (metrics["defects_fixed"], metrics["defects_new"], metrics["defects_persisting"]) == (None, None, None)


def test_revision_metrics_ignores_a_next_iteration_without_a_route(tmp_path):
    html = '<div class="a">two</div>\n'
    write_iteration(tmp_path, 1, '<div class="a">one</div>\n')
    write_iteration(tmp_path, 2, html)
    write_iteration(tmp_path, 3, feedback={"defect_history": [{"defect": "d1", "status": "fixed", "iterations": 1}]})

    metrics = aggregate.revision_metrics(tmp_path, "index", 2, html, {"path": "redesign", "base_iteration": 1})
    assert (metrics["defects_fixed"], metrics["defects_new"], metrics["defects_persisting"]) == (None, None, None)


def test_revision_metrics_counts_every_fixed_defect_in_the_ledger(tmp_path):
    html = '<div class="a">two</div>\n'
    fixed = [{"defect": f"d{number}", "status": "fixed", "iterations": 1} for number in range(35)]
    write_iteration(tmp_path, 1, '<div class="a">one</div>\n')
    write_iteration(tmp_path, 2, html, feedback={"ledger_after": fixed})

    metrics = aggregate.revision_metrics(tmp_path, "index", 2, html, {"path": "redesign", "base_iteration": 1})
    assert metrics["defects_fixed"] == 35


def test_revision_metrics_tolerates_a_base_without_html(tmp_path):
    html = '<div class="a">two</div>\n'
    write_iteration(tmp_path, 2, html, feedback={"ledger_after": []})

    metrics = aggregate.revision_metrics(tmp_path, "index", 2, html, {"path": "redesign", "base_iteration": 1})
    assert (metrics["base_iteration"], metrics["html_similarity_to_base"], metrics["class_jaccard_to_base"], metrics["defects_fixed"]) == (1, None, None, 0)


def test_revision_metrics_reports_null_counts_when_the_ledger_is_null(tmp_path):
    html = '<div class="a">two</div>\n'
    write_iteration(tmp_path, 1, '<div class="a">one</div>\n')
    write_iteration(tmp_path, 2, html, feedback={"ledger_after": None})

    metrics = aggregate.revision_metrics(tmp_path, "index", 2, html, {"path": "redesign", "base_iteration": 1})
    assert (metrics["defects_fixed"], metrics["defects_new"], metrics["defects_persisting"]) == (None, None, None)


def test_route_summary_excludes_fallback_and_sums_defects():
    runs = [{"run": "run_1", "iterations": [
        {**item("redesign", 6.0, 2), "html_similarity_to_base": 0.25, "class_jaccard_to_base": 0.5, "defects_fixed": 0, "defects_new": 2},
        {**item("redesign", 8.0, 3), "html_similarity_to_base": 0.75, "class_jaccard_to_base": 0.5, "defects_fixed": 1, "defects_new": 0},
        {**item("redesign", 2.0, 4), "fallback": "context_overflow"},
        item("initial", 7.0, 1),
    ]}]
    summary = aggregate.route_summary(runs)
    assert summary["redesign"] == {"count": 2, "fallback_excluded": 1, "mean_overall": 7.0, "mean_similarity": 0.5, "mean_jaccard": 0.5, "defects_fixed": 1, "defects_new": 2}
    assert summary["refine"] == {"count": 0, "fallback_excluded": 0, "mean_overall": None, "mean_similarity": None, "mean_jaccard": None, "defects_fixed": None, "defects_new": None}


def test_revision_text_lists_inferred_base_and_fallback_reason():
    text = aggregate.revision_text({**item("redesign", 6.0, 2), "base_iteration": 1, "base_inferred": True, "html_similarity_to_base": 0.25, "class_jaccard_to_base": 0.5, "defects_fixed": None, "defects_new": None, "defects_persisting": None, "fallback": "context_overflow"})
    assert text == ", base=i1 (inferred), similarity=0.250, jaccard=0.500, defects fixed=unavailable, new=unavailable, persisting=unavailable, fallback=context_overflow"
