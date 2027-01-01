import pytest

from wra.generator.style_check import find_undefined_classes

_TAILWIND = '<script src="https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4.3.3/dist/index.global.js"></script>'
_FONT = '<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+KR" rel="stylesheet">'
_SEMANTIC = ("container", "project-card", "btn", "btn-primary", "hero-title", "date-badge", "award-item")


def _page(head: str, body: str) -> str:
    return f"<!DOCTYPE html><html><head><meta charset=\"UTF-8\">{head}</head><body>{body}</body></html>"


def _elements(names: tuple[str, ...]) -> str:
    return "".join(f'<div class="{name}" style="color:#111">x</div>' for name in names)


def test_page_with_classes_and_no_rules_is_reported_despite_inline_styles() -> None:
    findings = find_undefined_classes(_page(_FONT + _TAILWIND, _elements(_SEMANTIC)))

    assert len(findings) == 1
    assert "7 classes" in findings[0] and "award-item" in findings[0] and "project-card" not in findings[0] and "<style>" in findings[0]


def test_small_unrelated_style_block_does_not_hide_undefined_classes() -> None:
    head = _TAILWIND + "<style>:root{--a:#fff}body{margin:0}.skip-link{position:absolute}</style>"

    assert find_undefined_classes(_page(head, _elements(_SEMANTIC)))


def test_page_whose_classes_are_defined_passes() -> None:
    css = "".join(f".{name}{{padding:1rem}}" for name in _SEMANTIC)

    assert find_undefined_classes(_page(f"<style>{css}</style>", _elements(_SEMANTIC))) == []


def test_escaped_nested_and_media_selectors_define_classes() -> None:
    css = "@media (min-width:600px){.btn,.btn-primary{padding:0}} .hero-title{& .date-badge{margin:0}} .container{width:100%} .project-card{x:y}"
    commented = "/* .project-card .btn .btn-primary .hero-title .date-badge */ .container{width:100%}"

    assert find_undefined_classes(_page(f"<style>{css}</style>", _elements(_SEMANTIC[:6]))) == []
    assert find_undefined_classes(_page(f"<style>{commented}</style>", _elements(_SEMANTIC[:6])))


def test_utility_page_with_a_few_hook_classes_passes() -> None:
    utilities = ("flex", "gap-4", "p-6", "italic", "uppercase", "duration-300", "hover:bg-blue-500", "md:grid-cols-3", "size-4", "divide-y", "grow", "truncate")
    hooks = ("project-card", "btn", "hero-title", "date-badge", "award-item")

    assert find_undefined_classes(_page(_TAILWIND, _elements(utilities + hooks))) == []


def test_tailwind_component_layer_and_utility_directive_define_classes() -> None:
    style = '<style type="text/tailwindcss">@layer components{.project-card,.btn{@apply p-4}.btn-primary{@apply bg-blue-500}.hero-title{@apply text-xl}} @utility date-badge{padding:0}</style>'

    assert find_undefined_classes(_page(_TAILWIND + style, _elements(_SEMANTIC[1:]))) == []


def test_framework_stylesheet_link_skips_the_check() -> None:
    link = '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.8/dist/css/bootstrap.min.css">'

    assert find_undefined_classes(_page(link, _elements(_SEMANTIC))) == []


def test_script_and_svg_classes_and_state_hooks_are_ignored() -> None:
    body = '<svg class="icon-a icon-b icon-c"><path class="icon-d icon-e icon-f"/></svg><script>el.className = "x-a x-b x-c x-d x-e"</script>' + _elements(("active", "js-nav", "is-open"))

    assert find_undefined_classes(_page("", body)) == []


_UTILITIES = ("flex", "gap-4", "p-6", "py-20", "mb-4", "text-xl", "font-bold", "items-center", "w-full", "rounded-lg", "bg-white", "shadow-md")


def _bare(*names: str) -> str:
    return "".join(f'<div class="{name}">x</div>' for name in names)


def test_unstyled_layout_classes_are_reported_even_when_utilities_outnumber_them() -> None:
    body = _bare(" ".join(_UTILITIES), "btn", "btn btn-secondary", "grid-2", "grid-4", "section", "hero-visual")

    findings = find_undefined_classes(_page(_TAILWIND + "<style>*{margin:0}body{color:#111}</style>", body))

    assert len(findings) == 1
    assert "6 classes" in findings[0] and "grid-2" in findings[0]


def test_utility_styled_page_with_layout_hook_classes_passes() -> None:
    body = _bare(" ".join(_UTILITIES), "section py-20", "btn p-6", "product-grid", "hero-title", "date-badge", "award-item")

    assert find_undefined_classes(_page(_TAILWIND, body)) == []


def test_layout_classes_styled_by_element_or_attribute_selectors_pass() -> None:
    style = '<style>main article{padding:1rem}[class*="btn"]{padding:0}</style>'
    body = _bare(" ".join(_UTILITIES), "hero-title", "date-badge", "award-item") + '<article class="card">x</article><a class="btn btn-secondary">x</a>'

    assert find_undefined_classes(_page(_TAILWIND + style, body)) == []


def test_bare_section_wrappers_with_utility_children_pass() -> None:
    body = "".join(f'<section class="{name}"><div class="{" ".join(_UTILITIES)}">x</div></section>' for name in ("hero-section", "about-section", "work-section", "cta-container", "section"))

    assert find_undefined_classes(_page(_TAILWIND, body)) == []


@pytest.mark.parametrize("css", [".x div{color:red} a{color:inherit}", "div,p,a{margin:0}"])
def test_incidental_element_rules_do_not_exempt_layout_classes(css: str) -> None:
    body = _bare(" ".join(_UTILITIES), "btn", "btn btn-secondary", "grid-2", "grid-4", "section", "hero-visual")

    assert find_undefined_classes(_page(_TAILWIND + f"<style>{css}</style>", body))
