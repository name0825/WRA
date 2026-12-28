import re

from wra.core.site_chrome import apply_site_chrome, extract_site_chrome

LEAD = """<html><head><style>:root{--c:#111;--bg:#fff}
.container{width:960px}
.site-header{background:var(--bg);padding:1rem}
.site-nav a{color:var(--c)}
.site-nav a.active{font-weight:700}
@media(min-width:768px){.site-header{padding:2rem}}
.site-footer{border-top:1px solid #ccc}
.card{padding:1rem}
</style></head><body>
<header class="site-header"><div class="container"><nav class="site-nav"><a href="index.html" class="active" aria-current="page">Home</a><a href="about.html">About</a></nav></div></header>
<main><div class="container card">Lead body</div></main>
<footer class="site-footer"><div class="container">Lead footer</div></footer>
<script>document.documentElement.classList.add('js')</script></body></html>"""

SIBLING = """<html><head><style>:root{--bg:#eee}
.container{width:800px}
.site-header{background:red}
@media(max-width:600px){.site-header{padding:0}}
.card{padding:2rem}
.site-footer{color:blue}
</style></head><body>
<header class="site-header"><nav class="site-nav"><a href="index.html">Home</a><a href="about.html" aria-current="page">About</a></nav></header>
<main><div class="container card">About body</div></main>
<footer class="site-footer"><p>Sibling footer</p></footer></body></html>"""


SCOPE = ":is([data-wra-chrome],[data-wra-chrome] *)"


def _always(html: str) -> bool:
    return True


def _part(html: str, tag: str) -> str:
    return re.search(rf"<{tag}\b.*?</{tag}>", html, re.DOTALL).group(0)


def _chrome_block(html: str) -> str:
    return re.search(r'<style data-wra-repair="chrome">(.*?)</style>', html, re.DOTALL).group(1)


def test_the_header_and_footer_markup_is_replaced_and_the_body_is_untouched() -> None:
    chrome = extract_site_chrome(LEAD)

    result, notes = apply_site_chrome(SIBLING, chrome, "about.html", _always)

    assert notes
    assert "<header data-wra-chrome " in result and "Lead footer" in result and "Sibling footer" not in result
    assert '<main><div class="container card">About body</div></main>' in result


def test_the_siblings_chrome_rules_go_and_the_leads_come_last_including_media_rules() -> None:
    chrome = extract_site_chrome(LEAD)

    result, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)

    assert ".site-header{background:red}" not in result and "max-width:600px" not in result and ".site-footer{color:blue}" not in result
    block = _chrome_block(result)
    assert SCOPE + ".site-header{background:var(--bg);padding:1rem}" in block
    assert "@media(min-width:768px){" + SCOPE + ".site-header{padding:2rem}}" in block
    assert SCOPE + ".site-footer{border-top:1px solid #ccc}" in block
    assert result.index('data-wra-repair="chrome"') > result.index(".card{padding:2rem}") and result.index('data-wra-repair="chrome"') < result.index("</body>")


def test_a_shared_container_rule_is_scoped_to_the_chrome_and_the_bodys_rule_stays() -> None:
    chrome = extract_site_chrome(LEAD)

    result, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)

    assert ".container{width:800px}" in result.split('data-wra-repair="chrome"')[0]
    assert ".card{padding:2rem}" in result
    assert SCOPE + ".container{width:960px}" in _chrome_block(result)


def test_aria_current_and_the_active_class_follow_the_page() -> None:
    chrome = extract_site_chrome(LEAD)

    about, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)
    home, _ = apply_site_chrome(SIBLING, chrome, "index.html", _always)

    header = _part(about, "header")
    assert '<a href="about.html" class="active" aria-current="page">About</a>' in header
    assert re.search(r'<a href="index.html"[^>]*>Home</a>', header).group(0) == '<a href="index.html">Home</a>'
    assert header.count("aria-current") == 1
    assert re.search(r'<a href="index.html"[^>]*aria-current="page"', _part(home, "header")) and _part(home, "header").count("aria-current") == 1


def test_contrast_markers_are_not_carried_over() -> None:
    lead = LEAD.replace("Lead footer", '<p data-wra-contrast="3" data-wra-tracking="1" data-wra-focus="1">Lead footer</p>')

    chrome = extract_site_chrome(lead)

    assert "data-wra-contrast" not in chrome.footer and "data-wra-tracking" not in chrome.footer and "data-wra-focus" not in chrome.footer
    assert "data-wra-contrast" not in apply_site_chrome(SIBLING, chrome, "about.html", _always)[0]


def test_a_footer_whose_mailto_would_vanish_is_skipped_while_the_header_still_swaps() -> None:
    sibling = SIBLING.replace("Sibling footer", '<a href="mailto:me@morirt.xyz">me@morirt.xyz</a>')

    result, notes = apply_site_chrome(sibling, extract_site_chrome(LEAD), "about.html", _always)

    assert "<header data-wra-chrome " in result and "mailto:me@morirt.xyz" in result and "Lead footer" not in result
    assert any("skipped the site footer" in note and "mailto:me@morirt.xyz" in note for note in notes)


def test_a_rejected_swap_leaves_the_html_identical() -> None:
    result, notes = apply_site_chrome(SIBLING, extract_site_chrome(LEAD), "about.html", lambda html: False)

    assert result == SIBLING
    assert len(notes) == 2 and all(note.startswith("skipped") for note in notes)


def test_a_lead_without_a_footer_swaps_only_the_header() -> None:
    lead = re.sub(r"<footer.*?</footer>", "", LEAD, flags=re.DOTALL)
    chrome = extract_site_chrome(lead)

    result, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)

    assert chrome.footer is None
    assert "<header data-wra-chrome " in result and "<footer class=\"site-footer\"><p>Sibling footer</p></footer>" in result
    assert ".site-footer{color:blue}" in result


def test_garbage_input_is_returned_unchanged() -> None:
    assert extract_site_chrome("not html at all") is None
    assert extract_site_chrome("<header><footer") is None
    chrome = extract_site_chrome(LEAD)
    for garbage in ("", "plain text", "<header class=x><div>", "<html><body><main>x</main></body></html>"):
        assert apply_site_chrome(garbage, chrome, "about.html", _always)[0] == garbage


def test_a_failing_acceptance_check_never_raises() -> None:
    def explode(html: str) -> bool:
        raise RuntimeError("boom")

    assert apply_site_chrome(SIBLING, extract_site_chrome(LEAD), "about.html", explode) == (SIBLING, [])


def test_a_second_application_changes_nothing_and_keeps_one_chrome_style_block() -> None:
    chrome = extract_site_chrome(LEAD)

    once, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)
    twice, _ = apply_site_chrome(once, chrome, "about.html", _always)

    assert twice == once and once.count('data-wra-repair="chrome"') == 1


def test_missing_variables_are_defined_and_existing_ones_are_left_alone() -> None:
    result, _ = apply_site_chrome(SIBLING, extract_site_chrome(LEAD), "about.html", _always)

    block = _chrome_block(result)
    assert "--c:#111;" in block and "--bg:" not in block


def test_selectors_that_only_look_like_chrome_are_not_deleted() -> None:
    sibling = SIBLING.replace(".card{padding:2rem}", ".card{padding:2rem}\nmain header{margin:0}\n.card footer{margin:1px}\nbody > header{margin:2px}\nheader,.card h2{margin:3px}")

    result, _ = apply_site_chrome(sibling, extract_site_chrome(LEAD), "about.html", _always)

    assert "main header{margin:0}" in result and ".card footer{margin:1px}" in result
    assert "body > header{margin:2px}" not in result
    assert ".card h2{margin:3px}" in result and "\nheader," not in result


def test_an_unguarded_script_for_the_old_headers_menu_still_finds_inert_stubs() -> None:
    sibling = SIBLING.replace('<nav class="site-nav">', '<button class="menu-toggle">m</button><nav id="site-menu" class="site-nav">').replace("</body>", "<script>document.querySelector('.menu-toggle').addEventListener('click',function(){document.getElementById('site-menu').classList.toggle('open')})</script></body>")

    result, notes = apply_site_chrome(sibling, extract_site_chrome(LEAD), "about.html", _always)

    assert '<button class="menu-toggle">' not in result and "Lead footer" in result and "<header data-wra-chrome " in result
    assert result.count("data-wra-chrome-stub") == 2
    assert '<span hidden aria-hidden="true" data-wra-chrome-stub class="menu-toggle"></span>' in result
    assert '<span hidden aria-hidden="true" data-wra-chrome-stub id="site-menu"></span>' in result
    assert result.index("data-wra-chrome-stub") < result.index("<script>")
    assert any("inert stub" in note for note in notes)
    assert apply_site_chrome(result, extract_site_chrome(LEAD), "about.html", _always)[0] == result


def test_a_stub_is_not_added_for_a_name_the_page_still_has_or_no_script_uses() -> None:
    sibling = SIBLING.replace('<nav class="site-nav">', '<button class="menu-toggle">m</button><nav class="site-nav">')

    result, _ = apply_site_chrome(sibling, extract_site_chrome(LEAD), "about.html", _always)

    assert "data-wra-chrome-stub" not in result


def test_the_leads_menu_script_comes_along_only_when_the_page_has_none_of_its_own() -> None:
    lead = LEAD.replace('<nav class="site-nav">', '<button id="menu-btn">m</button><nav class="site-nav">').replace("</body>", "<script>document.getElementById('menu-btn').onclick=function(){}</script></body>")
    chrome = extract_site_chrome(lead)

    plain, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)
    own = SIBLING.replace("</body>", "<script>var b=document.getElementById('menu-btn');if(b){b.onclick=function(){}}</script></body>")
    kept, _ = apply_site_chrome(own, chrome, "about.html", _always)

    assert plain.count("getElementById('menu-btn')") == 1 and "<script data-wra-chrome>" in plain
    assert kept.count("getElementById('menu-btn')") == 1 and "<script data-wra-chrome>" not in kept
    assert apply_site_chrome(plain, chrome, "about.html", _always)[0] == plain


def _specificity(selector: str) -> tuple[int, int, int]:
    selector = selector.replace(":is([data-wra-chrome],[data-wra-chrome] *)", "[x]")
    return (
        len(re.findall(r"#[\w-]+", selector)),
        len(re.findall(r"\.[\w-]+|\[[^\]]*\]|:(?!:)[\w-]+", selector)),
        len(re.findall(r"(?:^|[\s>+~])[a-z][\w-]*", selector)),
    )


def test_every_copied_rule_is_limited_to_the_chrome_including_the_chrome_root() -> None:
    lead = LEAD.replace('<a href="about.html">About</a>', '<a href="about.html" class="btn-primary">About</a>').replace(".card{padding:1rem}", ".card{padding:1rem}\n.btn-primary{background:red}")
    sibling = SIBLING.replace("<main>", '<main><a class="btn-primary" href="#">Go</a>').replace(".card{padding:2rem}", ".card{padding:2rem}\n.btn-primary{background:blue}")

    result, _ = apply_site_chrome(sibling, extract_site_chrome(lead), "about.html", _always)

    block = _chrome_block(result)
    assert SCOPE + ".btn-primary{background:red}" in block
    assert SCOPE + ".site-header{" in block
    assert re.search(r"(?<!\))\.btn-primary\{background:red\}", result) is None and ".btn-primary{background:blue}" in result
    assert re.search(r"(?<![\w)\]*])\.site-header\{", block) is None


def test_tag_only_rules_of_the_lead_chrome_are_copied_scoped_and_beat_the_siblings_own() -> None:
    lead = LEAD.replace('<nav class="site-nav">', '<nav class="site-nav"><ul>').replace("</nav>", "</ul></nav>").replace(".card{padding:1rem}", ".card{padding:1rem}\nnav ul{display:flex}\nnav a{color:red}\nmain p{margin:0}")
    sibling = SIBLING.replace(".card{padding:2rem}", ".card{padding:2rem}\nnav ul{list-style:disc}\nnav a{color:green}")

    result, _ = apply_site_chrome(sibling, extract_site_chrome(lead), "about.html", _always)

    block = _chrome_block(result)
    scoped = re.search(r"(nav ul[^{]*)\{display:flex\}", block).group(1)
    assert re.search(r"nav a[^{]*\{color:red\}", block) and "margin:0" not in block
    assert "nav ul{list-style:disc}" in result and "nav a{color:green}" in result
    assert _specificity(scoped) > _specificity("nav ul")
    assert _specificity(re.search(r"(nav a[^{]*)\{color:red\}", block).group(1)) > _specificity("nav a")


def test_a_fixed_lead_header_is_not_transplanted_but_the_footer_is() -> None:
    fixed = LEAD.replace(".site-header{background:var(--bg);padding:1rem}", ".site-header{background:var(--bg);position:fixed;top:0}")
    menu = LEAD.replace(".card{padding:1rem}", ".card{padding:1rem}\n@media(max-width:600px){.site-nav{position:fixed}}")

    chrome = extract_site_chrome(fixed)
    result, notes = apply_site_chrome(SIBLING, chrome, "about.html", _always)

    assert chrome.fixed_header and not extract_site_chrome(menu).fixed_header
    assert '<header class="site-header">' in result and "Lead footer" in result
    assert any("skipped the site header" in note and "position:fixed" in note for note in notes)


MENU_LEAD = LEAD.replace('<nav class="site-nav">', '<button id="toggle">m</button><nav class="site-nav">').replace("</body>", "<script>document.getElementById('toggle').addEventListener('click',function(){})</script></body>")


def test_a_bare_word_in_a_sibling_script_does_not_stop_the_leads_menu_script() -> None:
    sibling = SIBLING.replace("</body>", "<script>const toggle = 1; var s = toggle + 1;</script></body>")

    result, _ = apply_site_chrome(sibling, extract_site_chrome(MENU_LEAD), "about.html", _always)

    assert "<script data-wra-chrome>document.getElementById('toggle')" in result


def test_only_a_pure_chrome_script_of_the_lead_is_transplanted() -> None:
    mixed = MENU_LEAD.replace("<main>", '<main><h2 id="hero">h</h2>').replace("document.getElementById('toggle')", "document.getElementById('hero').title='x';document.getElementById('toggle')")
    complex_selector = MENU_LEAD.replace("document.getElementById('toggle')", "document.querySelector('.site-nav a')")

    for lead in (mixed, complex_selector):
        chrome = extract_site_chrome(lead)
        result, _ = apply_site_chrome(SIBLING, chrome, "about.html", _always)
        assert chrome.scripts == ()
        assert "<script data-wra-chrome>" not in result and "data-wra-chrome-stub" not in result
    assert len(extract_site_chrome(MENU_LEAD).scripts) == 1


def test_a_rule_that_styles_elements_outside_the_chrome_is_not_copied() -> None:
    lead = LEAD.replace(".card{padding:1rem}", ".card{padding:1rem}\n.site-header + main{margin-top:1rem}\n.site-header ~ p{color:red}\n.site-header .hero{color:blue}\n.site-header > main{x:y}\n.site-nav a:nth-child(2n+1){color:teal}")

    result, _ = apply_site_chrome(SIBLING, extract_site_chrome(lead), "about.html", _always)

    block = _chrome_block(result)
    for leaked in ("margin-top:1rem", "color:red", "color:blue", "x:y"):
        assert leaked not in block
    assert "color:teal" in block and ".site-nav a" in block


def test_a_header_is_fixed_by_a_class_an_inline_style_or_an_inner_wrapper_rule() -> None:
    tailwind = LEAD.replace('<header class="site-header">', '<header class="site-header fixed top-0">')
    inline_child = LEAD.replace('<div class="container"><nav', '<div class="container" style="top:0; position: fixed"><nav')
    wrapper = LEAD.replace('<header class="site-header"><div class="container">', '<header><div class="site-inner">').replace(".card{padding:1rem}", ".card{padding:1rem}\n.site-inner{position:fixed;top:0}").replace("<style>", '<style id="extra">', 1)
    deep = LEAD.replace('<div class="container"><nav class="site-nav">', '<div class="container"><div class="deep"><nav class="site-nav">').replace("</nav></div></header>", "</nav></div></div></header>").replace(".card{padding:1rem}", ".card{padding:1rem}\n.deep{position:fixed}")
    in_media = LEAD.replace(".card{padding:1rem}", ".card{padding:1rem}\n@media(max-width:600px){.site-header{position:fixed}}")

    assert extract_site_chrome(tailwind).fixed_header
    assert extract_site_chrome(inline_child).fixed_header
    assert extract_site_chrome(wrapper).fixed_header
    assert not extract_site_chrome(deep).fixed_header
    assert extract_site_chrome(in_media).fixed_header
    assert not extract_site_chrome(LEAD).fixed_header


def test_a_sibling_combinator_rule_is_copied_when_every_compound_is_a_chrome_token() -> None:
    lead = LEAD.replace('<nav class="site-nav">', '<input type="checkbox" class="nav-toggle"><nav class="site-nav nav-links">').replace(".card{padding:1rem}", ".card{padding:1rem}\n.nav-links{display:none}\n.nav-toggle:checked ~ .nav-links{display:flex}\n.nav-toggle + main{margin:0}")

    result, _ = apply_site_chrome(SIBLING, extract_site_chrome(lead), "about.html", _always)

    block = _chrome_block(result)
    assert SCOPE + ".nav-links{display:none}" in block
    assert SCOPE + ".nav-toggle:checked ~ " + SCOPE + ".nav-links{display:flex}" in block
    assert "margin:0" not in block


def test_a_script_with_a_computed_lookup_argument_is_not_a_pure_chrome_script() -> None:
    for call in ("document.getElementById(name)", "document.querySelector(`#toggle${n}`)", "document.querySelector('#toggle'+n)", "document.getElementById('toggle');document.querySelector(sel)"):
        lead = MENU_LEAD.replace("document.getElementById('toggle')", call)
        assert extract_site_chrome(lead).scripts == (), call
    assert len(extract_site_chrome(MENU_LEAD).scripts) == 1


def test_a_header_fixed_inside_a_media_query_or_by_a_responsive_tailwind_class_counts_as_fixed():
    from wra.core.site_chrome import _fixed_header

    header = '<header class="site-header"><a href="index.html">Home</a></header>'
    assert _fixed_header(header, ["@media (min-width:768px){.site-header{position:fixed;top:0}}"])
    assert _fixed_header('<header class="md:fixed top-0"><a href="index.html">Home</a></header>', [])
    assert not _fixed_header(header, ["@media (min-width:768px){.site-header{position:sticky}}"])


def test_a_sibling_combinator_rule_with_a_tag_compound_inside_the_chrome_is_copied():
    from wra.core.site_chrome import _inside_chrome

    assert _inside_chrome("#t:checked ~ nav ul", {"#t"}, set(), {"nav", "ul", "li", "a", "input"})
    assert not _inside_chrome("#t:checked ~ main", {"#t"}, set(), {"nav", "ul", "li", "a", "input"})


def test_placeholder_links_in_the_sibling_footer_do_not_block_the_footer_swap() -> None:
    sibling = SIBLING.replace("<p>Sibling footer</p>", '<p>Sibling footer</p><a href="mailto:">x</a><a href="mailto:contact@example.com">a</a><a href="https://github.com">g</a><a href="mailto:contact＠example.com">c</a>')
    lead = LEAD.replace("Lead footer", 'Lead footer <a href="mailto:hello@morirt.xyz">m</a><a href="https://github.com/morirt">g</a>')

    result, notes = apply_site_chrome(sibling, extract_site_chrome(lead), "about.html", _always)

    assert "Lead footer" in result and "https://github.com/morirt" in result and "Sibling footer" not in result
    assert any(note.startswith("applied the site") and "footer" in note for note in notes)


def test_a_real_link_the_lead_lacks_still_keeps_the_sibling_footer() -> None:
    sibling = SIBLING.replace("<p>Sibling footer</p>", '<p>Sibling footer</p><a href="https://github.com/someone/repo">r</a>')

    result, notes = apply_site_chrome(sibling, extract_site_chrome(LEAD), "about.html", _always)

    assert "Sibling footer" in result and "Lead footer" not in result
    assert any("skipped the site footer" in note and "https://github.com/someone/repo" in note for note in notes)


def test_placeholder_links_are_told_apart_from_real_ones() -> None:
    from wra.core.site_chrome import _placeholder

    for href in ("mailto:", "mailto:contact@example.com", "mailto:someone", "mailto:contact＠example.com", "tel:", "tel:call-us", "https://github.com", "https://www.linkedin.com/", "https://sub.example.net/x", "https://foo.invalid/"):
        assert _placeholder(href), href
    for href in ("https://morirt.xyz", "mailto:hello@morirt.xyz", "tel:010-1234-5678", "https://github.com/someone/repo", "https://github.com?tab=x", "https://example.company.com"):
        assert not _placeholder(href), href


MENU_TOGGLE_LEAD = LEAD.replace('<nav class="site-nav">', '<button class="menu-toggle" aria-controls="main-navigation" aria-expanded="false">m</button><nav id="main-navigation" class="site-nav main-nav">').replace(".card{padding:1rem}", ".card{padding:1rem}\n@media(max-width:639px){.main-nav{display:none}.main-nav.open{display:flex}}").replace("</body>", "<script>document.querySelector('.menu-toggle').addEventListener('click',function(){document.getElementById('main-navigation').classList.toggle('open');document.querySelector('.card').classList.add('fade-in')})</script></body>")
MENU_TOGGLE_SIBLING = SIBLING.replace('<nav class="site-nav">', '<button class="nav-toggle">n</button><nav class="site-nav">').replace("</body>", "<script>document.querySelector('.nav-toggle').onclick=function(){}</script></body>")
REPAIR_RE = re.compile(r'<script data-wra-chrome data-wra-repair="chrome">(.*?)</script>', re.DOTALL)


def test_a_lead_menu_keeps_its_open_rule_and_gets_one_repair_script_for_its_toggle() -> None:
    chrome = extract_site_chrome(MENU_TOGGLE_LEAD)

    result, _ = apply_site_chrome(MENU_TOGGLE_SIBLING, chrome, "about.html", _always)

    repairs = REPAIR_RE.findall(result)
    assert len(repairs) == 1 and '"open"' in repairs[0] and '"menu"' in repairs[0]
    assert ".main-nav.open" in _chrome_block(result)
    assert apply_site_chrome(result, chrome, "about.html", _always)[0] == result


def test_the_toggle_script_has_no_state_class_when_the_lead_css_has_no_open_rule() -> None:
    lead = MENU_TOGGLE_LEAD.replace(".main-nav.open{display:flex}", "")

    result, _ = apply_site_chrome(MENU_TOGGLE_SIBLING, extract_site_chrome(lead), "about.html", _always)

    repairs = REPAIR_RE.findall(result)
    assert len(repairs) == 1 and 'C="",T=[]' in repairs[0]


def test_a_pure_lead_script_that_wires_the_menu_toggle_suppresses_the_repair_script() -> None:
    lead = MENU_TOGGLE_LEAD.replace(";document.querySelector('.card').classList.add('fade-in')", "")

    result, _ = apply_site_chrome(MENU_TOGGLE_SIBLING, extract_site_chrome(lead), "about.html", _always)

    assert "<script data-wra-chrome>" in result and REPAIR_RE.search(result) is None


SCROLL_LEAD = MENU_TOGGLE_LEAD.replace(".card{padding:1rem}", ".card{padding:1rem}\n.site-header.scrolled{box-shadow:none}").replace("classList.toggle('open')", "classList.add('scrolled');document.getElementById('main-navigation').classList.toggle('open')")
LANG_LEAD = MENU_TOGGLE_LEAD.replace('<button class="menu-toggle"', '<button class="lang" aria-expanded="false">EN</button><button class="menu-toggle"')
NO_CONTROL_LEAD = LEAD.replace('<nav class="site-nav">', '<button class="lang" aria-expanded="false">EN</button><nav class="site-nav">')


def test_the_state_class_that_reaches_the_menu_beats_one_that_only_restyles_the_header() -> None:
    result, _ = apply_site_chrome(MENU_TOGGLE_SIBLING, extract_site_chrome(SCROLL_LEAD), "about.html", _always)

    repairs = REPAIR_RE.findall(result)
    assert len(repairs) == 1 and 'C="open",T=["menu"]' in repairs[0]
    assert ".site-header.scrolled" in _chrome_block(result)


def test_a_button_that_is_not_the_menu_toggle_is_not_wired() -> None:
    result, _ = apply_site_chrome(MENU_TOGGLE_SIBLING, extract_site_chrome(LANG_LEAD), "about.html", _always)

    repairs = REPAIR_RE.findall(result)
    assert len(repairs) == 1 and 'B="header[data-wra-chrome] [aria-controls=\\"main-navigation\\"]"' in repairs[0]


def test_a_header_with_no_menu_toggle_and_no_nav_target_gets_no_repair_script() -> None:
    result, _ = apply_site_chrome(SIBLING, extract_site_chrome(NO_CONTROL_LEAD), "about.html", _always)

    assert REPAIR_RE.search(result) is None


def test_mailto_placeholders_need_every_address_to_be_a_placeholder_and_a_to_query_is_real() -> None:
    from wra.core.site_chrome import _placeholder

    for href in ("mailto:a@example.com,b@example.org", "mailto:", "mailto:?subject=hi", "mailto:?to="):
        assert _placeholder(href), href
    for href in ("mailto:?to=hello@morirt.xyz", "mailto:hello@morirt.xyz,a@example.com", "mailto:a@example.com,hello@morirt.xyz", "https://[bad"):
        assert not _placeholder(href), href


ANCHOR_LEAD = LEAD.replace('<a href="about.html">About</a>', '<a href="about.html">About</a><a href="#skills">Skills</a><a href="#intro">Intro</a><a href="#top">Top</a><a href="#">Menu</a><a href="#!/x">Route</a>')
ANCHOR_SIBLING = SIBLING.replace('<main>', '<main id="intro">')


def test_a_lead_anchor_with_no_target_on_the_sibling_points_back_at_the_lead_page() -> None:
    from dataclasses import replace

    chrome = replace(extract_site_chrome(ANCHOR_LEAD), file="index.html")

    result, _ = apply_site_chrome(ANCHOR_SIBLING, chrome, "about.html", _always)
    header = _part(result, "header")

    assert 'href="index.html#skills"' in header
    assert 'href="#intro"' in header and 'href="#top"' in header and 'href="#"' in header and 'href="#!/x"' in header
    assert 'aria-current="page">About<' in header and header.count("aria-current") == 1

    lead_result, _ = apply_site_chrome(ANCHOR_LEAD, chrome, "index.html", _always)
    assert 'href="#skills"' in _part(lead_result, "header")


def test_anchors_are_left_alone_when_the_chrome_does_not_know_its_lead_file() -> None:
    result, _ = apply_site_chrome(ANCHOR_SIBLING, extract_site_chrome(ANCHOR_LEAD), "about.html", _always)

    assert 'href="#skills"' in _part(result, "header")


def test_hover_contrast_markers_of_the_lead_do_not_collide_with_the_siblings_own_rules() -> None:
    rule = '<style data-wra-repair="contrast">\n[data-wra-contrast-hover="1"][data-wra-contrast-hover]:hover{color:#ffffff !important}\n</style>'
    lead = LEAD.replace("Lead footer", '<div data-wra-contrast-scope="1"><a data-wra-contrast-hover="1" data-wra-contrast="2" href="about.html">Lead footer</a></div>')
    sibling = SIBLING.replace("About body", '<a data-wra-contrast-hover="1" href="about.html">About body</a>').replace("</body>", f"{rule}</body>")

    applied = apply_site_chrome(sibling, extract_site_chrome(lead), "about.html", _always)[0]

    assert "Lead footer" in _part(applied, "footer") and "data-wra-contrast" not in _part(applied, "footer")
    assert '<a data-wra-contrast-hover="1" href="about.html">About body</a>' in applied and rule in applied
