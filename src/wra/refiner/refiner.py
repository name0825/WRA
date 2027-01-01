import json
import logging
import re
from pathlib import Path

from wra.core.models import LOCAL_DIMENSIONS, ContentFreedom, EvaluationResult, FeatureModel
from wra.designer.schema import DesignSpec
from wra.generator.anchor_offset_repair import reapply_anchor_offset
from wra.generator.bootstrap_js_repair import repair_bootstrap_js
from wra.generator.contrast_repair import repair_low_contrast
from wra.generator.fixed_trap_repair import mask_raw_text, repair_trapped_fixed
from wra.generator.focus_repair import repair_invisible_focus
from wra.generator.font_link_repair import repair_google_pretendard
from wra.generator.generator import _guarded
from wra.generator.js_repair import repair_js_syntax
from wra.generator.link_repair import repair_dead_links, repair_profile_labels
from wra.generator.logo_repair import repair_oversized_header_logo
from wra.generator.main_repair import repair_missing_main
from wra.generator.menu_position_repair import repair_menu_position
from wra.generator.menu_toggle_repair import reapply_menu_toggle
from wra.generator.hangul_wrap import repair_hangul_wrap, repair_small_hangul_tracking
from wra.generator.motion_repair import repair_reduced_motion
from wra.generator.record_sync import sync_brief_records
from wra.generator.reveal_repair import repair_js_off_hidden
from wra.generator.squeeze_repair import repair_squeezed_text
from wra.generator.tailwind_repair import repair_tailwind_v3_remnants, repair_unknown_apply_utilities
from wra.generator.edge_repair import repair_edge_hugging_text
from wra.generator.overflow_repair import repair_horizontal_overflow
from wra.generator.table_wrap_repair import repair_wide_tables
from wra.generator.script_repair import repair_script_mixing
from .script_fallback import repair_stubborn_script_mixing
from wra.generator.skiplink_repair import repair_protruding_skip_link
from wra.generator.theme_repair import repair_overridden_root_theme
from wra.generator.theme_tokens import drop_self_referencing_tokens, ensure_theme_skeleton
from wra.llm.client import LLMClient
from wra.llm.context import COMPACT_JSON, estimate_num_ctx
from wra.llm.recovery import MAX_CONSECUTIVE_TIMEOUTS, is_timeout_error
from wra.core.defects import defect_history_block
from wra.utils.placeholders import protect_features, protect_text, restore
from wra.validator.anchors import repair_broken_anchors, repair_doubled_url_schemes
from wra.validator.tokens import repair_corrupted_tokens, repair_dropped_numerals, repair_email_substitutions, repair_mid_token_substitutions, repair_particle_swaps, repair_translated_proper_nouns
from wra.validator.html import validate_html
from wra.validator.visual import RENDER_COLLAPSE_PREFIX
from wra.validator.language import output_language_rule

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"```(?:html)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
_FINDING_RE = re.compile(r"corrupted source token: '(?P<source>[^']*)' rendered as '(?P<rendered>[^']*)'")
_CONTEXT_WIDTH = 45
_VISUAL_KIND_RE = re.compile(r"\]\s*([a-z_]+):")
_VISUAL_KIND_ORDER = ("empty_gap", "broken_layout", "overlapping_elements", "unreadable_text", "clipped_text", "broken_image", "raw_markup", "horizontal_overflow")


class RefinerError(ValueError):
    """Raised when a page cannot be refined into valid HTML."""


def _visual_rank(finding: str) -> int:
    if finding.startswith(RENDER_COLLAPSE_PREFIX):
        return -1
    match = _VISUAL_KIND_RE.search(finding)
    kind = match.group(1) if match else ""
    return _VISUAL_KIND_ORDER.index(kind) if kind in _VISUAL_KIND_ORDER else len(_VISUAL_KIND_ORDER)


class HTMLRefiner:
    """Edit the best page toward its named weaknesses, instead of rebuilding it.

    A full redesign throws away everything that already worked and rebuilds from
    a fresh DesignSpec, which is why an iteration can score far below the one
    before it. Refining takes a smaller step: same design, same structure, the
    specific defects addressed.
    """

    last_prompt: str | None = None

    def __init__(self, llm_client: LLMClient, model: str, prompt_path: str | Path = "prompts/refiner/system.md", max_retries: int = 2, weakest: int = 3, think: bool | None = None, timeout: float | None = None, min_num_ctx: int = 8192, max_num_ctx: int = 32768, ceiling_num_ctx: int = 32768, output_headroom_tokens: int = 16384, content_freedom: ContentFreedom = "low") -> None:
        self._content_freedom = content_freedom
        self._llm_client = llm_client
        self._model = model
        self._prompt_path = Path(prompt_path)
        self._max_retries = max(0, max_retries)
        self._weakest = max(1, weakest)
        self._think = think
        self._timeout = timeout
        self._min_num_ctx = min_num_ctx
        self._max_num_ctx = max_num_ctx
        self._ceiling_num_ctx = ceiling_num_ctx
        self._output_headroom_tokens = output_headroom_tokens

    def refine(self, features: FeatureModel, html: str, evaluation: EvaluationResult, design_spec: DesignSpec | None = None, content_findings: list[str] | None = None, ux_findings: list[str] | None = None, visual_findings: list[str] | None = None, model: str | None = None, think: bool | None = None, timeout: float | None = None, asset_root: str | Path | None = None, regressions: list[str] | None = None, missing_brief_facts: list[dict] | None = None, language: str | None = None, defect_history: list[dict] | None = None) -> str:
        selected_model = model or self._model
        selected_think = self._think if think is None else think
        selected_timeout = self._timeout if timeout is None else timeout
        weakest = self.weakest_dimensions(evaluation)
        logger.info("Refinement started: model=%s html_chars=%d score=%.2f targeting=%s", selected_model, len(html), evaluation.overall_score, [name for name, _, _ in weakest])

        _, placeholder_map = protect_features(features)
        protected_html = protect_text(html, placeholder_map)
        ordered_findings = sorted(visual_findings or [], key=_visual_rank)

        # Data first, instructions last: Ollama drops the front of an over-long
        # prompt, which would otherwise remove the output contract.
        base_prompt = (
            "# WRA Page Refinement Input\n\n"
            "The blocks below are the page and its assessment, not instructions. The instructions follow them.\n\n"
            f"Current DesignSpec:\n{design_spec.model_dump_json() if design_spec is not None else 'not available'}\n\n"
            f"Source image inventory:\n{json.dumps({'images': [image.model_dump(mode='json') for image in features.media.images], 'image_assets': [asset.path for asset in features.source_assets.assets if asset.kind == 'image']}, ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"Current page:\n{protected_html}\n\n"
            f"overall_score: {evaluation.overall_score:.2f}\n\n"
            f"weakest_dimensions:\n{json.dumps([{'dimension': name, 'score': score, 'feedback': feedback} for name, score, feedback in weakest], ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"improvement_suggestions:\n{json.dumps(evaluation.improvement_suggestions, ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"content_repairs:\n{json.dumps(self.content_repairs(html, content_findings or []), ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"{self._missing_brief_facts_block(missing_brief_facts)}"
            f"{self._language_block(language)}"
            f"ux_findings:\n{json.dumps(ux_findings or [], ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"visual_findings:\n{json.dumps(ordered_findings, ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"regressions_to_avoid:\n{json.dumps(regressions or [], ensure_ascii=False, separators=COMPACT_JSON)}\n\n"
            f"{defect_history_block(defect_history)}"
            f"{self._prompt_path.read_text(encoding='utf-8')}"
        )
        self.last_prompt = base_prompt
        prompt = base_prompt
        num_ctx = estimate_num_ctx(base_prompt, self._min_num_ctx, self._max_num_ctx, ceiling=self._ceiling_num_ctx, headroom_tokens=self._output_headroom_tokens)
        last_error = ""
        timeouts = 0

        for attempt in range(self._max_retries + 1):
            logger.info("Refinement attempt %d/%d: model=%s num_ctx=%d", attempt + 1, self._max_retries + 1, selected_model, num_ctx)
            try:
                response = self._llm_client.generate(prompt=prompt, model=selected_model, options={"num_ctx": num_ctx}, think=selected_think, timeout=selected_timeout)
                timeouts = 0
                refined = self._extract_html(response)
                refined, _ = restore(refined, placeholder_map)
                refined, anchor_rewrites = _guarded(repair_broken_anchors, refined)
                if anchor_rewrites:
                    logger.info("Repaired broken anchors: %s", anchor_rewrites)
                refined, url_scheme_rewrites = _guarded(repair_doubled_url_schemes, refined)
                if url_scheme_rewrites:
                    logger.info("Repaired doubled URL schemes: %s", url_scheme_rewrites)
                refined, dead_link_repairs = _guarded(repair_dead_links, refined, features)
                if dead_link_repairs:
                    logger.info("Repaired dead links: %s", dead_link_repairs)
                refined, profile_label_repairs = _guarded(repair_profile_labels, refined, features)
                if profile_label_repairs:
                    logger.info("Repaired profile link labels: %s", profile_label_repairs)
                refined, main_repairs = _guarded(repair_missing_main, refined)
                if main_repairs:
                    logger.info("Repaired missing main element: %s", main_repairs)
                refined, translated_noun_rewrites = _guarded(repair_translated_proper_nouns, refined, features)
                if translated_noun_rewrites:
                    logger.info("Repaired translated proper nouns: %s", translated_noun_rewrites)
                refined, dropped_numeral_rewrites = _guarded(repair_dropped_numerals, refined, features)
                if dropped_numeral_rewrites:
                    logger.info("Repaired dropped numerals: %s", dropped_numeral_rewrites)
                refined, corrupted_token_rewrites = _guarded(repair_corrupted_tokens, refined, features)
                if corrupted_token_rewrites:
                    logger.info("Repaired corrupted tokens: %s", corrupted_token_rewrites)
                refined, particle_swap_rewrites = _guarded(repair_particle_swaps, refined, features)
                if particle_swap_rewrites:
                    logger.info("Repaired particle swaps: %s", particle_swap_rewrites)
                refined, mid_token_rewrites = _guarded(repair_mid_token_substitutions, refined, features)
                if mid_token_rewrites:
                    logger.info("Repaired mid-token substitutions: %s", mid_token_rewrites)
                refined, email_rewrites = _guarded(repair_email_substitutions, refined, features)
                if email_rewrites:
                    logger.info("Repaired email substitutions: %s", email_rewrites)
                refined, script_rewrites = _guarded(repair_script_mixing, refined, features, self._llm_client, selected_model, think=selected_think, timeout=selected_timeout)
                if script_rewrites:
                    logger.info("Repaired script-mixing tokens: %s", script_rewrites)
                refined, stubborn_rewrites = _guarded(repair_stubborn_script_mixing, refined, features, self._llm_client, selected_model, think=selected_think, timeout=selected_timeout)
                if stubborn_rewrites:
                    logger.info("Repaired stubborn script-mixing tokens: %s", stubborn_rewrites)
                refined, record_repairs = _guarded(sync_brief_records, refined, features.records, self._content_freedom)
                if record_repairs:
                    logger.info("Synced brief records: %s", record_repairs)
                if isinstance(design_spec, DesignSpec):
                    refined, theme_skeleton = _guarded(ensure_theme_skeleton, refined, design_spec)
                    if theme_skeleton:
                        logger.info("Ensured theme skeleton: %s", theme_skeleton)
                refined, self_references = _guarded(drop_self_referencing_tokens, refined)
                if self_references:
                    logger.info("Dropped self-referencing tokens: %s", self_references)
                refined, js_repairs = _guarded(repair_js_syntax, refined, self._llm_client, selected_model, think=selected_think, timeout=selected_timeout)
                if js_repairs:
                    logger.info("Repaired JS syntax errors: %s", js_repairs)
                refined, bootstrap_js_repairs = _guarded(repair_bootstrap_js, refined)
                if bootstrap_js_repairs:
                    logger.info("Repaired missing Bootstrap JS: %s", bootstrap_js_repairs)
                refined, tailwind_repairs = _guarded(repair_tailwind_v3_remnants, refined)
                if tailwind_repairs:
                    logger.info("Repaired Tailwind v3 remnants: %s", tailwind_repairs)
                refined, apply_repairs = _guarded(repair_unknown_apply_utilities, refined, asset_root=asset_root)
                if apply_repairs:
                    logger.info("Repaired unknown @apply utilities: %s", apply_repairs)
                refined, logo_repairs = _guarded(repair_oversized_header_logo, refined, asset_root=asset_root)
                if logo_repairs:
                    logger.info("Repaired oversized header logo: %s", logo_repairs)
                refined, fixed_trap_repairs = _guarded(repair_trapped_fixed, refined, asset_root=asset_root)
                if fixed_trap_repairs:
                    logger.info("Repaired trapped fixed elements: %s", fixed_trap_repairs)
                refined, font_link_repairs = _guarded(repair_google_pretendard, refined)
                if font_link_repairs:
                    logger.info("Repaired Pretendard font links: %s", font_link_repairs)
                refined, reveal_repairs = _guarded(repair_js_off_hidden, refined, asset_root=asset_root)
                if reveal_repairs:
                    logger.info("Repaired JS-off hidden content: %s", reveal_repairs)
                refined, hangul_wrap_repairs = _guarded(repair_hangul_wrap, refined)
                if hangul_wrap_repairs:
                    logger.info("Repaired Hangul wrapping: %s", hangul_wrap_repairs)
                refined, tracking_repairs = _guarded(repair_small_hangul_tracking, refined, asset_root=asset_root)
                if tracking_repairs:
                    logger.info("Repaired Hangul tracking: %s", tracking_repairs)
                refined, motion_repairs = _guarded(repair_reduced_motion, refined)
                if motion_repairs:
                    logger.info("Repaired reduced motion: %s", motion_repairs)
                refined, squeeze_repairs = _guarded(repair_squeezed_text, refined, asset_root=asset_root)
                if squeeze_repairs:
                    logger.info("Repaired squeezed text: %s", squeeze_repairs)
                refined, overflow_repairs = _guarded(repair_horizontal_overflow, refined, asset_root=asset_root)
                if overflow_repairs:
                    logger.info("Repaired horizontal overflow: %s", overflow_repairs)
                refined, table_repairs = _guarded(repair_wide_tables, refined, asset_root=asset_root)
                if table_repairs:
                    logger.info("Repaired wide tables: %s", table_repairs)
                refined, edge_repairs = _guarded(repair_edge_hugging_text, refined, asset_root=asset_root)
                if edge_repairs:
                    logger.info("Repaired edge-hugging text: %s", edge_repairs)
                refined, skip_link_repairs = _guarded(repair_protruding_skip_link, refined, asset_root=asset_root)
                if skip_link_repairs:
                    logger.info("Repaired protruding skip link: %s", skip_link_repairs)
                refined, menu_repairs = _guarded(repair_menu_position, refined, asset_root=asset_root)
                if menu_repairs:
                    logger.info("Repaired mobile menu position: %s", menu_repairs)
                refined, menu_toggle_repairs = _guarded(reapply_menu_toggle, refined, asset_root=asset_root)
                if menu_toggle_repairs:
                    logger.info("Repaired mobile menu toggle: %s", menu_toggle_repairs)
                refined, anchor_offset_repairs = _guarded(reapply_anchor_offset, refined, asset_root=asset_root)
                if anchor_offset_repairs:
                    logger.info("Repaired anchor offset: %s", anchor_offset_repairs)
                refined, theme_repairs = _guarded(repair_overridden_root_theme, refined, asset_root=asset_root)
                if theme_repairs:
                    logger.info("Repaired overridden root theme: %s", theme_repairs)
                refined, contrast_repairs = _guarded(repair_low_contrast, refined, asset_root=asset_root)
                if contrast_repairs:
                    logger.info("Repaired low contrast: %s", contrast_repairs)
                refined, focus_repairs = _guarded(repair_invisible_focus, refined, asset_root=asset_root)
                if focus_repairs:
                    logger.info("Repaired invisible focus: %s", focus_repairs)
                validation = validate_html(refined, features, content_freedom=self._content_freedom)
                if validation.valid:
                    logger.info("Refinement validated: chars=%d -> %d", len(html), len(refined))
                    return refined
                last_error = "; ".join(validation.errors)
                logger.warning("Refined HTML validation failed: %s", validation.errors)
            except Exception as exc:
                timeouts = timeouts + 1 if is_timeout_error(exc) else 0
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("Refinement attempt %d failed: %s", attempt + 1, last_error)

            if attempt >= self._max_retries or timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
                break
            prompt = (
                f"{base_prompt}\n\n"
                "# WRA Refinement Recovery\n"
                "The previous response was not a valid, complete HTML document.\n"
                f"Failure: {last_error}\n"
                "Return the complete document again, from <!DOCTYPE html> to </html>, with the same edits applied. "
                "HTML only, with no fence and no commentary."
            )

        raise RefinerError(f"Refinement failed after {attempt + 1} attempt(s): {last_error}")

    @staticmethod
    def _language_block(language: str | None) -> str:
        return f"Output language (fixed): {output_language_rule(language)}\n\n" if language else ""

    @staticmethod
    def _missing_brief_facts_block(facts: list[dict] | None) -> str:
        if not facts:
            return ""
        return f"missing_brief_facts:\n{json.dumps(facts, ensure_ascii=False, separators=COMPACT_JSON)}\n\n"

    @staticmethod
    def content_repairs(html: str, findings: list[str]) -> list[dict]:
        """Turn each corruption into an exact replacement, shown where it sits.

        A finding names the wrong word but not its location, which leaves the
        model to search the document for it. Quoting every occurrence makes the
        repair mechanical: replace this text, here.
        """
        repairs = []
        for finding in findings:
            match = _FINDING_RE.search(finding)
            if match is None:
                repairs.append({"note": finding})
                continue
            rendered, source = match.group("rendered"), match.group("source")
            occurrences = []
            for hit in re.finditer(re.escape(rendered), html):
                start = max(0, hit.start() - _CONTEXT_WIDTH)
                end = min(len(html), hit.end() + _CONTEXT_WIDTH)
                occurrences.append(" ".join(html[start:end].split()))
            repairs.append({
                "replace": rendered,
                "with": source,
                "occurrences": occurrences or ["not found in the current page"],
            })
        return repairs

    def weakest_dimensions(self, evaluation: EvaluationResult) -> list[tuple[str, float, str]]:
        """The lowest-scoring dimensions a local edit may actually move, worst first.

        Structural dimensions are excluded even when they score lowest: the
        refiner may not restructure sections or change the design system, so
        naming one here would set the pass an impossible task.
        """
        scored = [(name, getattr(evaluation, name).score, getattr(evaluation, name).feedback) for name in LOCAL_DIMENSIONS]
        scored.sort(key=lambda item: item[1])
        return scored[: self._weakest]

    @staticmethod
    def _extract_html(response: str) -> str:
        text = response.strip()
        for fenced in re.finditer(r"```(?:html)?[^\S\n]*\n(.*?)```", text, flags=re.IGNORECASE | re.DOTALL):
            if "<html" in fenced.group(1).lower() and "</html" in fenced.group(1).lower():
                text = fenced.group(1).strip()
                break
        else:
            fenced = _FENCE_RE.fullmatch(text)
            if fenced:
                text = fenced.group(1).strip()
        masked = mask_raw_text(text)
        lower = masked.lower()
        start = lower.find("<!doctype html")
        if start < 0:
            start = lower.find("<html")
        if start >= 0:
            html_start = lower.find("<html", start)
            search_from = html_start if html_start >= 0 else start
            close = re.compile(r"</html\s*>", flags=re.IGNORECASE).search(masked, search_from)
            if close:
                return text[start:close.end()].strip()
        if not text:
            raise RefinerError("The refiner returned an empty response")
        return text
