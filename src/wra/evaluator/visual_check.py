import json
import logging
import re
from pathlib import Path

from wra.browser.models import BrowserEvaluationResult, BrowserViewportResult
from wra.evaluator.screenshots import MIN_SCREENSHOT_PIXELS, PIXELS_PER_IMAGE_TOKEN, fit_screenshots, generate_with_image_shrink
from wra.llm.client import LLMClient
from wra.llm.context import OUTPUT_HEADROOM_TOKENS
from wra.llm.ollama import LLMTransportError
from wra.llm.response import normalize_json_response
from wra.llm.schema import bound_strings
from wra.validator.visual import find_broken_image_markup, find_render_collapse_defects

logger = logging.getLogger(__name__)

VISUAL_INSPECTION_PREFIX = "Visual inspection:"
DEFECT_KINDS = ("unreadable_text", "overlapping_elements", "clipped_text", "empty_gap", "broken_image", "raw_markup", "broken_layout")
CAPPED_DEFECT_KINDS = ("unreadable_text", "overlapping_elements", "broken_image", "raw_markup")
MAX_FINDINGS = 8
_DESCRIPTION_CHARS = 200
_CHARS_PER_TOKEN = 3.0
_NOT_AFTER_DEGREE_WORD = "".join(rf"(?<!\b{word} )" for word in ("too", "so", "very", "overly", "quite", "rather", "extremely", "excessively", "more", "less"))

VISUAL_CHECK_SCHEMA = bound_strings({
    "type": "object",
    "properties": {
        "defects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "viewport": {"type": "string"},
                    "kind": {"type": "string", "enum": list(DEFECT_KINDS)},
                    "description": {"type": "string"},
                    "severity": {"type": "string", "enum": ["high", "low"]},
                },
                "required": ["viewport", "kind", "description", "severity"],
            },
        },
    },
    "required": ["defects"],
})

# Kinds an LLM visual read commonly hallucinates without a matching layout or
# contrast defect (see plan_114a); dropped unless the claimed viewport has deterministic
# DOM evidence for it.
DOM_CHECKED_KINDS = ("overlapping_elements", "broken_layout", "clipped_text", "unreadable_text", "broken_image", "horizontal_overflow")
_OVERFLOW_WORDING = re.compile(r"\bhorizontal(?:ly)?\s+(?:overflow|scroll)|\boverflow(?:s|ing)?\b[^.]{0,30}\b(?:viewport|screen|page)\b|\b(?:run(?:s|ning)?|extend(?:s|ing)?|spill(?:s|ing)?|bleed(?:s|ing)?)\s+(?:out\s+)?(?:past|beyond|off)\b[^.]{0,30}\b(?:viewport|screen|page)\b", re.IGNORECASE)
_OCCLUSION_WORDING = re.compile(r"\b(?:covered|obscured|overlapped|hidden) by\b|\bhidden behind\b", re.IGNORECASE)
_BOTTOM_EDGE_WORDING = re.compile(r"\b(?:cut(?:s)? off|cut|clipped|truncated|cropped)\b(?:\s+\w+){0,2}?\s+(?:at|by|below|beyond|past)\s+(?:the\s+)?(?:bottom(?: edge)? of the (?:viewport|screen|window)\b|viewport(?:'s)? bottom(?: edge)?\b|fold\b)", re.IGNORECASE)


def _normalized(value):
    return value.strip().lower() if isinstance(value, str) else value


def viewport_named(name: str, text: str) -> bool:
    return re.search(rf"(?<!-){_NOT_AFTER_DEGREE_WORD}\b{re.escape(name.lower())}\b(?!-)", text.lower()) is not None


def _matching_viewports(viewport_hint: str, viewports: list[BrowserViewportResult]) -> list[BrowserViewportResult]:
    """Viewports the claim's free-text `viewport` field (e.g. `mobile`, `390px`, `tablet (768px)`) refers to, or all of them if none match."""
    text = viewport_hint.lower()
    matched = [viewport for viewport in viewports if viewport_named(viewport.name, text) or re.search(rf"\b{viewport.width}px\b", text)]
    return matched or list(viewports)


def _has_dom_evidence(kind: str, viewport_hint: str, browser_result: BrowserEvaluationResult, html: str) -> bool:
    if kind not in DOM_CHECKED_KINDS:
        return True
    matched = _matching_viewports(viewport_hint, browser_result.viewports)
    if kind == "broken_image":
        return not matched or any(viewport.broken_images for viewport in matched) or bool(find_broken_image_markup(html))
    if kind == "horizontal_overflow":
        return any(viewport.horizontal_overflow or viewport.overflow_elements for viewport in matched)
    if kind == "overlapping_elements":
        return any(viewport.occluded_text_elements or viewport.header_overlap_pairs or viewport.line_crossed_text_elements for viewport in matched)
    if kind == "clipped_text":
        return any(viewport.overflow_elements or viewport.edge_hugging_text_elements or viewport.split_word_elements for viewport in matched)
    if kind == "unreadable_text":
        return any(viewport.contrast_failures for viewport in matched)
    collapse_findings = find_render_collapse_defects(html, browser_result)
    for viewport in matched:
        if viewport.horizontal_overflow or viewport.overflow_elements or viewport.wrapped_text_elements or viewport.split_word_elements or viewport.squeezed_text_elements:
            return True
        marker = f"{viewport.name} {viewport.width}px:"
        if any(marker in finding or "px:" not in finding for finding in collapse_findings):
            return True
    return False


class VisualInspector:
    """Ask the evaluator model about the rendered screenshots alone.

    Given the HTML, the evaluator scores the code it reads instead of the screen
    it is shown. This call sees only the screenshots and a narrow defect list.
    """

    def __init__(self, llm_client: LLMClient, prompt_path: str | Path = "prompts/evaluator/visual_check.md", num_ctx: int = 32768, screenshot_max_pixels: int | None = None) -> None:
        self._llm_client = llm_client
        self._num_ctx = num_ctx
        self._screenshot_max_pixels = screenshot_max_pixels
        self._system_prompt = Path(prompt_path).read_text(encoding="utf-8")
        self.last_check_failed = False

    def _fitted_images(self, paths: list[str], prompt: str) -> tuple[list[str | bytes], int]:
        reserved_tokens = int(len(prompt) / _CHARS_PER_TOKEN) + OUTPUT_HEADROOM_TOKENS
        pixel_budget = max(MIN_SCREENSHOT_PIXELS, (self._num_ctx - reserved_tokens) * PIXELS_PER_IMAGE_TOKEN)
        max_pixels = pixel_budget if self._screenshot_max_pixels is None else min(self._screenshot_max_pixels, pixel_budget)
        try:
            return fit_screenshots(paths, max_pixels), max_pixels
        except OSError as exc:
            logger.warning("Visual inspection screenshots could not be measured, sending them unscaled: %s", exc)
            return list(paths), max_pixels

    def inspect(self, browser_result: BrowserEvaluationResult | None, html: str, model: str, think: bool | None = False, timeout: float | None = None) -> list[str]:
        """High-severity defects seen in the screenshots; [] when there are none or the call fails.

        `last_check_failed` is True after a call whose reply could not be used, so a failed check is not mistaken for a clean one.

        A claim in `DOM_CHECKED_KINDS` (an overlap, a broken layout, clipped text, or unreadable text) with no
        matching deterministic DOM evidence is dropped rather than kept: 3/3
        checked claims of this kind were false (see plan_114a).
        """
        self.last_check_failed = False
        shots = [viewport for viewport in browser_result.viewports if viewport.screenshot_path] if browser_result and browser_result.enabled else []
        if not shots or not model or browser_result.failed_viewports or len(shots) != len(browser_result.viewports):
            self.last_check_failed = True
            logger.warning("Visual inspection could not run: screenshot set or model is unavailable")
            return []
        listing = "\n".join(f"- Image {index}: `{viewport.name}` viewport, {viewport.width}px wide" for index, viewport in enumerate(shots, 1))
        prompt = f"{self._system_prompt}\n\n## Screenshots\n\n{listing}"
        logger.info("Visual inspection started: model=%s screenshots=%d", model, len(shots))
        try:
            paths = [viewport.screenshot_path for viewport in shots]
            images, max_pixels = self._fitted_images(paths, prompt)
            for attempt in (1, 2):
                response, images = generate_with_image_shrink(
                    lambda current: self._llm_client.generate(prompt=prompt, model=model, options={"num_ctx": self._num_ctx}, images=current, think=think, format=VISUAL_CHECK_SCHEMA, timeout=timeout),
                    paths, images, max_pixels, "Visual inspection",
                )
                try:
                    defects = json.loads(normalize_json_response(response))["defects"]
                    if not isinstance(defects, list) or not all(isinstance(defect, dict) for defect in defects):
                        raise ValueError("Visual inspection defects did not match their schema")
                    received = len(defects)
                    defects = [
                        {**defect, "kind": _normalized(defect.get("kind")), "severity": _normalized(defect.get("severity"))}
                        for defect in defects
                    ]
                    defects = [
                        defect for defect in defects
                        if isinstance(defect.get("viewport"), str)
                        and defect["kind"] in DEFECT_KINDS
                        and defect["severity"] in ("high", "low")
                        and isinstance(defect.get("description"), str)
                        and defect["description"].strip()
                    ]
                    if received and not defects:
                        raise ValueError("Visual inspection defects were all invalid")
                    if len(defects) < received:
                        logger.warning("Visual inspection dropped %d of %d defects with an invalid kind, severity, viewport, or description", received - len(defects), received)
                    break
                except (ValueError, KeyError, TypeError) as exc:
                    if attempt == 2:
                        raise
                    logger.warning("Visual inspection reply did not match the expected format, retrying once: %s reply=%r", exc, response[:200])
            findings: list[str] = []
            dropped: list[str] = []
            for defect in defects:
                if not isinstance(defect, dict) or defect.get("severity") != "high" or defect.get("kind") not in DEFECT_KINDS:
                    continue
                description = " ".join(str(defect.get("description") or "").split())[:_DESCRIPTION_CHARS]
                if not description:
                    continue
                kind = defect["kind"]
                viewport_hint = str(defect.get("viewport") or "")
                finding = f"{VISUAL_INSPECTION_PREFIX} [{viewport_hint}] {kind}: {description}"
                checked_kind = "overlapping_elements" if kind == "clipped_text" and _OCCLUSION_WORDING.search(description) else kind
                if kind == "broken_layout" and _OVERFLOW_WORDING.search(description):
                    checked_kind = "horizontal_overflow"
                if (kind == "clipped_text" and not _OCCLUSION_WORDING.search(description) and _BOTTOM_EDGE_WORDING.search(description)) or not _has_dom_evidence(checked_kind, viewport_hint, browser_result, html):
                    dropped.append(finding)
                    continue
                if finding not in findings:
                    findings.append(finding)
        except LLMTransportError:
            raise
        except Exception as exc:
            self.last_check_failed = True
            logger.warning("Visual inspection failed, continuing without it: %s", exc)
            logger.error("Visual inspection did not run: model=%s screenshots=%d error=%s", model, len(shots), exc)
            return []
        findings = findings[:MAX_FINDINGS]
        if dropped:
            logger.info("Visual inspection claims dropped (no DOM evidence): %s", dropped)
        if findings:
            logger.warning("Visual inspection defects: %s", findings)
        return findings
