import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from wra.browser.models import BrowserEvaluationResult, BrowserViewportResult
from wra.core.models import InputConfig
from wra.core.output import OutputManager, _Best, _site_entries, reroot_assets, select_site_iteration
from wra.core.publication import published_html_path, recover_publication, replace_text
from wra.viewer.data import asset_folder


def test_saves_each_page_of_each_iteration(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>index 1</html>", design_spec={"a": 1}, validation={"valid": True}, evaluation={"overall_score": 7.0}, score=7.0)
    manager.save_iteration(iteration=1, slug="about", html="<html>about 1</html>", evaluation={"overall_score": 6.0}, score=6.0)
    manager.save_iteration(iteration=2, slug="index", html="<html>index 2</html>", evaluation={"overall_score": 9.0}, score=9.0)

    assert (tmp_path / "iterations" / "iter1" / "index.html").read_text(encoding="utf-8") == "<html>index 1</html>"
    assert (tmp_path / "iterations" / "iter1" / "about.html").is_file()
    assert (tmp_path / "iterations" / "iter2" / "index.html").is_file()
    assert (tmp_path / "iterations" / "iter1" / "data" / "index" / "design.json").is_file()
    assert (tmp_path / "iterations" / "iter1" / "data" / "index" / "validation.json").is_file()
    assert (tmp_path / "iterations" / "iter1" / "data" / "about" / "evaluation.json").is_file()


def test_route_json_is_written_only_when_a_path_is_given(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>a</html>", score=7.0, path="redesign", refine_failed=True)
    manager.save_iteration(iteration=2, slug="index", html="<html>b</html>", score=8.0)

    route = json.loads((tmp_path / "iterations" / "iter1" / "data" / "index" / "route.json").read_text(encoding="utf-8"))
    assert route == {"path": "redesign", "refine_failed": True, "base_iteration": None, "reason": None, "hard_regression": None, "fallback": None}
    assert not (tmp_path / "iterations" / "iter2" / "data" / "index" / "route.json").exists()


def test_finalize_writes_the_best_iteration_per_page(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>first</html>", score=7.0)
    manager.save_iteration(iteration=2, slug="index", html="<html>best</html>", score=9.0)
    manager.save_iteration(iteration=3, slug="index", html="<html>worse</html>", score=8.0)

    final = manager.finalize("index")
    assert final == tmp_path / "index.html"
    assert final.read_text(encoding="utf-8") == "<html>best</html>"

    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["index"] == {"best_iteration": 2, "best_score": 9.0}


def test_best_mode_writes_no_iteration_tree(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "best")
    manager.save_iteration(iteration=1, slug="index", html="<html>only</html>", score=5.0)
    manager.finalize("index")

    assert not (tmp_path / "iterations").exists()
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>only</html>"


def test_the_page_order_is_on_disk_before_anything_is_redesigned(tmp_path: Path) -> None:
    """A reader must not have to guess the entry page from alphabetical order."""
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index", "about"])

    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert list(result["pages"]) == ["index", "about"]
    assert result["entry"] == "index"
    assert result["pages"]["index"] == {"best_iteration": None, "best_score": None}


def test_the_registered_order_survives_finalizing(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index", "about"])
    manager.save_iteration(iteration=1, slug="about", html="<html>about</html>", score=6.0)
    manager.save_iteration(iteration=1, slug="index", html="<html>index</html>", score=8.0)
    manager.finalize("about")
    manager.finalize("index")

    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert list(result["pages"]) == ["index", "about"]
    assert result["entry"] == "index"
    assert result["best_score"] == 8.0


def test_iteration_copies_reach_the_shared_assets(tmp_path: Path) -> None:
    """iterations/iter1/index.html sits two levels below the run's assets/."""
    manager = OutputManager(tmp_path, "all")
    html = '<img src="assets/hero.png"><div style="background:url(assets/bg.jpg)"><a href="about.html">about</a>'
    manager.save_iteration(iteration=1, slug="index", html=html, score=1.0)
    saved = (tmp_path / "iterations" / "iter1" / "index.html").read_text(encoding="utf-8")

    assert 'src="../../assets/hero.png"' in saved
    assert "url(../../assets/bg.jpg)" in saved
    # A sibling page sits right beside it, so cross-page links stay as they are.
    assert 'href="about.html"' in saved


def test_a_custom_asset_directory_is_rerooted_in_iteration_pages(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all", asset_directory="media")
    html = '<img src="media/hero.png" srcset="media/a.png 1x"><div style="background:url(media/bg.jpg)"></div><img src="assets/x.png">'
    manager.save_iteration(iteration=1, slug="index", html=html, score=1.0)
    saved = (tmp_path / "iterations" / "iter1" / "index.html").read_text(encoding="utf-8")
    assert 'src="../../media/hero.png"' in saved
    assert "../../media/a.png 1x" in saved
    assert "url(../../media/bg.jpg)" in saved
    assert 'src="assets/x.png"' in saved


def test_reroot_does_not_touch_a_directory_that_merely_starts_with_the_name() -> None:
    html = '<img src="media-extra/a.png"><img src="media/a.png">'
    rerooted = reroot_assets(html, "../../", "media")
    assert 'src="media-extra/a.png"' in rerooted
    assert 'src="../../media/a.png"' in rerooted


def test_the_final_page_keeps_its_plain_asset_paths(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html='<img src="assets/hero.png">', score=1.0)
    manager.finalize("index")
    assert 'src="assets/hero.png"' in (tmp_path / "index.html").read_text(encoding="utf-8")


def test_reroot_handles_srcset_entries() -> None:
    html = '<img srcset="assets/a.png 1x, assets/b.png 2x, https://cdn/x.png 3x">'
    rerooted = reroot_assets(html, "../../")
    assert "../../assets/a.png 1x" in rerooted
    assert "../../assets/b.png 2x" in rerooted
    assert "https://cdn/x.png 3x" in rerooted


def test_reroot_with_no_prefix_is_a_no_op() -> None:
    html = '<img src="assets/hero.png">'
    assert reroot_assets(html, "") == html


def test_archived_asset_urls_keep_unquoted_and_data_srcset_values(tmp_path: Path) -> None:
    html = '<img src=site%20media/logo.png srcset="data:image/png;base64,AA== 1x, site%20media/large.png 2x">'
    path = OutputManager(tmp_path, "all", "site media").save_iteration(1, "index", html).html_path
    assert path.read_text(encoding="utf-8") == html.replace("site%20media/", "../../site%20media/")


@pytest.mark.parametrize("value", ["assets", "media", "static/img"])
def test_asset_directory_passes_through_unchanged(value: str) -> None:
    assert InputConfig(asset_directory=value).asset_directory == value


@pytest.mark.parametrize(("value", "expected"), [
    ("media/", "media"), ("./media", "media"), ("a//b", "a/b"), ("a/./b", "a/b"), ("././media", "media"),
    ("media/.", "media"), (" a / b ", "a/b"), ("a\\b", "a/b"), ("미디어", "미디어"),
])
def test_asset_directory_is_normalised(value: str, expected: str) -> None:
    assert InputConfig(asset_directory=value).asset_directory == expected


@pytest.mark.parametrize("value", [
    "", " ", "/", ".", "./", "..", "../media", "media/../../x", "C:/media", "C:\\media",
    "a\x00b", "a\nb", "a/b.", "a./b", "a/b ./c", "a/../b",
])
def test_asset_directory_rejects_paths_outside_the_run(value: str) -> None:
    with pytest.raises(ValueError):
        InputConfig(asset_directory=value)


@pytest.mark.parametrize("value", [
    "final", "original", "iteration", "iteration/3", "iterations", "data", "Data", "ITERATIONS", "Final/x",
    ".git", ".hidden", ".cache/img", "./.git", "data/sub",
])
def test_asset_directory_rejects_reserved_first_segments(value: str) -> None:
    with pytest.raises(ValueError, match="reserved"):
        InputConfig(asset_directory=value)


@pytest.mark.parametrize("value", ["assets", "media", "static/img", "my-assets", "미디어", "a//b", "././media", "media/.", "x/data", "x/.git", "final2", "metadata"])
def test_every_accepted_asset_directory_is_accepted_by_the_viewer(tmp_path: Path, value: str) -> None:
    accepted = InputConfig(asset_directory=value).asset_directory
    (tmp_path / "result.json").write_text(json.dumps({"asset_directory": accepted}), encoding="utf-8")
    assert asset_folder(tmp_path) == accepted


def test_a_normalised_asset_directory_reroots_its_images() -> None:
    html = '<img src="media/a.png">'
    rerooted = reroot_assets(html, "../../", InputConfig(asset_directory="media/").asset_directory)
    assert 'src="../../media/a.png"' in rerooted


# --- a killed run keeps what it had already earned ---------------------------

def test_a_run_that_never_reaches_finalize_still_has_its_best(tmp_path: Path) -> None:
    """Termination is normally off, so a run ends by being stopped -- sometimes
    by a kill that never unwinds. What was scored must already be on disk."""
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>first</html>", score=7.0)
    manager.save_iteration(iteration=2, slug="index", html="<html>best</html>", score=9.0)
    # No finalize(): the process is gone.

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>best</html>"
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["index"] == {"best_iteration": 2, "best_score": 9.0}


def test_a_worse_iteration_does_not_overwrite_the_published_page(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>best</html>", score=9.0)
    manager.save_iteration(iteration=2, slug="index", html="<html>worse</html>", score=8.0)

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>best</html>"


def test_an_unscored_iteration_does_not_overwrite_the_published_page(tmp_path: Path) -> None:
    """An iteration whose HTML failed validation is never evaluated, so it
    arrives with no score. It must not become the best: the run root would end
    up holding a page the loop itself rejected."""
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>best</html>", score=9.0)
    manager.save_iteration(iteration=2, slug="index", html="<broken", score=None)

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>best</html>"
    assert manager.finalize("index").read_text(encoding="utf-8") == "<html>best</html>"
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["index"] == {"best_iteration": 1, "best_score": 9.0}


def test_an_unscored_first_iteration_is_saved_but_not_published(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>only</html>", score=None, floor_violations=[])

    assert (tmp_path / "iterations" / "iter1" / "index.html").is_file()
    assert not (tmp_path / "index.html").exists()
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["index"] == {"best_iteration": None, "best_score": None}
    assert "floor_met" not in result


def test_a_repaired_best_marks_its_evaluation_stale(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>a</html>", score=7.0, floor_violations=["x"])
    assert "evaluation_stale" not in json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    manager.replace_best_html("index", "<html>repaired</html>", [])
    manager.finalize("index")

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>repaired</html>"
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["index"]["evaluation_stale"] is True
    assert result["evaluation_stale"] is True
    assert result["floor_met"] is True


def test_every_page_is_published_as_it_is_scored(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index", "about"])
    manager.save_iteration(iteration=1, slug="index", html="<html>i</html>", score=7.0)
    manager.save_iteration(iteration=1, slug="about", html="<html>a</html>", score=6.0)

    assert (tmp_path / "index.html").is_file() and (tmp_path / "about.html").is_file()
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["about"]["best_score"] == 6.0


# --- the floor gate: a page failing deterministic checks is not the best while a passing one exists ---

def _floor_result(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))


def test_a_higher_scoring_page_failing_the_floor_does_not_replace_a_passing_best(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>passing</html>", score=6.0, floor_violations=[])
    manager.save_iteration(iteration=2, slug="index", html="<html>failing</html>", score=9.0, floor_violations=["brief fact missing from page: item A"])

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>passing</html>"
    result = _floor_result(tmp_path)
    assert result["pages"]["index"] == {"best_iteration": 1, "best_score": 6.0, "floor_met": True, "floor_violations": []}
    assert result["floor_met"] is True


def test_a_lower_scoring_page_passing_the_floor_replaces_a_failing_best(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>failing</html>", score=9.0, floor_violations=["x"])
    manager.save_iteration(iteration=2, slug="index", html="<html>passing</html>", score=6.0, floor_violations=[])

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>passing</html>"
    assert _floor_result(tmp_path)["pages"]["index"]["best_iteration"] == 2


def test_when_every_page_fails_the_floor_the_fewest_violations_win_then_the_score(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>two</html>", score=9.0, floor_violations=["a", "b"])
    manager.save_iteration(iteration=2, slug="index", html="<html>one</html>", score=5.0, floor_violations=["a"])
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>one</html>"
    manager.save_iteration(iteration=3, slug="index", html="<html>one better</html>", score=7.0, floor_violations=["c"])
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>one better</html>"
    manager.save_iteration(iteration=4, slug="index", html="<html>one worse</html>", score=6.0, floor_violations=["d"])
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>one better</html>"
    result = _floor_result(tmp_path)
    assert result["pages"]["index"]["floor_met"] is False
    assert result["floor_met"] is False


def test_an_unscored_page_never_wins_the_floor_gate(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>failing</html>", score=5.0, floor_violations=["a", "b"])
    manager.save_iteration(iteration=2, slug="index", html="<broken", score=None, floor_violations=[])
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>failing</html>"


def test_floor_keys_are_absent_when_no_violations_were_given(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>a</html>", score=7.0)

    result = _floor_result(tmp_path)
    assert result["pages"]["index"] == {"best_iteration": 1, "best_score": 7.0}
    assert "floor_met" not in result
    assert not (tmp_path / "iterations" / "iter1" / "data" / "index" / "floor.json").exists()


def test_floor_json_is_written_per_iteration_in_all_mode_only(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path / "all", "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>a</html>", score=7.0, floor_violations=["a"])
    floor = json.loads((tmp_path / "all" / "iterations" / "iter1" / "data" / "index" / "floor.json").read_text(encoding="utf-8"))
    assert floor == {"passed": False, "violations": ["a"]}

    best_only = OutputManager(tmp_path / "best", "best")
    best_only.register_pages(["index"])
    best_only.save_iteration(iteration=1, slug="index", html="<html>a</html>", score=7.0, floor_violations=[])
    assert not (tmp_path / "best" / "iterations").exists()


def _evidence_names(tmp_path: Path, slug: str = "index") -> set[str]:
    data_dir = tmp_path / "data" / slug
    return {path.name for path in data_dir.glob("*.json")} & {"design.json", "validation.json", "evaluation.json", "browser.json", "route.json", "feedback.json", "floor.json"}


def test_best_mode_keeps_the_adopted_attempts_metadata(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "best")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>1</html>", design_spec={"d": 1}, validation={"valid": True}, evaluation={"overall_score": 7.0}, score=7.0, path="redesign", floor_violations=["a"], feedback={"f": 1})
    data_dir = tmp_path / "data" / "index"
    assert json.loads((data_dir / "evaluation.json").read_text(encoding="utf-8")) == {"overall_score": 7.0}
    assert json.loads((data_dir / "floor.json").read_text(encoding="utf-8")) == {"passed": False, "violations": ["a"]}
    assert json.loads((data_dir / "route.json").read_text(encoding="utf-8"))["path"] == "redesign"
    assert _evidence_names(tmp_path) == {"design.json", "validation.json", "evaluation.json", "route.json", "feedback.json", "floor.json"}

    manager.save_iteration(iteration=2, slug="index", html="<html>2</html>", evaluation={"overall_score": 9.0}, validation={"valid": True, "n": 2}, score=9.0)
    assert json.loads((data_dir / "evaluation.json").read_text(encoding="utf-8")) == {"overall_score": 9.0}
    assert _evidence_names(tmp_path) == {"validation.json", "evaluation.json"}

    manager.save_iteration(iteration=3, slug="index", html="<html>3</html>", evaluation={"overall_score": 5.0}, score=5.0)
    assert json.loads((data_dir / "evaluation.json").read_text(encoding="utf-8")) == {"overall_score": 9.0}
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["pages"]["index"]["best_iteration"] == 2
    assert not (tmp_path / "iterations").exists()


def test_a_repaired_best_refreshes_floor_json(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "best")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>1</html>", evaluation={"overall_score": 7.0}, score=7.0, floor_violations=["a", "b"])
    manager.replace_best_html("index", "<html>fixed</html>", ["b"])
    manager.finalize("index")
    floor = json.loads((tmp_path / "data" / "index" / "floor.json").read_text(encoding="utf-8"))
    assert floor == {"passed": False, "violations": ["b"]}
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["pages"]["index"]["floor_violations"] == ["b"]

    manager.replace_best_html("index", "<html>clean</html>", [])
    manager.finalize("index")
    assert json.loads((tmp_path / "data" / "index" / "floor.json").read_text(encoding="utf-8")) == {"passed": True, "violations": []}


def test_best_mode_evidence_follows_the_site_iteration(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "best")
    manager.register_pages(["index", "about"])
    for iteration, score in ((1, 9.0), (2, 6.0)):
        for slug in ("index", "about"):
            manager.save_iteration(iteration=iteration, slug=slug, html=f"<html>{slug}{iteration}</html>", evaluation={"overall_score": score, "iteration": iteration}, score=score)
        manager.complete_iteration(iteration)
    for slug in ("index", "about"):
        assert json.loads((tmp_path / "data" / slug / "evaluation.json").read_text(encoding="utf-8"))["iteration"] == 1


def test_all_mode_writes_no_run_level_evidence(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>1</html>", evaluation={"overall_score": 7.0}, score=7.0)
    assert _evidence_names(tmp_path) == set()


# --- one site iteration for every page ---------------------------------------

def _entry(iteration: int, score: float, violations: list[str] | None = None) -> _Best:
    return _Best(iteration=iteration, score=score, html=f"<html>{iteration}</html>", browser_source=None, floor_violations=violations)


def _history(*iterations: dict[str, _Best]) -> dict[int, dict[str, _Best]]:
    return {number: pages for number, pages in enumerate(iterations, start=1)}


def test_the_iteration_meeting_every_floor_beats_a_higher_mean() -> None:
    history = _history(
        {"a": _entry(1, 9.0, ["x"]), "b": _entry(1, 9.0, [])},
        {"a": _entry(2, 6.0, []), "b": _entry(2, 6.0, [])},
    )
    assert select_site_iteration(history, ["a", "b"]) == 2


def test_with_no_iteration_meeting_every_floor_the_fewest_violations_win() -> None:
    history = _history(
        {"a": _entry(1, 9.0, ["x", "y"]), "b": _entry(1, 9.0, [])},
        {"a": _entry(2, 5.0, ["x"]), "b": _entry(2, 5.0, [])},
    )
    assert select_site_iteration(history, ["a", "b"]) == 2


def test_the_higher_mean_wins_then_the_higher_lowest_score_then_the_earlier_iteration() -> None:
    assert select_site_iteration(_history({"a": _entry(1, 6.0), "b": _entry(1, 6.0)}, {"a": _entry(2, 9.0), "b": _entry(2, 5.0)}), ["a", "b"]) == 2
    assert select_site_iteration(_history({"a": _entry(1, 8.0), "b": _entry(1, 4.0)}, {"a": _entry(2, 6.0), "b": _entry(2, 6.0)}), ["a", "b"]) == 2
    assert select_site_iteration(_history({"a": _entry(1, 7.0), "b": _entry(1, 7.0)}, {"a": _entry(2, 7.0), "b": _entry(2, 7.0)}), ["a", "b"]) == 1


def test_a_page_missing_from_every_iteration_leaves_no_site_iteration() -> None:
    history = _history({"a": _entry(1, 9.0)}, {"a": _entry(2, 9.0)})
    assert select_site_iteration(history, ["a", "b"]) is None


def test_a_page_that_stopped_early_carries_its_last_result_forward() -> None:
    history = _history({"a": _entry(1, 6.0), "b": _entry(1, 7.0)}, {"a": _entry(2, 9.0)})
    assert select_site_iteration(history, ["a", "b"]) == 2


def test_a_page_unscored_in_an_iteration_makes_it_ineligible_until_it_has_an_earlier_result() -> None:
    history = _history({"a": _entry(1, 9.0)}, {"a": _entry(2, 9.0), "b": _entry(2, 5.0)})
    assert select_site_iteration(history, ["a", "b"]) == 2


def test_a_single_page_has_no_site_iteration() -> None:
    assert select_site_iteration(_history({"a": _entry(1, 9.0)}), ["a"]) is None


def _site_manager(tmp_path: Path, mode: str = "all") -> OutputManager:
    manager = OutputManager(tmp_path, mode)
    manager.register_pages(["index", "about"])
    return manager


def _score_iteration(manager: OutputManager, iteration: int, index: float, about: float) -> None:
    manager.save_iteration(iteration=iteration, slug="index", html=f"<html>index {iteration}</html>", score=index, floor_violations=[])
    manager.save_iteration(iteration=iteration, slug="about", html=f"<html>about {iteration}</html>", score=about, floor_violations=[])
    manager.complete_iteration(iteration)


def _published(tmp_path: Path) -> tuple[str, str]:
    return (tmp_path / "index.html").read_text(encoding="utf-8"), (tmp_path / "about.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["all", "best"])
def test_every_page_is_published_from_the_same_iteration(tmp_path: Path, mode: str) -> None:
    manager = _site_manager(tmp_path, mode)
    _score_iteration(manager, 1, 7.0, 7.0)
    assert _published(tmp_path) == ("<html>index 1</html>", "<html>about 1</html>")
    _score_iteration(manager, 2, 9.0, 3.0)
    assert _published(tmp_path) == ("<html>index 1</html>", "<html>about 1</html>")
    _score_iteration(manager, 3, 5.0, 9.0)
    assert _published(tmp_path) == ("<html>index 1</html>", "<html>about 1</html>")
    assert manager.site_iteration == 1
    result = _floor_result(tmp_path)
    assert {page["best_iteration"] for page in result["pages"].values()} == {1}
    assert result["best_iteration"] == 1
    assert result["best_score"] == 7.0
    assert result["min_score"] == 7.0
    assert result["floor_met"] is True
    assert (tmp_path / "iterations").exists() == (mode == "all")


def test_the_site_follows_the_best_combination_not_each_pages_own_best(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path)
    _score_iteration(manager, 1, 6.0, 6.0)
    _score_iteration(manager, 2, 9.0, 3.0)
    _score_iteration(manager, 3, 7.0, 9.0)

    assert _published(tmp_path) == ("<html>index 3</html>", "<html>about 3</html>")
    result = _floor_result(tmp_path)
    assert result["best_iteration"] == 3
    assert result["best_score"] == 8.0
    assert result["min_score"] == 7.0


def test_a_page_scored_mid_iteration_does_not_touch_the_published_site(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path)
    _score_iteration(manager, 1, 6.0, 6.0)
    manager.save_iteration(iteration=2, slug="index", html="<html>index 2</html>", score=9.0, floor_violations=[])

    assert _published(tmp_path) == ("<html>index 1</html>", "<html>about 1</html>")
    assert _floor_result(tmp_path)["pages"]["index"]["best_iteration"] == 1


def test_a_repair_rewrites_the_site_iterations_page_and_marks_it_stale(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path)
    _score_iteration(manager, 1, 7.0, 7.0)
    _score_iteration(manager, 2, 9.0, 3.0)
    manager.replace_best_html("index", "<html>index repaired</html>", [])
    manager.finalize("index")

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>index repaired</html>"
    result = _floor_result(tmp_path)
    assert result["pages"]["index"]["evaluation_stale"] is True
    assert result["evaluation_stale"] is True
    assert result["pages"]["index"]["best_iteration"] == 1


def test_switching_the_site_iteration_writes_result_json_once_after_every_page(tmp_path: Path, monkeypatch) -> None:
    manager = _site_manager(tmp_path)
    manager.save_iteration(iteration=1, slug="index", html="<html>index 1</html>", score=7.0, floor_violations=[])
    manager.save_iteration(iteration=1, slug="about", html="<html>about 1</html>", score=7.0, floor_violations=[])
    seen = []
    original = manager.write_result
    monkeypatch.setattr(manager, "write_result", lambda: seen.append(_published(tmp_path)) or original())

    manager.complete_iteration(1)

    assert seen == [("<html>index 1</html>", "<html>about 1</html>")]


def test_site_never_selects_a_rejected_higher_scoring_candidate(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path)
    _score_iteration(manager, 1, 7, 7)
    manager.save_iteration(2, "index", "<html>regression</html>", score=9, adoptable=False)
    manager.save_iteration(2, "about", "<html>improved</html>", score=9)
    manager.complete_iteration(2)
    assert _published(tmp_path) == ("<html>index 1</html>", "<html>improved</html>")
    assert _floor_result(tmp_path)["pages"]["index"]["best_iteration"] == 1


def test_site_snapshots_survive_interrupted_root_export(tmp_path: Path, monkeypatch) -> None:
    manager = _site_manager(tmp_path, "best")
    _score_iteration(manager, 1, 7, 7)
    old = _floor_result(tmp_path)
    import wra.core.output as output
    export = output.export_page

    def interrupt_after_one_page(run_dir, slug, publication):
        if slug == "about":
            raise KeyboardInterrupt
        export(run_dir, slug, publication)

    monkeypatch.setattr(output, "export_page", interrupt_after_one_page)
    with pytest.raises(KeyboardInterrupt):
        _score_iteration(manager, 2, 9, 9)
    current = _floor_result(tmp_path)
    for version, iteration in ((old, 1), (current, 2)):
        assert version["best_iteration"] == iteration
        for slug, page in version["pages"].items():
            assert published_html_path(tmp_path, slug, page).read_text() == f"<html>{slug} {iteration}</html>"
    recover_publication(tmp_path)
    assert _published(tmp_path) == ("<html>index 2</html>", "<html>about 2</html>")


def test_site_snapshot_failure_preserves_previous_manifest(tmp_path: Path, monkeypatch) -> None:
    manager = _site_manager(tmp_path)
    _score_iteration(manager, 1, 7, 7)
    old = _floor_result(tmp_path)
    monkeypatch.setattr("wra.core.output.snapshot_page", lambda *args: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError, match="full"):
        _score_iteration(manager, 2, 8, 8)
    assert _floor_result(tmp_path) == old
    assert manager.site_iteration == 1
    assert _published(tmp_path) == ("<html>index 1</html>", "<html>about 1</html>")


def test_superseded_site_snapshots_are_deleted_and_never_a_referenced_one(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path, "best")
    _score_iteration(manager, 1, 7, 7)
    first = {page["publication"] for page in _floor_result(tmp_path)["pages"].values()}
    _score_iteration(manager, 2, 9, 9)
    current = {page["publication"] for page in _floor_result(tmp_path)["pages"].values()}
    on_disk = {path.name for path in (tmp_path / "data" / ".published").iterdir() if path.is_dir()}
    assert first.isdisjoint(current)
    assert on_disk == current
    assert all(entry.publication is None for entry in manager._history[1].values())
    assert _published(tmp_path) == ("<html>index 2</html>", "<html>about 2</html>")


def test_replace_text_does_not_retry_a_directory_target(tmp_path: Path, monkeypatch) -> None:
    sleeps = []
    monkeypatch.setattr("wra.core.publication.time.sleep", sleeps.append)
    target = tmp_path / "index.html"
    target.mkdir()
    with pytest.raises(OSError):
        replace_text(target, "<html></html>")
    assert sleeps == []
    assert not list(tmp_path.glob(".*.tmp"))


def test_site_prefers_the_round_preserving_shared_source_facts(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path)
    manager.shared_source_validator = lambda html: [] if "index 1" in html["index"] else ["dropped fact"]
    _score_iteration(manager, 1, 7, 7)
    _score_iteration(manager, 2, 9, 9)
    assert manager.site_iteration == 1
    assert _floor_result(tmp_path)["shared_source_findings"] == []
    manager.replace_best_html("index", "<html>changed</html>", [])
    assert _floor_result(tmp_path)["shared_source_findings"] == ["dropped fact"]


def _browser_run(directory: Path) -> BrowserEvaluationResult:
    directory.mkdir(parents=True)
    (directory / "shot.png").write_bytes(b"png")
    return BrowserEvaluationResult(enabled=True, viewports=[BrowserViewportResult(name="desktop", width=1, height=1, screenshot_path=str(directory / "shot.png"))])


def test_a_best_without_browser_artifacts_clears_the_previous_ones(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "best")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>1</html>", score=7.0, browser=_browser_run(tmp_path / "tmp" / "iteration_001"))
    assert (tmp_path / "data" / "index" / "browser" / "shot.png").is_file()

    manager.save_iteration(iteration=2, slug="index", html="<html>2</html>", score=9.0)

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>2</html>"
    assert not (tmp_path / "data" / "index" / "browser").exists()


def test_a_single_page_run_never_enters_site_mode(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>1</html>", score=7.0, floor_violations=[])
    manager.complete_iteration(1)
    manager.save_iteration(iteration=2, slug="index", html="<html>2</html>", score=9.0, floor_violations=[])
    manager.complete_iteration(2)

    assert manager.site_iteration is None
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>2</html>"
    result = _floor_result(tmp_path)
    assert "min_score" not in result
    assert result["best_iteration"] == 2 and result["best_score"] == 9.0


def test_a_repairing_iteration_replaces_a_higher_scoring_best(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>stuck</html>", score=7.625)
    manager.save_iteration(iteration=2, slug="index", html="<html>unrepaired</html>", score=7.25)
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>stuck</html>"

    manager.save_iteration(iteration=3, slug="index", html="<html>repaired</html>", score=7.25, repairs=True)

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>repaired</html>"


def test_a_blocked_iteration_does_not_replace_a_higher_scoring_clean_best(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>clean</html>", score=7.25)
    manager.save_iteration(iteration=2, slug="index", html="<html>stuck</html>", score=7.5, blocked=True)
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>clean</html>"

    manager.save_iteration(iteration=3, slug="index", html="<html>better</html>", score=7.8)

    assert (tmp_path / "index.html").read_text(encoding="utf-8") == "<html>better</html>"


def test_a_blocked_iteration_is_not_published_on_a_multi_page_site(tmp_path: Path) -> None:
    manager = _site_manager(tmp_path)
    manager.save_iteration(iteration=1, slug="index", html="<html>index clean</html>", score=7.0, floor_violations=[])
    manager.save_iteration(iteration=1, slug="about", html="<html>about 1</html>", score=7.0, floor_violations=[])
    manager.complete_iteration(1)

    manager.save_iteration(iteration=2, slug="index", html="<html>index blocked</html>", score=8.0, floor_violations=[], blocked=True)
    manager.save_iteration(iteration=2, slug="about", html="<html>about 2</html>", score=9.0, floor_violations=[])
    manager.complete_iteration(2)

    assert _published(tmp_path) == ("<html>index clean</html>", "<html>about 2</html>")


def test_result_json_records_the_run_status_and_why_each_page_was_kept(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index", "about"])
    manager.save_iteration(iteration=1, slug="index", html="<html>i</html>", score=7.0, floor_violations=[])
    manager.save_iteration(iteration=1, slug="about", html="<html>a</html>", score=6.0, floor_violations=[])
    assert _floor_result(tmp_path)["status"] == "running"

    manager.record_failure("about", "context exceeded")
    manager.record_kept("index", {"iteration": 1, "score": 7.0, "floor_violations": 0, "reason": "highest score with no floor violations"})
    assert _floor_result(tmp_path)["status"] == "running"

    manager.mark_finished()
    result = _floor_result(tmp_path)
    assert result["status"] == "stopped_early"
    assert result["pages"]["about"]["stopped_reason"] == "context exceeded"
    assert result["pages"]["index"]["kept"]["reason"] == "highest score with no floor violations"

    manager.record_failure("never", "boom")
    assert _floor_result(tmp_path)["status"] == "failed"


def test_a_finished_run_without_failures_is_completed(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>i</html>", score=7.0, floor_violations=[])
    manager.mark_finished()

    assert _floor_result(tmp_path)["status"] == "completed"


def test_an_interrupted_run_is_not_reported_as_completed(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.register_pages(["index"])
    manager.save_iteration(iteration=1, slug="index", html="<html>i</html>", score=7.0, floor_violations=[])
    manager.mark_finished(interrupted=True)

    assert _floor_result(tmp_path)["status"] == "interrupted"


def test_a_page_that_stopped_early_carries_its_best_result_forward() -> None:
    history = _history(
        {"a": _entry(1, 6.0), "b": _entry(1, 7.0)},
        {"a": _entry(2, 8.0), "b": _entry(2, 7.0)},
        {"a": _entry(3, 7.0), "b": _entry(3, 7.0)},
        {"b": _entry(4, 7.0)},
    )
    assert _site_entries(history, ["a", "b"], 4)["a"].iteration == 2
    assert _site_entries(history, ["a", "b"], 1)["a"].iteration == 1


def test_a_stopped_pages_best_prefers_meeting_the_floor_then_the_earliest() -> None:
    history = _history(
        {"a": _entry(1, 9.0, ["x"]), "b": _entry(1, 7.0)},
        {"a": _entry(2, 6.0, []), "b": _entry(2, 7.0)},
        {"a": _entry(3, 6.0, []), "b": _entry(3, 7.0)},
        {"b": _entry(4, 7.0)},
    )
    assert _site_entries(history, ["a", "b"], 4)["a"].iteration == 2


def test_a_page_with_a_result_at_the_iteration_keeps_it_even_when_an_earlier_one_was_better() -> None:
    history = _history({"a": _entry(1, 9.0), "b": _entry(1, 7.0)}, {"a": _entry(2, 5.0), "b": _entry(2, 7.0)})
    assert _site_entries(history, ["a", "b"], 2)["a"].iteration == 2


def test_a_stopped_pages_adopted_repair_is_carried_over_the_higher_scoring_entry_it_replaced() -> None:
    repaired = _Best(iteration=3, score=7.25, html="<html>3</html>", browser_source=None, repaired=True)
    history = _history(
        {"a": _entry(1, 7.625), "b": _entry(1, 7.0)},
        {"b": _entry(2, 7.0)},
        {"a": repaired, "b": _entry(3, 7.0)},
        {"b": _entry(4, 7.0)},
    )
    assert _site_entries(history, ["a", "b"], 4)["a"].iteration == 3
    assert _site_entries(history, ["a", "b"], 2)["a"].iteration == 1


def test_save_iteration_marks_the_entry_a_repair_adopted_over_the_best(tmp_path: Path) -> None:
    manager = OutputManager(tmp_path, "all")
    manager.save_iteration(iteration=1, slug="index", html="<html>stuck</html>", score=7.625)
    manager.save_iteration(iteration=2, slug="index", html="<html>repaired</html>", score=7.25, repairs=True)

    assert manager._history[2]["index"].repaired and not manager._history[1]["index"].repaired
    assert _site_entries(manager._history, ["index"], 3)["index"].iteration == 2
