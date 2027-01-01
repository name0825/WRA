import pytest

from wra.core.models import FeatureModel
from wra.generator.bootstrap_js_repair import repair_bootstrap_js

from tests.test_refiner import ReplyClient, _evaluation, _refiner

CSS = "https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css"
JS = "https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/js/bootstrap.bundle.min.js"
TOGGLER = '<button class="navbar-toggler" data-bs-toggle="collapse" data-bs-target="#mainNav">m</button><div class="collapse" id="mainNav"><a href="#a">a</a></div>'


def _page(body=TOGGLER, head=f'<link rel="stylesheet" href="{CSS}">'):
    return f"<!DOCTYPE html><html><head><title>t</title>{head}</head><body>{body}</body></html>"


def test_missing_bundle_is_added_before_body_end_once():
    result, repairs = repair_bootstrap_js(_page())

    assert f'<script src="{JS}"></script>\n</body>' in result
    assert repairs
    assert repair_bootstrap_js(result) == (result, [])


@pytest.mark.parametrize("attribute", ['data-bs-dismiss="modal"', 'data-bs-ride="carousel"', 'data-bs-slide="next"'])
def test_other_data_api_attributes_need_the_bundle(attribute):
    assert repair_bootstrap_js(_page(f"<button {attribute}>x</button>"))[1]


def test_closing_the_menu_from_a_link_is_not_a_toggle():
    script = "<script>document.querySelectorAll('#mainNav a').forEach(a => a.onclick = () => document.getElementById('mainNav').classList.remove('show'))</script>"

    assert repair_bootstrap_js(_page(TOGGLER + script))[1]


def test_listening_for_bootstrap_events_is_not_a_toggle():
    script = "<script>document.getElementById('mainNav').addEventListener('show.bs.collapse', () => { document.getElementById('mainNav').style.display = 'block'; });</script>"

    assert repair_bootstrap_js(_page(TOGGLER + script))[1]


@pytest.mark.parametrize("html", [
    _page(head=""),
    _page(head='<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@4.6.2/dist/css/bootstrap.min.css">'),
    _page("<p>x</p>"),
    _page('<!-- <a data-bs-toggle="collapse"> --><template><a data-bs-toggle="collapse">a</a></template><script>const s = \'<a data-bs-toggle="collapse">\';</script>'),
    _page(TOGGLER + f'<script src="{JS}"></script>'),
    _page(TOGGLER + '<script src="/vendor/bootstrap.min.js"></script>'),
    _page(TOGGLER + '<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.8"></script>'),
    _page(TOGGLER + '<script type="module">import "https://esm.sh/bootstrap@5.3.8";</script>'),
    _page(TOGGLER + "<script>document.querySelector('.navbar-toggler').addEventListener('click', () => document.getElementById('mainNav').classList.toggle('show'))</script>"),
    _page(TOGGLER.replace("<button ", "<button onclick=\"document.getElementById('mainNav').classList.toggle('show')\" ")),
    _page(TOGGLER + "<script>const m = document.getElementById('mainNav'); b.onclick = () => { m.style.display = 'block'; };</script>"),
])
def test_page_left_unchanged(html):
    assert repair_bootstrap_js(html) == (html, [])


def test_refined_page_gets_the_bundle():
    refined = _refiner(ReplyClient(_page("<main><h1>A</h1></main>" + TOGGLER))).refine(FeatureModel(), _page("<main><h1>A</h1></main>"), _evaluation())

    assert JS in refined


@pytest.mark.parametrize("target", ["#mainNav", ".navbar-collapse"])
@pytest.mark.parametrize("target_first", [False, True])
def test_toggle_through_the_target_class_is_a_self_toggle(target, target_first):
    menu = '<div id="mainNav" class="collapse navbar-collapse"><a href="#a">a</a></div>'
    toggler = f'<button data-bs-toggle="collapse" data-bs-target="{target}">m</button>'
    script = '<script>document.querySelector("button").onclick = () => document.querySelector(".navbar-collapse").classList.toggle("show")</script>'
    html = _page((menu + toggler if target_first else toggler + menu) + script)

    assert repair_bootstrap_js(html) == (html, [])


def test_bundle_goes_before_the_first_script_using_the_bootstrap_api():
    script = '<script>const c = new bootstrap.Collapse(document.getElementById("mainNav"), {toggle: false});\nlink.onclick = () => c.toggle();</script>'

    result, repairs = repair_bootstrap_js(_page(TOGGLER + "<script>let a;</script>\n" + script))

    assert repairs
    assert f'<script>let a;</script>\n<script src="{JS}"></script>\n{script}' in result
    assert result.count(JS) == 1


def test_self_toggle_beside_an_unrelated_bootstrap_api_call_is_left_alone():
    script = """<script>document.querySelector("header button").addEventListener("click",()=>document.querySelector("#mainNav").classList.toggle("show"));
document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach(e=>new bootstrap.Tooltip(e));</script>"""
    html = _page(TOGGLER + script)

    assert repair_bootstrap_js(html) == (html, [])
