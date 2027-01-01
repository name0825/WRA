from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
import logging
import re
import shutil

from wra.browser.models import BrowserEvaluationResult
from wra.core.brief import BriefDirectives
from wra.core.defects import defect_history as ledger_history, spec_diff, update_ledger
from wra.core.models import EVALUATION_DIMENSIONS, ContentFreedom, FACTUAL_ACCURACY_RULE, FrameworkConfig, SOURCE_LANGUAGE_RULE, STRUCTURAL_DIMENSIONS, EvaluationResult, FeatureModel, content_freedom_policy, coverage_is_enforced
from wra.core.output import OutputManager, outranks
from wra.core.preparation import PreparedPage
from wra.core.site_chrome import SiteChrome, apply_site_chrome, extract_site_chrome
from wra.core.site_nav import ensure_site_navigation
from wra.core.publication import recover_publication
from wra.generator.generator import GeneratorContextError, _guarded
from wra.generator.anchor_offset_repair import reapply_anchor_offset
from wra.generator.focus_repair import repair_invisible_focus
from wra.generator.hangul_wrap import repair_small_hangul_tracking
from wra.generator.logo_insert import insert_missing_logo
from wra.generator.menu_position_repair import reapply_menu_position
from wra.generator.menu_toggle_repair import reapply_menu_toggle
from wra.generator.record_sync import sync_brief_records
from wra.generator.style_check import find_undefined_classes
from wra.designer.schema import DesignSpec
from wra.validator.adherence import DIRECTIVE_PREFIX, FRAMEWORK_THEME_PREFIX, ROLE_PREFIX, find_directive_deviations, find_token_role_deviations, find_unapplied_design_tokens
from wra.validator.anchors import find_broken_anchors
from wra.validator.brief_facts import MISSING_BRIEF_FACT_PREFIX, brief_fact_sections, find_dropped_brief_facts, find_invented_emails, find_invented_expansions, find_overstated_role, find_unstated_goal, locate_brief_facts
from wra.validator.browser_errors import find_browser_errors
from wra.validator.claims import find_unsupported_claims
from wra.validator.craft import find_refinable_craft_defects
from wra.validator.dates import DROPPED_DATE_PREFIX, find_dropped_dates
from wra.validator.quantities import find_dropped_questions, find_dropped_quantities
from wra.validator.names import find_dropped_identity_name, find_misnamed_people
from wra.validator.facts import find_missing_business_facts
from wra.validator.figures import find_invented_figures
from wra.validator.forms import find_invented_forms
from wra.validator.html import HTMLValidationResult, validate_html
from wra.validator.language import find_language_drift, output_language_rule
from wra.validator.link_targets import find_dead_links, find_mislabeled_links, find_nested_links
from wra.validator.regression import find_regressions, source_link_defects, undecidable_source_links
from wra.validator.syntax import find_syntax_defects
from wra.validator.tokens import extract_visible_text, find_corrupted_tokens
from wra.validator.visual import HOVER_CONTRAST_PREFIX, LOW_CONTRAST_PREFIX, MOBILE_MENU_PREFIX, browser_craft_metrics, find_clipped_text_defects, find_hidden_column_floor_defects, find_menu_floor_defects, find_narrow_overflow_floor_defects, find_refinable_browser_defects, find_stuck_reveal_defects, find_visual_defects
from wra.llm.model_selector import ModelSelector

logger = logging.getLogger(__name__)

LEAD_GATE_ATTEMPTS = 2
NOISE_DROP = 1.0
REPAIR_TOLERANCE = 0.5
REDESIGN_GAP = 2.0
GATE_FIX_ATTEMPTS = 2


@dataclass(frozen=True)
class IterationResult:
    slug: str
    iteration: int
    features: FeatureModel
    design_spec: DesignSpec
    html: str
    validation: HTMLValidationResult
    browser: BrowserEvaluationResult
    evaluation: EvaluationResult | None
    html_path: Path | None
    validation_path: Path | None
    final_path: Path
    visual_inspection_findings: list[str] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)
    floor_violations: list[str] = field(default_factory=list)
    visual_check_failed: bool = False
    findings: list[str] = field(default_factory=list)
    base_iteration: int | None = None
    base_regressions: list[str] | None = None


def _floor_violations(result) -> list[str]:
    return getattr(result, "floor_violations", None) or []


@dataclass
class _PageRun:
    """One page's standing in the shared iteration loop.

    `best` drives publishing, termination and patience. `base` is what the
    next revision starts from: the latest adopted attempt, so a result that
    did not improve on the best (or was a hard regression) never becomes the
    foundation of the iterations after it, and the page never drifts down.
    """

    page: PreparedPage
    last: IterationResult | None = None
    best: IterationResult | None = None
    peak: float | None = None
    base: IterationResult | None = None
    stalled: int = 0
    lock_turn: int = 0
    setback: dict | None = None
    hard_regression: str | None = None
    ledger: dict[str, dict] = field(default_factory=dict)
    done: bool = False
    design_system: dict | None = None
    chrome: SiteChrome | None = None
    chrome_menu_broken: bool = False
    results: dict[int, IterationResult] = field(default_factory=dict)
    shared_findings: list[str] = field(default_factory=list)
    site_brief_findings: list[str] = field(default_factory=list)
    lost_facts: list[dict] = field(default_factory=list)
    source_width_measured: bool = False

    @property
    def best_score(self) -> float | None:
        return self.best.evaluation.overall_score if self.best and self.best.evaluation else None

    def adopts(self, violations: int, regressions: Sequence[str]) -> bool:
        if not regressions:
            return True
        return self.best is not None and bool(_floor_violations(self.best)) and violations == 0

    def repairs_stuck_reveal(self, score: float | None, violations: int, browser: BrowserEvaluationResult | None) -> bool:
        if score is None or self.best is None or self.best.evaluation is None:
            return False
        if not find_stuck_reveal_defects(getattr(self.best, "browser", None)) or find_stuck_reveal_defects(browser):
            return False
        return score >= self.repair_floor() and violations <= len(_floor_violations(self.best))

    def repair_floor(self) -> float:
        best_score = self.best.evaluation.overall_score
        return (best_score if self.peak is None else max(self.peak, best_score)) - REPAIR_TOLERANCE

    def restores_source_links(self, html: str | None, score: float | None, violations: int, regressions: Sequence[str]) -> bool:
        if regressions or score is None or self.best is None or self.best.evaluation is None:
            return False
        best_html = getattr(self.best, "html", None)
        if best_html is None or html is None:
            return False
        before = source_link_defects(best_html, self.page.features)
        undecided = {"misplaced:" + key for key in undecidable_source_links(html, self.page.features)} & before
        if not source_link_defects(html, self.page.features) | undecided < before:
            return False
        return score >= self.repair_floor() and violations <= len(_floor_violations(self.best))

    def reintroduces_stuck_reveal(self, score: float | None, browser: BrowserEvaluationResult | None) -> bool:
        if score is None or self.best is None or self.best.evaluation is None:
            return False
        if find_stuck_reveal_defects(getattr(self.best, "browser", None)) or not find_stuck_reveal_defects(browser):
            return False
        return score <= self.best.evaluation.overall_score + REPAIR_TOLERANCE

    def hard_regression_of(self, result: IterationResult, regressions: Sequence[str]) -> str | None:
        """Why this result cannot be the base of the next revision, or None when it can."""
        publishable = not getattr(result, "visual_check_failed", False) and (getattr(result, "validation", None) is None or result.validation.valid)
        if not publishable:
            return "unpublishable"
        if result.evaluation is None:
            return "unscored"
        if self.base is None or self.base.evaluation is None:
            return None
        if regressions:
            return "regressions"
        if len(_floor_violations(result)) > len(_floor_violations(self.base)):
            return "floor_violations"
        if len(_floor_violations(result)) == len(_floor_violations(self.base)) and result.evaluation.overall_score < self.base.evaluation.overall_score - NOISE_DROP:
            return "score_drop"
        return None

    def record(self, result: IterationResult, regressions: Sequence[str] = (), base_regressions: Sequence[str] | None = None) -> bool:
        """Take the result as the new best if it improved on the best so far and lost nothing the best had; it becomes the base only when it improved and is not a hard regression."""
        self.last = result
        score = result.evaluation.overall_score if result.evaluation else None
        publishable = not getattr(result, "visual_check_failed", False) and (getattr(result, "validation", None) is None or result.validation.valid)
        if score is not None and publishable:
            self.results[result.iteration] = result
        violations = len(_floor_violations(result))
        best_violations = len(_floor_violations(self.best)) if self.best is not None else 0
        outranked = self.best is None or outranks(score, violations, self.best_score, best_violations)
        reveal_repaired = not outranked and self.repairs_stuck_reveal(score, violations, getattr(result, "browser", None))
        links_restored = not outranked and not reveal_repaired and self.restores_source_links(getattr(result, "html", None), score, violations, regressions)
        repaired = reveal_repaired or links_restored
        blocked = self.reintroduces_stuck_reveal(score, getattr(result, "browser", None))
        improved = publishable and not blocked and (outranked or repaired) and self.adopts(violations, regressions)
        if improved:
            if reveal_repaired:
                logger.info("Page '%s' iteration %d repairs stuck reveal content: adopted at %.2f vs best %.2f", self.page.slug, result.iteration, score, self.best_score)
            elif links_restored:
                logger.info("Page '%s' iteration %d restores source links the best lacked: adopted at %.2f vs best %.2f", self.page.slug, result.iteration, score, self.best_score)
            self.best = result
            if score is not None and (self.peak is None or score > self.peak):
                self.peak = score
            self.stalled = 0
        else:
            self.stalled += 1
        self.hard_regression = self.hard_regression_of(result, regressions if base_regressions is None else base_regressions)
        self.setback = _describe_setback(result, self.base, regressions, adopted=improved) if self.hard_regression or not improved else None
        if improved:
            self.base = result
            self.ledger = update_ledger(self.ledger, getattr(result, "findings", None) or [], result.iteration, getattr(result, "visual_inspection_findings", None))
        return improved


def _focus_dimensions(reason: str, evaluation: EvaluationResult) -> list[dict]:
    match = re.match(r"weakest dimension '(\w+)'", reason)
    if match is None or match.group(1) not in EVALUATION_DIMENSIONS:
        return []
    name = match.group(1)
    return [{"name": name, "score": getattr(evaluation, name).score}]


def _brief_fact_findings(page: PreparedPage, html: str) -> list[str]:
    return find_missing_business_facts(html, page.features) if page.is_entry and page.created else []


def _source_findings(check, page: PreparedPage) -> set[str]:
    rendered = _fact_source(page)
    return set(check(page.html)) | set(check(rendered) if rendered != page.html else [])


def _introduced_findings(check, page: PreparedPage, html: str) -> list[str]:
    inherited = _source_findings(check, page)
    return [finding for finding in check(html) if finding not in inherited]


def _link_target_findings(page: PreparedPage, html: str) -> list[str]:
    if not page.created:
        dead = [] if _source_findings(find_dead_links, page) else find_dead_links(html)
        return _introduced_findings(find_mislabeled_links, page, html) + dead + _introduced_findings(find_nested_links, page, html)
    findings = find_mislabeled_links(html, page.brief or page.site_brief)
    unstated = find_unstated_goal(html, page.brief or page.site_brief) if page.is_entry else []
    return findings + find_dead_links(html) + find_nested_links(html) + find_invented_emails(html, page.brief or page.site_brief) + find_overstated_role(html, page.brief or page.site_brief) + find_invented_expansions(html, page.brief or page.site_brief) + find_invented_figures(html, page.brief or page.site_brief) + unstated


def _dropped_date_findings(page: PreparedPage, html: str) -> list[str]:
    return [] if page.created else find_dropped_dates(html, _fact_source(page))


def _fact_source(page: PreparedPage) -> str:
    effective = getattr(page, "fact_source_html", None)
    return page.html if effective is None else effective


def _shared_fact_findings(pages: Sequence[PreparedPage], candidates: Mapping[str, str]) -> list[str]:
    groups: dict[str, tuple[str, FeatureModel, list[str]]] = {}
    for page in pages:
        for source_slug, source_html, features in page.shared_fact_sources:
            _, _, slugs = groups.setdefault(source_slug, (source_html, features, []))
            slugs.append(page.slug)
    findings = []
    for source_slug, (source_html, features, slugs) in groups.items():
        html = "\n".join(candidates[slug] for slug in slugs if slug in candidates)
        missing = find_dropped_dates(html, source_html) + find_dropped_quantities(html, source_html) + find_dropped_questions(html, source_html, reworded_ok=True)
        missing += find_dropped_identity_name(html, source_html, features)
        findings.extend(f"{source_slug}: {finding}" for finding in missing)
    return findings


def _site_brief_findings(pages: Sequence[PreparedPage], candidates: Mapping[str, str], freedom: ContentFreedom) -> list[str]:
    brief = pages[0].site_brief
    if coverage_is_enforced(freedom) or not brief:
        return []
    return find_dropped_brief_facts("\n".join(candidates.values()), brief, limit=_FLOOR_BRIEF_FACT_LIMIT)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def _assign_brief_facts(states: Sequence[_PageRun],findings: Sequence[str]) -> None:
    for state in states:
        state.site_brief_findings = []
    if not states or not findings:
        return
    entry = next((state for state in states if state.page.is_entry), states[0])
    for finding, section in zip(findings, brief_fact_sections(states[0].page.site_brief, list(findings))):
        owner, overlap = entry, 0
        for state in states:
            page = state.page
            words = _words(f"{page.slug} {page.features.metadata.title or ''} {page.content_focus} " + " ".join(heading.text for heading in page.features.content.headings))
            shared = len(_words(section) & words)
            if shared > overlap:
                owner, overlap = state, shared
        owner.site_brief_findings.append(finding)


def _dropped_quantity_findings(page: PreparedPage, html: str, freedom: ContentFreedom) -> list[str]:
    if page.created or not coverage_is_enforced(freedom):
        return []
    source = _fact_source(page)
    return find_dropped_quantities(html, source) + find_dropped_questions(html, source)


def _misnamed_person_findings(page: PreparedPage, html: str) -> list[str]:
    return [] if page.created else find_misnamed_people(html, _fact_source(page), page.features.model_dump_json())


def collect_content_findings(page: PreparedPage, html: str, freedom: ContentFreedom) -> list[str]:
    return find_corrupted_tokens(html, page.features, content_freedom=freedom) + find_unsupported_claims(html, page.features) + _dropped_date_findings(page, html) + _dropped_quantity_findings(page, html, freedom) + _misnamed_person_findings(page, html)


def collect_fact_loss_findings(page: PreparedPage, html: str, freedom: ContentFreedom) -> list[str]:
    """Source facts the page dropped where coverage is not enforced: a soft penalty and refiner feedback, never a cap."""
    if coverage_is_enforced(freedom):
        return []
    if page.created:
        return find_dropped_brief_facts(html, page.brief) if page.brief and page.is_entry else []
    source = _fact_source(page)
    return find_dropped_quantities(html, source) + find_dropped_questions(html, source, reworded_ok=True) + find_dropped_identity_name(html, source, page.features)


def _source_fact_loss_findings(page: PreparedPage, html: str, freedom: ContentFreedom) -> list[str]:
    return [] if page.created else collect_fact_loss_findings(page, html, freedom)


def _chrome_findings(page: PreparedPage, html: str, freedom: ContentFreedom) -> list[str]:
    return collect_content_findings(page, html, freedom) + _source_fact_loss_findings(page, html, freedom) + _brief_fact_findings(page, html)


def collect_missing_brief_facts(page: PreparedPage, html: str, freedom: ContentFreedom) -> list[dict]:
    """Brief dates, links and items the page dropped, each with the brief entry to restore it from."""
    if coverage_is_enforced(freedom) or not (page.created and page.brief and page.is_entry):
        return []
    return locate_brief_facts(page.brief, find_dropped_brief_facts(html, page.brief, limit=_MAX_MISSING_BRIEF_FACTS))


_DROPPED_DATE_RE = re.compile(rf"^{re.escape(DROPPED_DATE_PREFIX)}: '(?P<date>.+?)' is in the source")


def _restorable_dates(page: PreparedPage, html: str) -> dict[str, dict]:
    """Dropped source dates by finding, each with the source line to restore it from; mispaired dates are not here, they need moving, not adding."""
    findings = _dropped_date_findings(page, html)
    if not findings:
        return {}
    source_lines = extract_visible_text(_fact_source(page), separator="\n").splitlines()
    restorable = {}
    for finding in findings:
        match = _DROPPED_DATE_RE.match(finding)
        if match is None:
            continue
        date = match.group("date")
        line = next((line.strip() for line in source_lines if date in line), None)
        if line is not None:
            restorable[finding] = {"fact": date, "source_line": line[:240]}
    return dict(list(restorable.items())[:_MAX_MISSING_BRIEF_FACTS])


def _dropped_source_facts(page: PreparedPage, html: str) -> list[dict]:
    return list(_restorable_dates(page, html).values())


def _missing_facts_kwargs(page: PreparedPage, html: str, freedom: ContentFreedom) -> dict:
    facts = collect_missing_brief_facts(page, html, freedom)
    return {"missing_brief_facts": facts} if facts else {}


def _fact_key(fact: dict) -> tuple[str, str | None]:
    return fact["fact"], fact.get("section")


def _remember_lost_facts(state: _PageRun, html: str | None, freedom: ContentFreedom) -> None:
    """Keep the brief facts a rejected attempt dropped, so later generations are told about them even though the base still has them."""
    if html is None:
        return
    known = {_fact_key(fact) for fact in state.lost_facts}
    base_html = getattr(state.base, "html", None)
    if base_html is not None:
        known |= {_fact_key(fact) for fact in collect_missing_brief_facts(state.page, base_html, freedom)}
    for fact in collect_missing_brief_facts(state.page, html, freedom):
        if len(state.lost_facts) >= _MAX_MISSING_BRIEF_FACTS:
            break
        if _fact_key(fact) not in known:
            known.add(_fact_key(fact))
            state.lost_facts.append(fact)


def _generation_fact_kwargs(state: _PageRun, html: str, freedom: ContentFreedom) -> dict:
    kwargs = {**(_missing_facts_kwargs(state.page, html, freedom) or _site_facts_kwargs(state)), **_source_fact_kwargs(state.page, html, freedom)}
    missing = {_fact_key(fact) for fact in kwargs.get("missing_brief_facts", [])}
    at_risk = [fact for fact in state.lost_facts if _fact_key(fact) not in missing]
    return {**kwargs, "at_risk_facts": at_risk} if at_risk else kwargs


def _site_facts_kwargs(state: _PageRun) -> dict:
    facts = locate_brief_facts(state.page.site_brief, state.site_brief_findings)
    return {"missing_brief_facts": facts} if facts else {}


def _source_fact_kwargs(page: PreparedPage, html: str, freedom: ContentFreedom) -> dict:
    findings = _source_fact_loss_findings(page, html, freedom)[:_MAX_MISSING_BRIEF_FACTS]
    return {"source_fact_findings": findings} if findings else {}


def _locked_language(page: PreparedPage | None) -> str | None:
    return page.features.metadata.language if page is not None and page.created and page.features.metadata.language else None


def _language_kwargs(page: PreparedPage) -> dict:
    language = _locked_language(page)
    return {"language": language} if language else {}


def _directive_and_language_findings(page: PreparedPage, html: str) -> list[str]:
    findings: list[str] = []
    directives = page.directives
    if directives is not None:
        findings += find_directive_deviations(html, list(directives.palette.values()), list(directives.fonts.values()), directives.logo, directives.nav)
    if page.created:
        findings += find_language_drift(html, page.features.metadata.language)
    return findings


def _adherence_findings(page: PreparedPage, html: str, design_spec, frameworks: FrameworkConfig, design_system: dict | None = None, browser: BrowserEvaluationResult | None = None) -> list[str]:
    """Where the page ignores the design it was built from or the brief's own directives and language.

    `browser` adds the milder role-level deviations; the evaluator's call leaves it out so they cannot lower a score.
    """
    findings: list[str] = []
    if isinstance(design_spec, DesignSpec):
        if design_system:
            design_spec = _apply_site_design(design_spec, design_system)
        findings = find_unapplied_design_tokens(html, design_spec, frameworks)
        craft = getattr(browser, "craft", None)
        if craft is not None and not findings:
            brand = list(page.directives.palette.values()) if page.directives is not None else []
            findings = find_token_role_deviations(craft.token_roles, design_spec, brand)
    return findings + _directive_and_language_findings(page, html)


def _inherits_narrow_overflow(page: PreparedPage) -> bool:
    return page.source_narrow_width is not None and page.source_narrow_width - 320 > 8


def collect_floor_violations(page: PreparedPage, html: str, freedom: ContentFreedom, browser_result: BrowserEvaluationResult | None = None) -> list[str]:
    violations: list[str] = []
    if page.created and page.brief and page.is_entry and not coverage_is_enforced(freedom):
        violations += find_dropped_brief_facts(html, page.brief, limit=_FLOOR_BRIEF_FACT_LIMIT)
    if page.created:
        violations += _link_target_findings(page, html) + find_broken_anchors(html) + find_menu_floor_defects(browser_result) + find_undefined_classes(html) + find_clipped_text_defects(browser_result) + find_narrow_overflow_floor_defects(browser_result) + find_hidden_column_floor_defects(browser_result)
    else:
        violations += _link_target_findings(page, html) + _introduced_findings(find_broken_anchors, page, html) + find_menu_floor_defects(browser_result, report_missing_nav=False) + find_clipped_text_defects(browser_result) + ([] if _inherits_narrow_overflow(page) else find_narrow_overflow_floor_defects(browser_result)) + find_hidden_column_floor_defects(browser_result)
    return violations + _directive_and_language_findings(page, html)


_MAX_MISSING_BRIEF_FACTS = 40
_FLOOR_BRIEF_FACT_LIMIT = 1000
_PALETTE_ROLES = {"background": "background", "bg": "background", "surface": "surface", "text": "text", "muted": "muted_text", "muted_text": "muted_text", "primary": "primary", "accent": "accent"}
_FONT_ROLES = ("heading", "body")


_STRUCTURAL_AXES = (
    ("structure", "Explore structure: a different section composition and layout arrangement."),
    ("density", "Explore density: a different spatial rhythm, content packing and section pacing."),
    ("emphasis", "Explore emphasis: which content leads and how the focal hierarchy is built."),
)
_TOKEN_DEFECT_PREFIXES = (
    LOW_CONTRAST_PREFIX, HOVER_CONTRAST_PREFIX, FRAMEWORK_THEME_PREFIX, ROLE_PREFIX,
    f"{DIRECTIVE_PREFIX}: palette", f"{DIRECTIVE_PREFIX}: fonts", "malformed CSS colour",
)
_UNDECLARED_VAR_PREFIXES = ("[undeclared-css-var]", "undefined CSS custom")
_TOKEN_VAR_RE = re.compile(r"[`\"]--+(?![\w-]*(?:radius|width|gap|space|spacing))(?:colou?r|font|text|bg|background|accent|primary|secondary|surface|muted|brand|link|heading|body|fg|foreground|border)(?![a-z])", re.IGNORECASE)
_STRENGTH_CLAUSE_RE = re.compile(r"(?:Strong|강점):.*?(?=(?:Weak|약점):|$)", re.DOTALL | re.IGNORECASE)
_PASSING_COLOUR_RE = re.compile(r"beyond (?:the )?colou?r \w+", re.IGNORECASE)
_TOKEN_WORDS = r"colou?r|palette|font|typeface|illegib|unreadable|hard to read|difficult to read|색상|색감|색채|배색|글자색|배경색|강조색|컬러|팔레트|글꼴|서체|폰트|가독"
_TOKEN_WORDING_RE = re.compile(_TOKEN_WORDS + r"|contrast|typograph|legib|대비|타이포", re.IGNORECASE)
_HIERARCHY_WORDING_RE = re.compile(_TOKEN_WORDS + r"|(?:low|poor|insufficient|weak) (?:text )?contrast|contrast (?:is |are )?(?:too )?(?:low|poor|weak|insufficient)|contrast failures?|lacks? (?:\w+ )?contrast|contrast ratio|wcag|대비가? ?(?:낮|약|부족)|(?:generic|default|bland) typograph", re.IGNORECASE)


def _token_complaint(name: str | None, text: str) -> bool:
    """Whether the prose faults colour or type; praise is not searched, and in the composition dimensions bare `contrast` means hierarchy."""
    wording = _HIERARCHY_WORDING_RE if name in ("visual_hierarchy", "originality") else _TOKEN_WORDING_RE
    return bool(wording.search(_PASSING_COLOUR_RE.sub("", _STRENGTH_CLAUSE_RE.sub("", text))))


def _colour_or_type_defect(base: IterationResult, threshold: float) -> str | None:
    """Why the base's colours or type must stay open to change, or None when nothing on record faults them."""
    for finding in [*(getattr(base, "findings", None) or []), *(getattr(base, "floor_violations", None) or [])]:
        if (finding.startswith(_TOKEN_DEFECT_PREFIXES)
                or (finding.startswith(_UNDECLARED_VAR_PREFIXES) and _TOKEN_VAR_RE.search(finding))
                or (finding.startswith(MOBILE_MENU_PREFIX) and "same colour" in finding)):
            return f"open defect: {finding[:120]}"
    viewports = getattr(getattr(base, "browser", None), "viewports", None) or []
    if any(viewport.contrast_failures or viewport.hover_contrast_failures for viewport in viewports):
        return "the base page has contrast failures"
    for finding in getattr(base, "visual_inspection_findings", None) or []:
        if _token_complaint(None, finding):
            return f"inspector wording: {finding[:120]}"
    for name in EVALUATION_DIMENSIONS:
        dimension = getattr(base.evaluation, name)
        if dimension.score <= min(7.0, threshold) and _token_complaint(name, dimension.feedback):
            return f"feedback on low-scoring '{name}' mentions colour or type"
    return None


def _apply_user_design(design_spec: DesignSpec, directives: BriefDirectives) -> DesignSpec:
    """The brief's palette and fonts are not the designer's to change, so they overwrite whatever it chose."""
    colors = {_PALETTE_ROLES[key]: value for key, value in directives.palette.items() if key in _PALETTE_ROLES}
    fonts = {key: value for key, value in directives.fonts.items() if key in _FONT_ROLES}
    design = design_spec.design
    update = {}
    if colors:
        update["color_system"] = design.color_system.model_copy(update=colors)
    if fonts:
        update["typography"] = design.typography.model_copy(update=fonts)
    return design_spec.model_copy(update={"design": design.model_copy(update=update)}) if update else design_spec


def _apply_site_design(design_spec: DesignSpec, system: dict) -> DesignSpec:
    values = design_spec.model_dump()
    values["design"].update({key: system[key] for key in ("color_system", "typography", "framework", "motion")})
    values["responsive"]["breakpoints"] = system["breakpoints"]
    return DesignSpec.model_validate(values)


def _invented_form_findings(page: PreparedPage, html: str) -> list[str]:
    return [] if page.created else find_invented_forms(html, page.features)


def _describe_setback(rejected: IterationResult, best: IterationResult | None, regressions: Sequence[str] = (), adopted: bool = False) -> dict:
    """What the discarded attempt got wrong, for the next attempt to avoid."""
    if getattr(rejected, "visual_check_failed", False):
        return {
            "iteration": rejected.iteration,
            "score": None,
            "best_score": round(best.evaluation.overall_score, 2) if best and best.evaluation else None,
            "visual_check_failed": True,
            "instruction": (
                "An attempt from this same starting point could not be visually inspected and was discarded without a "
                "score; you are revising the better page again, not that one."
            ),
        }
    note: dict = {
        "iteration": rejected.iteration,
        "score": round(rejected.evaluation.overall_score, 2) if rejected.evaluation else None,
        "best_score": round(best.evaluation.overall_score, 2) if best and best.evaluation else None,
        "instruction": (
            "An attempt from this same starting point scored lower and was discarded; you are revising the better "
            "page again, not that one. Keep what the better page does well and address the weaknesses below without "
            "repeating the regression."
        ),
    }
    if regressions:
        note["regressions"] = list(regressions)
        if note["score"] is not None and note["best_score"] is not None and note["score"] >= note["best_score"]:
            note["instruction"] = (
                "An attempt from this same starting point lost something the better page had and was discarded, "
                "whatever it scored; you are revising the better page again, not that one. Keep what the better page "
                "does well and do not repeat the losses listed under regressions."
            )
    floor_violations = _floor_violations(rejected)
    if floor_violations:
        note["floor_violations"] = list(floor_violations[:10])
        if note["score"] is not None and note["best_score"] is not None and note["score"] >= note["best_score"]:
            note["instruction"] = (
                "An attempt from this same starting point failed the acceptance floor and was discarded, whatever it "
                "scored; you are revising the better page again, not that one. Keep what the better page does well and "
                "do not repeat the failures listed under floor_violations."
            )
    if adopted:
        note["instruction"] = (
            "This page was adopted as the new best, but it lost the items listed under regressions; restore them "
            "while keeping its other changes."
            if regressions else
            "This page was adopted as the new best, but it was flagged below; fix that while keeping its other changes."
        )
    if rejected.evaluation is None:
        note["regressed"] = ["the attempt produced no valid HTML to score"]
        return note
    if best is None or best.evaluation is None:
        return note
    regressed = []
    for dimension in EVALUATION_DIMENSIONS:
        was = getattr(best.evaluation, dimension).score
        now = getattr(rejected.evaluation, dimension).score
        if now < was:
            regressed.append(f"{dimension}: {was:.0f} -> {now:.0f}")
    if regressed:
        note["regressed"] = regressed
    if rejected.evaluation.summary:
        note["rejected_summary"] = rejected.evaluation.summary
    return note


class IterationEngine:
    """Execute generation, validation, browser evaluation, scoring, and revision."""

    def __init__(self, config, designer, generator, evaluator, browser_evaluator=None, refiner=None, visual_inspector=None):
        self._config = config
        self._designer = designer
        self._generator = generator
        self._evaluator = evaluator
        self._browser_evaluator = browser_evaluator
        self._refiner = refiner
        self._visual_inspector = visual_inspector
        self.failed_pages: dict[str, str] = {}

    def run_pages(self, pages: list[PreparedPage], iteration: int = 1) -> list[IterationResult]:
        """Redesign every page in lockstep: one iteration across all of them at a time.

        Every page reaches iteration 1 before any page reaches iteration 2.
        Running one page to completion first would strand the rest behind a loop
        that, with termination disabled, never ends.
        """
        self.failed_pages = {}
        site_context = self._build_site_context(pages) if self._config.input.mode == "site" else None
        run_dir = pages[0].run_root
        output_manager = OutputManager(run_dir, self._config.pipeline.output.save_mode, self._config.input.asset_directory)
        if any(page.shared_fact_sources or page.site_brief for page in pages):
            output_manager.shared_source_validator = lambda candidates: _shared_fact_findings(pages, candidates) + _site_brief_findings(pages, candidates, self._config.content.freedom)
        browser_tmp = run_dir / ".browser_tmp"
        states = [self._start_page(page) for page in pages]
        output_manager.register_pages([page.slug for page in pages])
        try:
            try:
                self._iterate(states, iteration, site_context, output_manager, browser_tmp)
            except KeyboardInterrupt:
                try:
                    self._finalize_pages(states, output_manager, interrupted=True)
                except Exception:
                    logger.exception("Finalizing the pages completed before the interrupt failed")
                raise
            # Finalizing reads the best iteration's browser artifacts, so it has
            # to happen before the temporary directory holding them is removed.
            return self._finalize_pages(states, output_manager)
        finally:
            recover_publication(run_dir)
            if browser_tmp.exists():
                shutil.rmtree(browser_tmp, ignore_errors=True)

    def _iterate(self, states, iteration, site_context, output_manager, browser_tmp) -> None:
        failure: Exception | None = None
        try:
            while True:
                pending = [state for state in states if not state.done]
                if not pending:
                    logger.info("All %d page(s) finished after iteration %d", len(states), iteration - 1)
                    break
                models = self._select_models()
                ready_to_stop = set()
                logger.info("Iteration %d started: pages=%d models: designer=%s generator=%s evaluator=%s", iteration, len(pending), models["designer"].name, models["generator"].name, models["evaluator"].name)
                for index, state in enumerate(pending, start=1):
                    lead = states[0]
                    if state is not lead and lead.best is None and not lead.done and lead.stalled < LEAD_GATE_ATTEMPTS and iteration < self._config.pipeline.max_iterations:
                        continue
                    logger.info("Iteration %d, page %d/%d: slug=%s", iteration, index, len(pending), state.page.slug)
                    design_system = self._design_system(states, state)
                    state.chrome = states[0].chrome
                    try:
                        result = self._run_one_iteration(state, iteration, site_context, output_manager, browser_tmp, models, design_system)
                    except Exception as exc:
                        logger.exception("Page '%s' failed at iteration %d; stopping this page and continuing with the others", state.page.slug, iteration)
                        failure = failure or exc
                        self.failed_pages[state.page.slug] = str(exc) or type(exc).__name__
                        output_manager.record_failure(state.page.slug, self.failed_pages[state.page.slug])
                        state.done = True
                        continue
                    regressions = getattr(result, "regressions", [])
                    if state.record(result, regressions, getattr(result, "base_regressions", None)):
                        state.lost_facts.clear()
                        logger.info("Page '%s' improved at iteration %d: best=%s", state.page.slug, iteration, f"{state.best_score:.2f}" if state.best_score is not None else "n/a")
                    else:
                        _remember_lost_facts(state, getattr(result, "html", None), self._config.content.freedom)
                        logger.info("Page '%s' did not improve at iteration %d (%s vs best %s%s); %s", state.page.slug, iteration,
                                    "visual check failed" if getattr(result, "visual_check_failed", False) else f"{result.evaluation.overall_score:.2f}" if result.evaluation else "invalid", f"{state.best_score:.2f}" if state.best_score is not None else "n/a",
                                    f", {len(regressions)} regression(s)" if regressions else "",
                                    f"hard regression ({state.hard_regression}): the base stays iteration {state.base.iteration if state.base else 'none'}" if state.hard_regression else f"the base stays iteration {state.base.iteration if state.base else 'none'}")
                    if self._should_terminate(iteration, state):
                        ready_to_stop.add(state.page.slug)
                output_manager.complete_iteration(iteration)
                shared_findings = output_manager.shared_findings(iteration)
                if any(state.page.site_brief for state in pending):
                    _assign_brief_facts([state for state in pending if not state.done], [finding for finding in shared_findings if finding.startswith(MISSING_BRIEF_FACT_PREFIX)])
                for state in pending:
                    scope = {slug for slug, _, _ in state.page.shared_fact_sources}
                    state.shared_findings = [finding for finding in shared_findings if finding.partition(": ")[0] in scope]
                    if state.page.slug in ready_to_stop and (not (state.shared_findings or state.site_brief_findings) or iteration >= self._config.pipeline.max_iterations):
                        state.done = True
                iteration += 1
            if failure is not None and all(state.last is None for state in states):
                raise failure
        except KeyboardInterrupt:
            logger.warning("Pipeline interrupted by user")
            raise
        except Exception:
            logger.exception("Pipeline failed")
            try:
                output_manager.mark_finished(errored=True)
            except Exception:
                logger.exception("Recording the failed run in result.json failed")
            raise

    @staticmethod
    def _regressions(state: _PageRun, iteration: int, html: str, browser: BrowserEvaluationResult | None, evaluation: EvaluationResult | None, freedom: ContentFreedom, anchor: IterationResult | None = None, label: str = "best") -> list[str]:
        anchor = state.best if anchor is None else anchor
        if anchor is None or anchor.evaluation is None or evaluation is None:
            return []
        regressions = find_regressions(anchor.html, getattr(anchor, "browser", None), html, browser, state.page.features, check_brief_facts=state.page.is_entry and state.page.created,
                                       check_source_items=not state.page.created, allow_rewording=freedom in ("ultra", "madmax"))
        if regressions:
            logger.warning("Page '%s' iteration %d regressed against the %s: %s", state.page.slug, iteration, label, regressions)
        return regressions

    def _common_findings(self, page: PreparedPage, html: str, design_spec: DesignSpec, browser: BrowserEvaluationResult, design_system: dict | None, link_findings: list[str]) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
        freedom = self._config.content.freedom
        craft = find_refinable_craft_defects(html, page.features)
        syntax = find_syntax_defects(html)
        if any(finding.startswith("[undeclared-css-var]") for finding in craft):
            syntax = [finding for finding in syntax if not finding.startswith("undefined CSS custom")]
        return (
            collect_content_findings(page, html, freedom),
            _source_fact_loss_findings(page, html, freedom),
            find_broken_anchors(html) + link_findings + find_browser_errors(browser) + syntax + _brief_fact_findings(page, html) + _invented_form_findings(page, html)
            + craft + find_refinable_browser_defects(browser, report_missing_nav=page.created),
            find_visual_defects(html, page.features, browser),
            _adherence_findings(page, html, design_spec, self._config.frameworks, design_system, browser),
        )

    def _findings(self, page: PreparedPage, html: str, design_spec: DesignSpec, browser: BrowserEvaluationResult, design_system: dict | None = None) -> list[str]:
        link_findings = _link_target_findings(page, html)
        if link_findings:
            logger.warning("Page '%s' has link destination defects: %s", page.slug, link_findings)
        content, fact_loss, ux, visual, adherence = self._common_findings(page, html, design_spec, browser, design_system, link_findings)
        return content + fact_loss + ux + visual + adherence

    def _start_page(self, page: PreparedPage) -> _PageRun:
        data_dir = Path(page.data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Page queued: page=%s data=%s", page.relative, data_dir)
        features_path = data_dir / "features.json"
        if not features_path.exists():
            features_path.write_text(page.features.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Feature Model ready: path=%s", features_path)
        return _PageRun(page=page)

    def _finalize_pages(self, states: list[_PageRun], output_manager: OutputManager, interrupted: bool = False) -> list[IterationResult]:
        results = []
        if len(states) > 1 and output_manager.site_iteration is None:
            if output_manager.iteration_completed:
                logger.warning("No completed iteration has every page scored; publishing each page's own best iteration instead of one site iteration")
            else:
                logger.warning("The run stopped before any iteration completed; publishing each page's own best iteration instead of one site iteration")
        if output_manager.site_iteration is not None:
            site_misses = [finding for finding in output_manager.shared_findings(output_manager.site_iteration) if finding.startswith(MISSING_BRIEF_FACT_PREFIX)]
            if site_misses:
                logger.warning("floor not met: site iteration=%d brief facts missing from every page=%d: %s", output_manager.site_iteration, len(site_misses), site_misses[:5])
        for state in states:
            if state.last is None:
                logger.warning("Page '%s' produced no result to finalize", state.page.slug)
                continue
            site_page_iteration = output_manager.page_iteration(state.page.slug) if output_manager.site_iteration is not None else None
            chosen = state.results.get(site_page_iteration) or state.best
            if chosen is None or not chosen.validation.valid:
                if state.page.slug not in self.failed_pages:
                    message = "No candidate passed visual inspection" if state.last.visual_check_failed else "No candidate passed HTML validation"
                    self.failed_pages[state.page.slug] = message
                    output_manager.record_failure(state.page.slug, message)
                continue
            violations = _floor_violations(chosen)
            repaired = False
            if violations:
                logger.warning("floor not met: page=%s iteration=%d violations=%d: %s", chosen.slug, chosen.iteration, len(violations), violations[:5])
                synced = self._repair_unmet_floor(state, chosen, output_manager)
                repaired = synced is not chosen
                chosen = synced
            output_manager.record_kept(chosen.slug, {"iteration": chosen.iteration, "score": chosen.evaluation.overall_score if chosen.evaluation else None, "floor_violations": len(_floor_violations(chosen)), "reason": self._kept_reason(state, chosen, repaired, site_page_iteration is not None)})
            results.append(self._finalize(chosen, output_manager))
        output_manager.mark_finished(interrupted)
        return results

    @staticmethod
    def _kept_reason(state: _PageRun, chosen: IterationResult, repaired: bool, from_site: bool) -> str:
        violations = len(_floor_violations(chosen))
        if from_site:
            reason = "taken from the site iteration with the fewest floor violations"
            return f"{reason}; record sync repaired the floor" if repaired else reason
        if repaired:
            return "record sync repaired the floor"
        recorded = list(state.results.values())
        if violations:
            if violations <= min((len(_floor_violations(result)) for result in recorded), default=violations):
                return "fewest floor violations; none met the floor"
            return "floor not met; an iteration with fewer violations was not adopted"
        scores = [result.evaluation.overall_score for result in recorded if result.evaluation]
        if chosen.evaluation and scores and chosen.evaluation.overall_score >= max(scores):
            return "highest score with no floor violations"
        return "no floor violations; a higher-scoring iteration had violations or was rejected"

    def _repair_unmet_floor(self, state: _PageRun, result: IterationResult, output_manager: OutputManager) -> IterationResult:
        page = state.page
        if not (page.created and page.is_entry and page.features.records):
            return result
        freedom = self._config.content.freedom
        html, repairs = sync_brief_records(result.html, page.features.records, freedom)
        if not repairs:
            return result
        validation = validate_html(html, page.features, content_freedom=freedom)
        violations = collect_floor_violations(page, html, freedom, result.browser)
        if not validation.valid or len(violations) >= len(_floor_violations(result)):
            logger.warning("Brief record sync did not meet the floor: page=%s valid=%s violations=%d -> %d", page.slug, validation.valid, len(_floor_violations(result)), len(violations))
            return result
        logger.info("Brief record sync repaired the floor: page=%s repairs=%d violations=%d -> %d", page.slug, len(repairs), len(_floor_violations(result)), len(violations))
        output_manager.replace_best_html(page.slug, html, violations)
        return replace(result, html=html, validation=validation, floor_violations=violations)

    @staticmethod
    def _build_site_context(pages: list[PreparedPage]) -> dict:
        """The sibling pages each page is designed to sit beside."""
        return {
            "pages": [
                {
                    "file": f"{page.slug}.html",
                    "title": page.features.metadata.title or page.slug,
                    "entry": page.is_entry,
                    **({"carries": page.content_focus} if page.content_focus else {}),
                }
                for page in pages
            ],
            "instruction": "These pages form one site. Keep navigation, header, footer, and visual language consistent across them, and link between them using the listed file names.",
        }

    def _refine_base(self, state: _PageRun, previous_result: IterationResult, output_manager: OutputManager, refiner_model, history: list[dict], design_system: dict | None = None) -> str:
        features = state.page.features
        restorable_dates = _restorable_dates(state.page, previous_result.html)
        dropped_facts = list(restorable_dates.values())
        content, fact_loss, ux, visual, adherence = self._common_findings(state.page, previous_result.html, previous_result.design_spec, previous_result.browser, design_system, _link_target_findings(state.page, previous_result.html))
        return self._refiner.refine(features, previous_result.html, previous_result.evaluation, design_spec=previous_result.design_spec, content_findings=[finding for finding in content if finding not in restorable_dates] + fact_loss,ux_findings=list(state.shared_findings) + ux, visual_findings=visual + previous_result.visual_inspection_findings + adherence, model=refiner_model.name, think=refiner_model.think, timeout=refiner_model.timeout, asset_root=output_manager.run_dir, regressions=(state.setback or {}).get("regressions"), **({"missing_brief_facts": dropped_facts} if dropped_facts else _missing_facts_kwargs(state.page, previous_result.html, self._config.content.freedom) or _site_facts_kwargs(state)), **_language_kwargs(state.page), **({"defect_history": history} if history else {}))

    def _refine_or_keep(self, state: _PageRun, previous_result: IterationResult, output_manager: OutputManager, refiner_model, history: list[dict], design_system: dict | None = None) -> tuple[str, bool]:
        """Refine the base page in place of a no-op edit; a refinement that fails keeps the base page as it is."""
        logger.info("Current task: refining the base page instead of a no-op edit (score=%.2f)", previous_result.evaluation.overall_score)
        try:
            return self._refine_base(state, previous_result, output_manager, refiner_model, history, design_system), False
        except Exception as exc:
            logger.warning("Refinement of an unchanged edit failed, keeping the base page: %s", exc)
            return previous_result.html, True

    def _run_one_iteration(self, state: _PageRun, iteration: int, site_context: dict | None, output_manager: OutputManager, browser_tmp: Path, models: dict | None = None, design_system: dict | None = None) -> IterationResult:
        features = state.page.features
        slug = state.page.slug
        previous_result = state.base
        models = models or self._select_models()
        designer_model, generator_model, evaluator_model = models["designer"], models["generator"], models["evaluator"]
        refiner_model = models["refiner"]

        route, reason = self._choose_route(state)
        history = ledger_history(state.ledger, previous_result.iteration) if previous_result is not None else []
        logger.info("Page '%s' iteration %d route=%s: %s", slug, iteration, route, reason)

        focus = _focus_dimensions(reason, previous_result.evaluation) if route == "edit" else []

        def constraints_for(kind: str) -> dict:
            lock = {}
            if kind == "redesign" and self._config.pipeline.revision.lock_tokens and previous_result is not None:
                lock = {"base_spec": previous_result.design_spec, "colour_defect": _colour_or_type_defect(previous_result, self._config.pipeline.evaluation_threshold), "lock_turn": state.lock_turn}
            constraints = self._build_design_constraints(iteration, site_context, state.page, design_system, state.setback, route=kind, defect_history=history, **lock)
            if constraints.get("variation_policy", {}).get("lock_tokens"):
                state.lock_turn += 1
            if state.shared_findings:
                constraints["missing_shared_facts"] = state.shared_findings
            if kind == "edit" and focus:
                constraints["focus_dimensions"] = focus
            logger.debug("Design constraints: %s", constraints)
            return constraints

        generation_rules = self._build_generation_rules(state.page)
        if state.shared_findings:
            generation_rules.append("Restore the shared-source facts that belong on this page: " + "; ".join(state.shared_findings))
        html = None
        refine_failed = False
        fallback = None
        spec_changes = None
        used_roles = {"designer", "generator"}
        design_spec = previous_result.design_spec if previous_result is not None else None
        refine_no_op_edits = route == "edit" and self._config.pipeline.revision.mode == "auto" and self._refiner is not None

        if route == "refine":
            used_roles = {"refiner"}
            logger.info("Current task: refining the base page (score=%.2f)", previous_result.evaluation.overall_score)
            try:
                html = self._refine_base(state, previous_result, output_manager, refiner_model, history, design_system)
            except Exception as exc:
                # A refinement that will not come out valid is not worth an
                # iteration; fall through and rebuild the page properly.
                logger.warning("Refinement failed, falling back to a full redesign: %s", exc)
                html = None
                refine_failed = True
                fallback = "refine_failed"
                route = "redesign"
                used_roles = {"designer", "generator"}

        if html is None:
            while True:
                design_constraints = constraints_for(route)
                if route == "initial":
                    logger.info("Current task: design planning")
                    design_spec = self._designer.plan(features, design_constraints=design_constraints, model=designer_model.name, think=designer_model.think, timeout=designer_model.timeout, allow_forms=state.page.created)
                else:
                    logger.info("Current task: design revision (%s) based on score=%.2f", route, previous_result.evaluation.overall_score)
                    design_spec = self._designer.revise(features=features, previous_design_spec=previous_result.design_spec, previous_html=previous_result.html, evaluation=previous_result.evaluation, design_constraints=design_constraints, model=designer_model.name, think=designer_model.think, timeout=designer_model.timeout, allow_forms=state.page.created)
                    policy = design_constraints.get("variation_policy", {})
                    if policy.get("lock_tokens"):
                        changed = spec_diff({key: policy[key] for key in ("color_system", "typography")}, {key: getattr(design_spec.design, key).model_dump() for key in ("color_system", "typography")})
                        logger.info("Locked tokens the designer changed anyway: %s", ", ".join(changed) or "none")

                if state.page.directives is not None:
                    design_spec = _apply_user_design(design_spec, state.page.directives)
                if design_system is not None:
                    design_spec = _apply_site_design(design_spec, design_system)
                logger.info("Current task: HTML generation")
                edit_kwargs = {}
                if route == "edit":
                    spec_changes = spec_diff(previous_result.design_spec, design_spec)
                    if refine_no_op_edits and not spec_changes:
                        logger.info("The design revision changed nothing: refining the base page instead of generating")
                        html, refine_failed = self._refine_or_keep(state, previous_result, output_manager, refiner_model, history, design_system)
                        route, fallback = "refine", "empty_spec_changes"
                        design_spec = previous_result.design_spec
                        used_roles = {"designer", "refiner"}
                        break
                    edit_kwargs = {"previous_html": previous_result.html, "spec_changes": spec_changes}
                if route != "initial" and history:
                    edit_kwargs["defect_history"] = history
                try:
                    html = self._generator.generate(features, design_spec, generation_rules=generation_rules, model=generator_model.name, think=generator_model.think, timeout=generator_model.timeout, asset_root=output_manager.run_dir, preserve_facts=iteration > 1, **(_generation_fact_kwargs(state, previous_result.html, self._config.content.freedom) if previous_result is not None else {}), **edit_kwargs)
                    break
                except GeneratorContextError as exc:
                    if route != "edit":
                        raise
                    logger.warning("Edit prompt exceeds the context budget, falling back to a full redesign: %s", exc)
                    route = "redesign"
                    fallback = "context_overflow"
                    spec_changes = None
            if route == "edit" and refine_no_op_edits and html == previous_result.html:
                logger.info("The edit returned the base page unchanged: refining it instead")
                html, refine_failed = self._refine_or_keep(state, previous_result, output_manager, refiner_model, history, design_system)
                route, fallback = "refine", "edit_unchanged"
                design_spec = previous_result.design_spec
                used_roles = {"designer", "generator", "refiner"}
        if state.chrome and not state.chrome_menu_broken:
            freedom = self._config.content.freedom
            lead_page = bool(state.chrome.file) and state.chrome.file.lower() == f"{slug}.html".lower()
            baseline = set(_chrome_findings(state.page, html, freedom)) | (set(find_broken_anchors(html)) if lead_page else set())
            html, chrome_repairs = apply_site_chrome(html, state.chrome, f"{slug}.html", lambda candidate: set(_chrome_findings(state.page, candidate, freedom)) | (set(find_broken_anchors(candidate)) if lead_page else set()) <= baseline)
            if chrome_repairs:
                logger.info("Applied the lead page's site chrome: page=%s %s", slug, chrome_repairs)
            if any(note.startswith("applied the site header") for note in chrome_repairs):
                html, menu_repairs = _guarded(reapply_menu_position, html, asset_root=output_manager.run_dir)
                if menu_repairs:
                    logger.info("Repaired mobile menu position: %s", menu_repairs)
                html, menu_toggle_repairs = _guarded(reapply_menu_toggle, html, asset_root=output_manager.run_dir)
                if menu_toggle_repairs:
                    logger.info("Repaired mobile menu toggle: %s", menu_toggle_repairs)
                html, anchor_offset_repairs = _guarded(reapply_anchor_offset, html, asset_root=output_manager.run_dir)
                if anchor_offset_repairs:
                    logger.info("Repaired anchor offset: %s", anchor_offset_repairs)
            if any(note.startswith("applied the site ") for note in chrome_repairs):
                html, tracking_repairs = _guarded(repair_small_hangul_tracking, html, asset_root=output_manager.run_dir)
                if tracking_repairs:
                    logger.info("Repaired Hangul tracking: %s", tracking_repairs)
                html, focus_repairs = _guarded(repair_invisible_focus, html, asset_root=output_manager.run_dir)
                if focus_repairs:
                    logger.info("Repaired invisible focus: %s", focus_repairs)
        brief_logo = state.page.directives.logo if state.page.directives is not None else None
        if brief_logo:
            html, logo_repairs = insert_missing_logo(html, brief_logo, (features.business.company_name if features.business else None) or features.metadata.title or "")
            if logo_repairs:
                logger.info("Repaired missing brief logo: %s", logo_repairs)
        html, nav_repairs = ensure_site_navigation(html, state.page.site_pages, slug)
        if nav_repairs:
            logger.info("Repaired missing site navigation: page=%s %s", slug, nav_repairs)
        reused = previous_result is not None and route != "initial" and previous_result.evaluation is not None and html == previous_result.html
        logger.info("Current task: HTML validation")
        validation = previous_result.validation if reused else validate_html(html, features, content_freedom=self._config.content.freedom)
        browser_result = BrowserEvaluationResult(enabled=False)
        evaluation = None
        evaluation_error = None
        inspection_findings: list[str] = []
        visual_check_failed = False
        if reused:
            logger.info("Iteration %d of page '%s' ended on the base page unchanged: reusing the base's validation and evaluation", iteration, slug)
            browser_result = previous_result.browser
            evaluation = previous_result.evaluation
            inspection_findings = list(previous_result.visual_inspection_findings)
            visual_check_failed = getattr(previous_result, "visual_check_failed", False)
            design_spec = previous_result.design_spec
        elif validation.valid:
            if self._browser_evaluator is not None and self._config.browser.enabled:
                logger.info("Current task: browser evaluation")
                browser_result = self._browser_evaluator.evaluate(html=html, output_dir=browser_tmp / slug, iteration=iteration, asset_root=output_manager.run_dir)
                logger.info("Craft browser metrics: %s", browser_craft_metrics(browser_result))
                if not state.page.created and not state.source_width_measured and find_narrow_overflow_floor_defects(browser_result):
                    state.source_width_measured = True
                    state.page = replace(state.page, source_narrow_width=self._browser_evaluator.measure_narrow_width(state.page.html, asset_root=output_manager.run_dir))
            try:
                if self._visual_inspector is not None and self._browser_evaluator is not None and self._config.browser.enabled:
                    logger.info("Current task: visual inspection")
                    inspection_findings = self._visual_inspector.inspect(browser_result, html, model=evaluator_model.name, think=evaluator_model.think, timeout=evaluator_model.timeout)
                    visual_check_failed = self._visual_inspector.last_check_failed
                logger.info("Current task: LLM evaluation")
                introduced_overflow = bool(find_narrow_overflow_floor_defects(browser_result)) and not _inherits_narrow_overflow(state.page)
                scoring_browser = browser_result if state.page.created or introduced_overflow or browser_result is None else browser_result.model_copy(update={"narrow_scroll_width": None, "narrow_overflow_elements": []})
                evaluation = self._evaluator.evaluate(features, design_spec, html, browser_result=scoring_browser, content_findings=collect_content_findings(state.page, html, self._config.content.freedom),ux_findings=find_broken_anchors(html) + find_browser_errors(browser_result) + find_syntax_defects(html) + _brief_fact_findings(state.page, html) + _invented_form_findings(state.page, html), visual_findings=find_visual_defects(html, features, scoring_browser) + inspection_findings + _adherence_findings(state.page, html, design_spec, self._config.frameworks, design_system), model=evaluator_model.name, think=evaluator_model.think, timeout=evaluator_model.timeout, fact_loss_findings=collect_fact_loss_findings(state.page, html, self._config.content.freedom), visual_check_failed=visual_check_failed)
            except Exception as exc:
                logger.exception("Evaluation failed for iteration %d, page '%s'", iteration, slug)
                evaluation_error = exc
        else:
            logger.warning("Skipping browser/evaluation because HTML validation failed")

        logger.info("Current task: saving iteration %d for page '%s'", iteration, slug)
        regressions = self._regressions(state, iteration, html, browser_result, evaluation, self._config.content.freedom)
        if state.base is None:
            base_regressions = []
        elif state.base is state.best:
            base_regressions = regressions
        else:
            base_regressions = self._regressions(state, iteration, html, browser_result, evaluation, self._config.content.freedom, anchor=state.base, label="base")
        findings = self._findings(state.page, html, design_spec, browser_result, design_system) if evaluation is not None else []
        ledger_after = ledger_history(update_ledger(state.ledger, findings, iteration, inspection_findings), iteration, limit=None) if evaluation is not None else None
        floor_violations = collect_floor_violations(state.page, html, self._config.content.freedom, browser_result)
        saved_score = evaluation.overall_score if evaluation and not visual_check_failed else None
        blocked = state.reintroduces_stuck_reveal(saved_score, browser_result)
        saved = output_manager.save_iteration(iteration=iteration, slug=slug, html=html, design_spec=design_spec, validation=validation, evaluation=evaluation, browser=browser_result, score=saved_score, repairs=state.repairs_stuck_reveal(saved_score, len(floor_violations), browser_result) or (not blocked and state.restores_source_links(html, saved_score, len(floor_violations), regressions)), blocked=blocked, path=route, refine_failed=refine_failed, adoptable=state.adopts(len(floor_violations), regressions), floor_violations=floor_violations, base_iteration=previous_result.iteration if previous_result is not None else None, reason=reason, hard_regression=state.hard_regression, fallback=fallback, feedback={"defect_history": history, "setback": state.setback, "spec_changes": spec_changes, "ledger_after": ledger_after} if route != "initial" else {"ledger_after": ledger_after})
        for role, source in (("designer", self._designer), ("generator", self._generator), ("refiner", self._refiner)):
            prompt = getattr(source, "last_prompt", None)
            if role in used_roles and isinstance(prompt, str):
                output_manager.save_prompt(iteration, slug, role, prompt)
        logger.info("Iteration %d completed for page '%s': validation=%s score=%s", iteration, slug, validation.valid, f"{evaluation.overall_score:.2f}" if evaluation else "n/a")
        if evaluation_error is not None:
            # The page was saved above; re-raise so an evaluator failure still
            # surfaces instead of silently looping unscored pages forever.
            raise evaluation_error
        return IterationResult(slug=slug, iteration=iteration, features=features, design_spec=design_spec, html=html, validation=validation, browser=browser_result, evaluation=evaluation, html_path=saved.html_path, validation_path=saved.validation_path, final_path=output_manager.run_dir / f"{slug}.html", visual_inspection_findings=inspection_findings, regressions=regressions, floor_violations=floor_violations, visual_check_failed=visual_check_failed, findings=findings, base_iteration=previous_result.iteration if previous_result is not None else None, base_regressions=base_regressions)

    def _select_models(self) -> dict:
        """One model choice per iteration.

        Selecting per page would let two pages of the same iteration be designed
        and generated by different models, which is a large part of why they
        came out looking unrelated.
        """
        return {
            "designer": ModelSelector.select(self._config.models.designer, "designer"),
            "generator": ModelSelector.select(self._config.models.generator, "generator"),
            # Refinement edits a finished page and is where a weak model quietly
            # damages the source text, so it gets its own, stronger pool.
            "refiner": ModelSelector.select(self._config.models.refiner or self._config.models.generator, "refiner"),
            "evaluator": ModelSelector.select(self._config.models.evaluator, "evaluator"),
        }

    @staticmethod
    def _design_system(states: list[_PageRun], current: _PageRun) -> dict | None:
        """The design system every other page of the site must adopt.

        The entry page leads: it is designed first, and the colours, type,
        framework, and motion its siblings first inherit stay fixed for the whole
        site, the entry page included. Left to themselves, sibling pages each
        invent their own and the site reads as several sites; and a sibling that
        finishes early keeps whatever it inherited.
        """
        lead = states[0]
        if len(states) < 2:
            return None
        if lead.design_system is not None:
            return lead.design_system
        if lead is current:
            return None
        # The entry page publishes its *best* attempt, not its latest one. A
        # sibling that follows `last` after the lead has just regressed locks
        # onto a design system the finished site never shows.
        source = lead.best
        if source is None:
            return None
        spec = source.design_spec
        if spec is None:
            return None
        lead.chrome = extract_site_chrome(source.html)
        if lead.chrome is not None:
            lead.chrome = replace(lead.chrome, file=f"{lead.page.slug}.html")
        lead.chrome_menu_broken = bool(find_menu_floor_defects(getattr(source, "browser", None)))
        lead.design_system = {
            "source_page": f"{lead.page.slug}.html",
            "color_system": spec.design.color_system.model_dump(),
            "typography": spec.design.typography.model_dump(),
            "framework": spec.design.framework.model_dump(),
            "motion": spec.design.motion.model_dump(),
            "breakpoints": [breakpoint.model_dump() for breakpoint in spec.responsive.breakpoints],
            "instruction": (
                "These values are already fixed for this site by the page named in source_page. "
                "Copy them into your DesignSpec exactly as given. Compose the layout and sections freely, "
                "but do not introduce a different palette, type family, framework, motion level, or breakpoint set."
            ),
        }
        return lead.design_system

    def _choose_route(self, state: _PageRun) -> tuple[str, str]:
        """How this iteration revises the base page: initial, refine, edit or redesign, and why.

        A fixed mode always takes its own route. In auto mode a poor first page or
        stalled iterations call for a redesign, and so does a hard regression
        unless the page was created from a brief and its base meets the floor: that
        base is revised locally, since a redesign risks the facts it holds. A page whose good score is only held down by the content gate over
        confirmed dropped source facts is refined first, for up to
        `redesign_after_stalls` (else GATE_FIX_ATTEMPTS) stalled iterations.
        Otherwise the page is refined when its worst dimension is one a local edit can
        reach, or edited through the designer and generator when it is not.
        """
        base = state.base
        if base is None or base.evaluation is None:
            return "initial", "no scored base page"
        revision = self._config.pipeline.revision
        if revision.mode != "auto":
            return revision.mode, f"fixed mode {revision.mode}"
        if state.shared_findings:
            return "redesign", "shared-source facts are missing"
        if state.hard_regression and (not state.page.created or _floor_violations(base)):
            return "redesign", f"hard regression ({state.hard_regression})"
        if self._refiner is not None and state.stalled < (revision.redesign_after_stalls or GATE_FIX_ATTEMPTS) and (gated := self._gate_fix_reason(state)):
            return "refine", gated
        first = state.results[min(state.results)] if state.results else None
        floor = self._config.pipeline.evaluation_threshold - REDESIGN_GAP
        if first is not None and base is first and first.evaluation.overall_score < floor:
            return "redesign", f"first page scored {first.evaluation.overall_score:.2f}, below {floor:.2f}"
        if revision.redesign_after_stalls and state.stalled >= revision.redesign_after_stalls:
            return "redesign", f"stalled {state.stalled} time(s)"
        if self._refiner is not None:
            if state.stalled == 0 and find_stuck_reveal_defects(base.browser):
                return "refine", "content stuck invisible: a reveal-script fix"
            worst = min(EVALUATION_DIMENSIONS, key=lambda name: getattr(base.evaluation, name).score)
            if worst not in STRUCTURAL_DIMENSIONS:
                return "refine", f"weakest dimension '{worst}' is reachable by a local edit"
            return "edit", f"weakest dimension '{worst}' is structural"
        return "edit", "no refiner configured"

    def _gate_fix_reason(self, state: _PageRun) -> str | None:
        evaluation = state.base.evaluation
        if state.page.created or not evaluation.content_gated or evaluation.pre_gate_score < self._config.pipeline.evaluation_threshold - REDESIGN_GAP:
            return None
        findings = collect_content_findings(state.page, state.base.html, self._config.content.freedom)
        if not findings:
            return None
        return f"content gate held {evaluation.pre_gate_score:.2f} down to {evaluation.overall_score:.2f} for {len(findings)} dropped/altered source fact(s): local fix"

    def _build_design_constraints(self, iteration: int, site_context: dict | None = None, page: PreparedPage | None = None, design_system: dict | None = None, setback: dict | None = None, route: str = "initial", defect_history: list[dict] | None = None, base_spec: DesignSpec | None = None, colour_defect: str | None = None, lock_turn: int = 0) -> dict:
        mode = self._config.design.mode
        constraints = {"mode": mode}
        if setback:
            constraints["rejected_attempt"] = setback
        if defect_history:
            constraints["defect_history"] = defect_history
        if site_context:
            constraints["site"] = site_context
        if design_system:
            constraints["design_system"] = design_system
        if page is not None and page.content_focus:
            # This page was cut from a restructured site, so its Feature Model
            # may carry material that belongs to a sibling page.
            constraints["page_scope"] = {
                "file": f"{page.slug}.html",
                "carries": page.content_focus,
                "instruction": "The Feature Model may hold material belonging to sibling pages. Build this page around what it carries and leave the rest to them.",
            }
        if page is not None and page.created:
            constraints["page_origin"] = {"kind": "brief", "instruction": "This page is built from a client brief; an honest `mailto:` form is allowed."}
        if page is not None and page.features.records:
            constraints["brief_records"] = {
                "sections": [{"id": section.id, "heading": section.heading, "records": len(section.records)} for section in page.features.records],
                "instruction": (
                    "Plan a home on the page for every section listed in the Feature Model `records`; several may share one section. Never drop a record. "
                    "These are the only content sections: add no other (a hero, navigation, footer and contact built from listed content are fine); "
                    "invent no job title, role, tagline, philosophy or strengths."
                ),
            }
        language = _locked_language(page)
        if language:
            constraints["output_language"] = output_language_rule(language)
        if page is not None and page.directives is not None:
            directives = page.directives
            constraints["user_design"] = {
                "palette": directives.palette,
                "typography": directives.fonts,
                "logo": directives.logo,
                "layout": directives.layout,
                "must": directives.must,
                "avoid": directives.avoid,
                "instruction": "Fixed by the client's brief even in auto mode: copy palette into color_system and fonts into typography exactly; keep the logo in the header; layout, must and avoid are binding.",
            }
        if mode != "auto":
            constraints["available_presets"] = self._config.design.presets
        exploration_axes = (
            "Explore composition and information hierarchy; avoid defaulting to a conventional business landing-page structure.",
            "Explore typography, density, and spatial rhythm; allow a substantially different reading flow when content supports it.",
            "Explore color relationships, surfaces, contrast, and visual texture; do not assume a dark corporate palette.",
            "Explore interaction and motion as appropriate; consider different interaction models without sacrificing clarity or accessibility.",
        )
        if route in ("initial", "redesign"):
            constraints["variation_policy"] = {"type": "soft_guidance", "instruction": exploration_axes[(iteration - 1) % len(exploration_axes)], "do_not_force": True}
        if route == "redesign" and self._config.pipeline.revision.lock_tokens:
            if not isinstance(base_spec, DesignSpec):
                logger.info("Token lock not applied: no base DesignSpec")
            elif colour_defect:
                logger.info("Token lock not applied: %s", colour_defect)
            else:
                axis, instruction = _STRUCTURAL_AXES[lock_turn % len(_STRUCTURAL_AXES)]
                constraints["variation_policy"] = {"type": "token_locked", "lock_tokens": True, "color_system": base_spec.design.color_system.model_dump(), "typography": base_spec.design.typography.model_dump(), "axis": axis, "instruction": instruction}
                logger.info("Token lock applied: axis=%s", axis)
        freedom = self._config.content.freedom
        policy = content_freedom_policy(freedom)
        constraints["content_freedom"] = {"level": freedom, "instruction": policy["planning"], "coverage_required": coverage_is_enforced(freedom), "factual_accuracy": FACTUAL_ACCURACY_RULE, "source_language": SOURCE_LANGUAGE_RULE}
        return constraints

    def _build_generation_rules(self, page: PreparedPage | None = None) -> list[str]:
        freedom = self._config.content.freedom
        rules = [
            f"Content freedom `{freedom}`: {content_freedom_policy(freedom)['authoring']}",
            f"Factual accuracy: {FACTUAL_ACCURACY_RULE}",
            f"Source language: {SOURCE_LANGUAGE_RULE}",
        ]
        language = _locked_language(page)
        if language:
            rules.append(output_language_rule(language))
        if page is not None and page.directives is not None and page.directives.logo:
            rules.append(f"Use the logo asset `{page.directives.logo}` in the header via <img>.")
        if page is not None and page.site_pages:
            listing = "; ".join(f"{site_page.file} ({site_page.title}{', entry' if site_page.is_entry else ''})" for site_page in page.site_pages)
            rules.append(f"Site pages: {listing}. This page is {page.slug}.html. The primary navigation must link to every listed page by its exact file name, mark this page with aria-current=\"page\", and never link to any other page file.")
        return rules

    def _finalize(self, result, output_manager):
        logger.info("Finalizing page '%s' from iteration %d", result.slug, result.iteration)
        final_path = output_manager.finalize(result.slug, fallback_html=result.html)
        logger.info("Final output ready: %s", final_path)
        return IterationResult(slug=result.slug, iteration=result.iteration, features=result.features, design_spec=result.design_spec, html=result.html, validation=result.validation, browser=result.browser, evaluation=result.evaluation, html_path=result.html_path, validation_path=result.validation_path, final_path=final_path, floor_violations=_floor_violations(result))

    def _should_terminate(self, iteration, state: _PageRun) -> bool:
        termination = self._config.pipeline.termination
        slug = state.page.slug
        if iteration >= self._config.pipeline.max_iterations:
            logger.info("Page '%s': maximum iterations reached: %d", slug, iteration)
            return True
        if not termination.enabled:
            logger.info("Early termination disabled: continuing to next iteration")
            return False
        best = state.best_score
        if best is not None and best >= self._config.pipeline.evaluation_threshold and not _floor_violations(state.best):
            logger.info("Page '%s': evaluation threshold reached: %.2f >= %.2f", slug, best, self._config.pipeline.evaluation_threshold)
            return True
        if best is not None and termination.patience and state.stalled >= termination.patience:
            logger.info("Page '%s': no improvement in %d iteration(s); stopping at best %.2f", slug, state.stalled, best if best is not None else float("nan"))
            return True
        return False
