import pytest

import wra.generator.generator as generator_module
import wra.refiner.refiner as refiner_module

_BROWSER_REPAIRS = (
    "repair_low_contrast",
    "repair_trapped_fixed",
    "repair_oversized_header_logo",
    "repair_js_off_hidden",
    "repair_unknown_apply_utilities",
    "repair_edge_hugging_text",
    "repair_horizontal_overflow",
    "repair_wide_tables",
    "repair_protruding_skip_link",
    "repair_squeezed_text",
    "repair_overridden_root_theme",
    "repair_js_syntax",
    "repair_menu_position",
    "reapply_menu_toggle",
    "reapply_anchor_offset",
)


def _no_repair(html, *args, **kwargs):
    return html, []


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "browser_repairs: run the real Playwright repair passes inside generator/refiner",
    )


@pytest.fixture(autouse=True)
def _stub_browser_repairs(request, monkeypatch):
    if request.node.get_closest_marker("browser_repairs"):
        return
    for module in (generator_module, refiner_module):
        for name in _BROWSER_REPAIRS:
            monkeypatch.setattr(module, name, _no_repair)
