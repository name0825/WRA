from pydantic import BaseModel, Field, field_validator


class BrowserViewport(BaseModel):
    name: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class BrowserConfig(BaseModel):
    enabled: bool = False
    timeout_ms: int = Field(default=10000, gt=0)
    viewports: list[BrowserViewport] = Field(default_factory=lambda: [
        BrowserViewport(name="desktop", width=1440, height=900),
        BrowserViewport(name="tablet", width=768, height=1024),
        BrowserViewport(name="mobile", width=390, height=844),
        BrowserViewport(name="wide", width=1920, height=1080),
    ])
    screenshot: bool = True
    localize_web_fonts: bool = True
    visual_inspection: bool = True
    evaluation_max_pixels: int | None = Field(default=30_000_000, gt=0)
    audit_target_checks: bool = False

    @field_validator("viewports")
    @classmethod
    def viewport_names_must_be_unique(cls, viewports: list[BrowserViewport]) -> list[BrowserViewport]:
        seen: set[str] = set()
        for viewport in viewports:
            key = viewport.name.casefold()
            if key in seen:
                raise ValueError(f"browser.viewports names must be unique: {viewport.name!r}")
            seen.add(key)
        return viewports


class ContrastFailure(BaseModel):
    text: str
    ratio: float
    foreground: str
    background: str


class OverflowElement(BaseModel):
    selector: str
    right: int


class ClippedTable(BaseModel):
    selector: str
    container: str
    overflow_x: str
    table_width: int
    container_width: int
    columns: int = 0
    hidden_columns: list[str] = Field(default_factory=list)


class ClippedTextElement(BaseModel):
    container: str
    container_width: int
    clipped_px: int
    text: str


class WrappedTextElement(BaseModel):
    selector: str
    text: str
    line_count: int
    char_count: int


class SplitWordElement(BaseModel):
    selector: str
    text: str
    split: str
    line_count: int


class VerticalGapBand(BaseModel):
    top: int
    height: int


class HeaderLogoElement(BaseModel):
    selector: str
    width: int
    height: int


class EdgeHuggingTextElement(BaseModel):
    selector: str
    section: str
    left: int
    right: int
    text: str


class HeaderOverlapPair(BaseModel):
    a: str
    b: str
    ratio: float


class OccludedTextElement(BaseModel):
    selector: str
    text: str
    occluder: str


class LineCrossedTextElement(BaseModel):
    selector: str
    text: str
    line: str


class SqueezedTextElement(BaseModel):
    selector: str
    text: str
    width: int
    container_width: int
    line_count: int


class BrowserViewportResult(BaseModel):
    name: str
    width: int
    height: int
    horizontal_overflow: bool = False
    scroll_width: int = 0
    viewport_width: int = 0
    page_height: int = 0
    console_errors: list[str] = Field(default_factory=list)
    page_errors: list[str] = Field(default_factory=list)
    screenshot_path: str | None = None
    stylesheet_rule_count: int | None = None
    contrast_failures: list[ContrastFailure] = Field(default_factory=list)
    hover_contrast_failures: list[ContrastFailure] = Field(default_factory=list, exclude=True)
    broken_images: list[str] = Field(default_factory=list)
    overflow_elements: list[OverflowElement] = Field(default_factory=list)
    clipped_tables: list[ClippedTable] = Field(default_factory=list)
    clipped_text_elements: list[ClippedTextElement] = Field(default_factory=list)
    first_screen_max_right: int | None = None
    wrapped_text_elements: list[WrappedTextElement] = Field(default_factory=list)
    split_word_elements: list[SplitWordElement] = Field(default_factory=list)
    vertical_gap_bands: list[VerticalGapBand] = Field(default_factory=list)
    header_logo_elements: list[HeaderLogoElement] = Field(default_factory=list)
    edge_hugging_text_elements: list[EdgeHuggingTextElement] = Field(default_factory=list)
    header_overlap_pairs: list[HeaderOverlapPair] = Field(default_factory=list)
    occluded_text_elements: list[OccludedTextElement] = Field(default_factory=list)
    line_crossed_text_elements: list[LineCrossedTextElement] = Field(default_factory=list)
    squeezed_text_elements: list[SqueezedTextElement] = Field(default_factory=list)
    forced_visible: int = 0


class DisclosureCheck(BaseModel):
    kind: str
    selector: str
    opened: bool | None = None
    closed: bool | None = None
    escape_closed: bool | None = None
    focus_returned: bool | None = None


class BrowserCraftAudit(BaseModel):
    reduced_motion_hidden_chars: int | None = None
    reduced_motion_total_chars: int | None = None
    reduced_motion_lost_hover: list[str] = Field(default_factory=list)
    reduced_motion_lost_focus: list[str] = Field(default_factory=list)
    fonts_status: str | None = None
    failed_font_families: list[str] = Field(default_factory=list)
    undeclared_font_families: list[str] = Field(default_factory=list)
    cjk_without_fallback: list[str] = Field(default_factory=list)
    enlarged_clipped: list[str] = Field(default_factory=list)
    enlarged_occluded: list[str] = Field(default_factory=list)
    disclosures: list[DisclosureCheck] = Field(default_factory=list)
    small_targets: list[str] = Field(default_factory=list)
    same_href_labels: list[str] = Field(default_factory=list)
    card_cta_offset_px: int | None = None
    h1_line_count: int | None = None
    layout_shift: float | None = None
    incomplete: list[str] = Field(default_factory=list)


class BrowserCraftMeasurements(BaseModel):
    js_off_text_chars: int = 0
    js_off_hidden_chars: int = 0
    js_off_hidden_selectors: list[str] = Field(default_factory=list)
    first_screen_h1: bool = False
    first_screen_cta: bool = False
    wrapped_button_labels: list[WrappedTextElement] = Field(default_factory=list)
    focus_invisible_selectors: list[str] = Field(default_factory=list)
    token_roles: dict = Field(default_factory=dict)
    audit: BrowserCraftAudit | None = Field(default=None, exclude=True)


class MobileMenuProbe(BaseModel):
    toggle: str | None = None
    width: int
    opened: bool
    closed: bool | None = None
    keyboard_opened: bool | None = None
    aria_mismatch: bool | None = None
    reason: str | None = None
    nav_missing: bool = False
    sections: int | None = None
    closed_focus_links: int = 0
    covered_heading: str | None = None
    toggle_unnamed: bool = False
    duplicate_links: int = 0
    header_covered_heading: str | None = None
    tab_skips_menu: bool = False
    open_on_load: bool = False
    toggle_invisible: bool = False
    covered_links: int = 0
    covered_link_text: str | None = None


class BrowserEvaluationResult(BaseModel):
    enabled: bool
    narrow_scroll_width: int | None = None
    narrow_overflow_elements: list[OverflowElement] = Field(default_factory=list)
    viewports: list[BrowserViewportResult] = Field(default_factory=list)
    failed_viewports: list[str] = Field(default_factory=list)
    blocked_external_resources: list[str] = Field(default_factory=list)
    wide_text_width_median: int | None = None
    wide_text_width_limiters: list[str] = Field(default_factory=list)
    wide_text_width_overwide: int | None = None
    wide_text_width_overwide_limiters: list[str] = Field(default_factory=list)
    craft: BrowserCraftMeasurements | None = None
    mobile_menu: MobileMenuProbe | None = None

