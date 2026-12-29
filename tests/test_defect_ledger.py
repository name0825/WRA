from wra.core.defects import defect_history, defect_history_block, defect_key, spec_diff, update_ledger

HERO = "Hero is too wide: `.hero-inner` has width:100% at 1280px"


def test_the_key_ignores_digits_and_keeps_the_selectors():
    assert defect_key("Overflow of 12px on `.hero-inner`") == defect_key("Overflow of 40px on `.hero-inner`")
    assert defect_key("Overflow of 12px on `.hero-inner`") != defect_key("Overflow of 12px on `.card`")


def test_the_ledger_marks_new_persisting_fixed_and_reintroduced():
    ledger = update_ledger({}, [HERO], 1)
    assert next(iter(ledger.values()))["status"] == "new"
    ledger = update_ledger(ledger, [HERO, "Broken anchor `#about`"], 2)
    assert sorted(entry["status"] for entry in ledger.values()) == ["new", "persisting"]
    ledger = update_ledger(ledger, [], 3)
    assert {entry["status"] for entry in ledger.values()} == {"fixed"}
    assert [item["status"] for item in defect_history(ledger, 3)] == ["fixed", "fixed"]
    assert defect_history(ledger, 4) == []
    ledger = update_ledger(ledger, [HERO], 4)
    assert next(entry for entry in ledger.values() if entry["finding"] == HERO)["status"] == "reintroduced"


def test_inspection_findings_are_tagged_and_kept_out_of_the_fixed_and_new_count():
    ledger = update_ledger({}, [HERO], 1, ["Caption overlaps the logo"])
    assert sorted(entry["source"] for entry in ledger.values()) == ["deterministic", "inspection"]
    ledger = update_ledger(ledger, [HERO], 2, ["The logo sits over the caption"])
    assert sorted(entry["status"] for entry in ledger.values()) == ["inspection", "persisting"]
    assert "inspection" in [item["status"] for item in defect_history(ledger, 2)]
    ledger = update_ledger(ledger, [HERO], 3)
    assert [entry["status"] for entry in ledger.values()] == ["persisting"]


def test_the_history_block_is_empty_without_history():
    assert defect_history_block([]) == ""
    assert HERO in defect_history_block([{"defect": HERO, "status": "new", "iterations": 1}])


def test_the_history_is_capped_by_default_and_uncapped_without_a_limit():
    findings = [f"Overflow on `.card-{chr(97 + i)}{chr(97 + j)}`" for i in range(5) for j in range(7)]
    ledger = update_ledger({}, findings, 1)
    assert len(defect_history(ledger, 1)) == 30
    assert len(defect_history(ledger, 1, limit=None)) == 35


def test_spec_diff_lists_only_the_changed_leaves():
    before = {"design": {"color": {"primary": "#111"}, "layout": "a"}, "sections": [1, 2]}
    after = {"design": {"color": {"primary": "#222"}, "layout": "a"}, "sections": [1, 2]}
    assert spec_diff(before, after) == {"design.color.primary": {"before": "#111", "after": "#222"}}
    assert spec_diff(before, before) == {}


def test_digits_inside_backticks_distinguish_findings_but_measurements_do_not():
    assert defect_key("undeclared at `--space-1`: used 2") != defect_key("undeclared at `--space-3`: used 2")
    assert defect_key("undeclared at `--space-1`: used 2") == defect_key("undeclared at `--space-1`: used 7")
