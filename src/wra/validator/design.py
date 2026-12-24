from dataclasses import dataclass, field
import logging
import re

from pydantic import BaseModel

from wra.browser.contrast import contrast_ratio, parse_css_color
from wra.core.models import ContentFreedom, FeatureModel, FrameworkConfig, coverage_is_enforced
from wra.designer.schema import DesignSpec
from wra.generator.theme_tokens import _color_value, _spec_value
from wra.validator.craft import _colors_in

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DesignValidationResult:
    valid: bool
    errors: list[str] = field(default_factory=list)


_PATH_PART_RE = re.compile(r"^(?P<name>[^\[\]]+)(?P<indexes>(?:\[[0-9]+\])*)$")
_INDEX_RE = re.compile(r"\[([0-9]+)\]")
_FORM_TYPE_RE = re.compile(r"(?<![a-z])forms?(?![a-z])")


_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_JOINED_FORM_TYPE_RE = re.compile(r"(?<![a-z])(contact|signup|signin|login|register|registration|newsletter|subscribe|subscription|inquiry|enquiry|feedback|booking|order|request|lead|email|search|quote)forms?(?![a-z])")


def is_form_type(component_type: str) -> bool:
    spaced = _CAMEL_BOUNDARY_RE.sub(" ", component_type.strip()).lower()
    return bool(_FORM_TYPE_RE.search(spaced) or _JOINED_FORM_TYPE_RE.search(spaced))

# Collections a DesignSpec must reference when populated.
#
# `media.urls`, `media.icons` and `content.text` are intentionally excluded:
# `media.urls` is a verbatim duplicate of the image/video `src` values already
# covered by `media.images`/`media.videos`, `media.icons` holds CSS class
# strings rather than designable content, and `content.text` restates the page
# body that `content.paragraphs`/`content.headings` already carry -- requiring
# it forced a second component that rendered the same prose again as one
# undivided block. Requiring separate coverage for any of them forces the
# planner to invent filler components.
REQUIRED_COVERAGE_COLLECTIONS = (
    "content.headings",
    "content.paragraphs",
    "content.lists",
    "content.tables",
    "content.buttons",
    "content.links",
    "content.labels",
    "structure.sections",
    "structure.forms",
    "media.images",
    "media.videos",
)


# A path whose last step is an index, in either form the planners write:
# `media.images[8]` and `media.images.8` name the same item.
_TRAILING_INDEX_RE = re.compile(r"(?P<collection>.+?)(?:\[(?P<bracket>\d+)\]|\.(?P<dotted>\d+))")


def _resolve_path(value: object, path: str) -> object | None:
    """Resolve dotted FeatureModel paths with optional list indexes."""
    current = value
    for part in path.split("."):
        if not part or current is None:
            return None

        match = _PATH_PART_RE.fullmatch(part)
        if not match:
            return None

        name = match.group("name")
        indexes = _INDEX_RE.findall(match.group("indexes"))

        if isinstance(current, list) and name.isascii() and name.isdigit() and not indexes:
            # Planners write list indexes as `media.images.0` as often as
            # `media.images[0]`; both name the same item.
            index = int(name)
            if index >= len(current):
                return None
            current = current[index]
            continue

        if name.startswith("_"):
            return None

        if isinstance(current, dict):
            if name not in current:
                return None
            current = current[name]
        elif isinstance(current, BaseModel):
            if name not in type(current).model_fields:
                return None
            current = getattr(current, name)
        elif hasattr(current, name):
            attr = getattr(current, name)
            if callable(attr):
                return None
            current = attr
        else:
            return None

        for index_text in indexes:
            if not isinstance(current, list):
                return None
            index = int(index_text)
            if index < 0 or index >= len(current):
                return None
            current = current[index]

    return current


def _is_no_framework(name: str) -> bool:
    return name.strip().lower() in {"", "none", "vanilla", "vanilla css", "vanilla js", "vanilla javascript"}


def _framework_hint(name: str, frameworks: FrameworkConfig, slot: str) -> str:
    """What the designer needs to fix the name, not just be told it is wrong.

    Naming the problem alone is not recoverable: told only that "Tailwind" is
    not configured, the designer returns "Tailwind" again and the run dies with
    its retries spent. The message has to carry the alternatives, and the most
    likely mistake is a framework put in the wrong slot.
    """
    catalog, other_slot = (frameworks.css, "JavaScript") if slot == "CSS" else (frameworks.js, "CSS")
    other = frameworks.find_js(name) if slot == "CSS" else frameworks.find_css(name)
    listed = ", ".join(framework.name for framework in catalog) or "(none)"
    misplaced = f"; {other.name} is a configured {other_slot} framework, so it belongs in the {other_slot} slot" if other is not None else ""
    return f"{misplaced}; configured {slot} frameworks are: {listed}"


def _source_hint(features: object, source: str) -> str:
    """Why the path did not resolve, in terms the planner can act on.

    Naming the path alone is not recoverable. Told only that
    `media.images[8]` is invalid, the planner tried `[9]`, then `[8]` three
    times over, and the run died with its retries spent -- on a collection whose
    highest index is 6. The limit has to travel with the error.
    """
    match = _TRAILING_INDEX_RE.fullmatch(source)
    if match is None:
        return _prefix_hint(features, source)
    collection = match.group("collection")
    resolved = _resolve_path(features, collection)
    assets = _resolve_path(features, "source_assets.assets")
    asset_hint = ""
    if collection != "source_assets.assets" and isinstance(assets, list) and assets:
        asset_hint = f"; the input's image files are at `source_assets.assets[0]`..`[{len(assets) - 1}]`"
    if isinstance(resolved, list):
        if not resolved:
            return f"; {collection} is empty and has no valid index{asset_hint}"
        return f"; {collection} holds {len(resolved)} items, so its highest index is {len(resolved) - 1}{_group_labels(features, collection)}"
    if resolved is None:
        return f"; {collection} does not resolve either{asset_hint}{_prefix_hint(features, collection)}"
    return f"; {collection} is not a collection and takes no index"


_FIELD_TAIL_RE = re.compile(r"\.fields\.([^.\[\]]+)$")


def _plain(value: object) -> object:
    return value.model_dump(exclude_none=True) if isinstance(value, BaseModel) else value


def _path_prefixes(path: str) -> list[tuple[str, str]]:
    """Every prefix of `path` with the step that completes it, shallowest first."""
    prefixes: list[tuple[str, str]] = []
    base = ""
    for part in path.split("."):
        match = _PATH_PART_RE.fullmatch(part)
        if match is None:
            break
        base = f"{base}.{match.group('name')}" if base else match.group("name")
        prefixes.append((base, match.group("name")))
        for index in _INDEX_RE.findall(match.group("indexes")):
            base = f"{base}[{index}]"
            prefixes.append((base, index))
    return prefixes


def _group_labels(features: object, path: str) -> str:
    """Name the headed groups (`records[5]` is "학력") a path passes through."""
    labels: list[str] = []
    for prefix, _ in _path_prefixes(path):
        value = _plain(_resolve_path(features, prefix))
        heading = value.get("heading") if isinstance(value, dict) else None
        if isinstance(heading, str) and heading.strip():
            labels.append(f'{prefix} is "{heading.strip()[:40]}"')
    return "".join(f"; {label}" for label in labels)


def _field_homes(features: object, name: str, cap: int = 4) -> list[str]:
    data = _plain(features)
    records = data.get("records") if isinstance(data, dict) else None
    homes: list[str] = []
    for group_index, group in enumerate(records or []):
        items = group.get("records") if isinstance(group, dict) else None
        if any(isinstance(item, dict) and name in (item.get("fields") or {}) for item in items or []):
            homes.append(f"records[{group_index}]")
    return homes[:cap]


def _prefix_hint(features: object, source: str) -> str:
    """Say what sits at the longest prefix of `source` that does resolve.

    `records[5].records[0].fields.설명` failed four attempts in a row with no
    guidance because the group index was one too high; the planner needs to see
    which group it landed in and which keys that spot really has.
    """
    steps = _path_prefixes(source)
    resolved: tuple[str, object] | None = None
    failing = ""
    for prefix, step in steps:
        value = _resolve_path(features, prefix)
        if value is None:
            failing = step
            break
        resolved = (prefix, value)
    if resolved is None or not failing:
        return ""
    prefix, value = resolved
    hint = _group_labels(features, prefix)
    value = _plain(value)
    if isinstance(value, list):
        count = len(value)
        noun = "item" if count == 1 else "items"
        if not value:
            hint += f"; {prefix} is empty and has no valid index"
        elif failing.isdigit():
            hint += f"; {prefix} holds {count} {noun}, so its highest index is {count - 1}"
        else:
            hint += f"; {prefix} is a list of {count} {noun}; index it, e.g. {prefix}[0]"
    elif isinstance(value, dict):
        keys = list(value)
        shown = ", ".join(keys[:8]) + (", ..." if len(keys) > 8 else "")
        hint += f"; {prefix} has keys: {shown or '(none)'}"
    else:
        return f"{hint}; {prefix} is a single value and has nothing below it"
    field = _FIELD_TAIL_RE.search(source)
    homes = _field_homes(features, field.group(1)) if field else []
    if homes:
        hint += f'; field "{field.group(1)}" exists under {", ".join(homes)}'
    return hint


def _validate_frameworks(spec: DesignSpec, frameworks: FrameworkConfig, errors: list[str]) -> None:
    css_name = spec.design.framework.css.name.strip()
    if not _is_no_framework(css_name) and frameworks.find_css(css_name) is None:
        errors.append(f"CSS framework is not configured: {css_name}{_framework_hint(css_name, frameworks, 'CSS')}")

    js_name = spec.design.framework.js.name.strip()
    if not _is_no_framework(js_name) and frameworks.find_js(js_name) is None:
        errors.append(f"JavaScript framework is not configured: {js_name}{_framework_hint(js_name, frameworks, 'JavaScript')}")


def _source_covers_collection(source: str, collection_path: str) -> bool:
    """Return whether a source references the collection or anything below it."""
    return (
        source == collection_path
        or source.startswith(f"{collection_path}.")
        or source.startswith(f"{collection_path}[")
    )


def required_coverage_paths(features: FeatureModel) -> list[str]:
    """Return the populated collections a DesignSpec must reference."""
    feature_data = features.model_dump(exclude_none=True)
    return [path for path in REQUIRED_COVERAGE_COLLECTIONS if _resolve_path(feature_data, path)]


def _validate_content_coverage(spec: DesignSpec, features: FeatureModel, errors: list[str]) -> None:
    """Ensure populated FeatureModel collections are represented by a component source."""
    sources = {
        component.content_source.strip()
        for section in spec.sections
        for component in section.components
        if component.content_source.strip()
    }

    feature_data = features.model_dump(exclude_none=True)
    for path in REQUIRED_COVERAGE_COLLECTIONS:
        value = _resolve_path(feature_data, path)
        if not value:
            continue
        if not any(_source_covers_collection(source, path) for source in sources):
            errors.append(f"missing content coverage: {path}")

_MIN_TEXT_CONTRAST = 3.0
UNREADABLE_TEXT_PREFIX = "unreadable color_system: "


def _opaque_rgb(value: str) -> tuple[float, float, float] | None:
    literal = _color_value(value).lower()
    if literal.startswith("#"):
        digits = literal[1:]
        if (len(digits) == 4 and digits[3] != "f") or (len(digits) == 8 and digits[6:] != "ff"):
            return None
    else:
        arguments = [part for part in re.split(r"[\s,/]+", literal.partition("(")[2].rstrip(")")) if part]
        if len(arguments) == 4 and arguments[3] not in ("1", "1.0", "100%"):
            return None
    parsed = parse_css_color(literal)
    if parsed is None:
        converted = _colors_in(literal)
        if not converted:
            return None
        parsed = parse_css_color("rgb({},{},{})".format(*bytes.fromhex(converted[0][1:])))
    return parsed[:3] if parsed else None


def color_contrast(spec: DesignSpec, foreground: str, background: str) -> float | None:
    """Contrast between two `color_system` roles; None when either colour is unknown or translucent."""
    colors = [_opaque_rgb(_spec_value(spec, "color_system", role)) for role in (foreground, background)]
    return None if None in colors else contrast_ratio(*colors)


def validate_design_spec(spec: DesignSpec, features: FeatureModel, frameworks: FrameworkConfig, content_freedom: ContentFreedom = "low", allow_forms: bool = True, check_contrast: bool = True) -> DesignValidationResult:
    logger.debug("DesignSpec validation started: sections=%d", len(spec.sections))
    errors: list[str] = []

    if not spec.sections:
        errors.append("sections must contain at least one section")

    section_ids = [section.id for section in spec.sections]
    duplicates = {section_id for section_id in section_ids if section_ids.count(section_id) > 1}
    errors.extend(f"duplicate section id: {section_id}" for section_id in sorted(duplicates))

    for section in spec.sections:
        if not section.components:
            errors.append(f"section has no components: {section.id}")

    component_types = {component.type for section in spec.sections for component in section.components if component.type}
    if not allow_forms and not features.structure.forms:
        for section in spec.sections:
            for component in section.components:
                if is_form_type(component.type):
                    errors.append(f"form component not allowed in section {section.id}: the source page has no form; remove it and show contact facts as mailto:/tel: links")
    for section in spec.sections:
        for component in section.components:
            source = component.content_source.strip()
            if not source:
                errors.append(f"empty content_source: {component.type}")
                continue
            if _resolve_path(features, source) is None:
                errors.append(f"invalid content_source: {source}{_source_hint(features, source)}")

    for interaction in spec.interaction.components:
        if interaction.target not in component_types:
            declared = ", ".join(sorted(component_types)) or "(none declared)"
            errors.append(f"invalid interaction target: {interaction.target}; declared component types are: {declared}")
    for breakpoint in spec.responsive.breakpoints:
        if not breakpoint.width.strip():
            errors.append(f"empty breakpoint width: {breakpoint.name}")

    ratio = color_contrast(spec, "text", "background") if check_contrast else None
    if ratio is not None and ratio < _MIN_TEXT_CONTRAST:
        errors.append(
            f"{UNREADABLE_TEXT_PREFIX}color_system.text {spec.design.color_system.text} on color_system.background "
            f"{spec.design.color_system.background} has a contrast ratio of {ratio:.2f} (minimum {_MIN_TEXT_CONTRAST}); "
            "make text readable on background"
        )

    _validate_frameworks(spec, frameworks, errors)
    if coverage_is_enforced(content_freedom):
        _validate_content_coverage(spec, features, errors)
    else:
        logger.debug("Content coverage not enforced at freedom level: %s", content_freedom)

    result = DesignValidationResult(valid=not errors, errors=errors)
    if result.valid:
        logger.debug("DesignSpec validation passed")
    else:
        logger.warning("DesignSpec validation failed: errors=%s", errors)
    return result
