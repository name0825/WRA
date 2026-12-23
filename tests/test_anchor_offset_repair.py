import pytest

from wra.generator import anchor_offset_repair
from wra.generator.anchor_offset_repair import reapply_anchor_offset, repair_anchor_offset

pytest.importorskip("playwright.sync_api")

_PAGE = """<!DOCTYPE html><html><head><style>
body {{ margin: 0; }}
header {{ height: 64px; background: #fff; {header} }}
h2 {{ margin: 0; font-size: 24px; }}
section {{ height: 1200px; {section} }}
{extra}
</style></head><body>
<header><nav><a href="#">Top</a><a href="#a">A</a><a href="#b">B</a><a href="#none">C</a></nav></header>
<section id="a"><h2>Alpha</h2></section><section id="b"><h2>Beta</h2></section>
</body></html>"""

_STICKY = "position: sticky; top: 0;"


def _page(header=_STICKY, section="", extra=""):
    return _PAGE.format(header=header, section=section, extra=extra)


def test_covered_heading_is_cleared_of_the_sticky_header():
    repaired, repairs = repair_anchor_offset(_page())

    assert repairs
    assert "scroll-padding-top: 64px" in repaired
    assert repair_anchor_offset(repaired) == (repaired, [])
    assert reapply_anchor_offset(repaired)[0] == repaired


@pytest.mark.parametrize("html", [_page(header=""), _page(extra="html { scroll-padding-top: 80px; }")])
def test_page_without_the_defect_is_left_byte_identical(html):
    assert repair_anchor_offset(html) == (html, [])


@pytest.mark.parametrize(
    "html, offset",
    [
        (_page(extra=":root { scroll-padding-top: 20px; }"), 64),
        (_page(section="scroll-margin-top: 20px;"), 44),
    ],
)
def test_existing_offset_is_raised_only_by_what_is_missing(html, offset):
    repaired, repairs = repair_anchor_offset(html)

    assert repairs
    assert f"scroll-padding-top: {offset}px" in repaired


def test_reapply_drops_a_stale_rule():
    html = _page(header="")
    stale = html.replace("</head>", '<style data-wra-repair="anchor-offset">\nhtml { scroll-padding-top: 64px !important; }\n</style>\n</head>')

    assert reapply_anchor_offset(stale) == (html, [])


def test_reapply_keeps_a_right_rule_where_it_is():
    repaired, _ = repair_anchor_offset(_page())
    later = repaired.replace("</head>", "<style>p { margin: 0; }</style></head>")

    assert reapply_anchor_offset(later) == (later, [])


def test_a_repair_that_cannot_run_returns_the_input(monkeypatch):
    repaired, _ = repair_anchor_offset(_page())

    def fail(playwright):
        raise RuntimeError("no browser")

    monkeypatch.setattr(anchor_offset_repair, "launch_guarded", fail)

    assert repair_anchor_offset(_page()) == (_page(), [])
    assert reapply_anchor_offset(repaired) == (repaired, [])
