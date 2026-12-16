from wra.core.models import FeatureModel, FrameworkConfig, Form, Heading, Image, Section
from wra.designer.schema import DesignSpec
from wra.validator.design import _resolve_path, _validate_content_coverage, validate_design_spec
from tests.test_generator import make_spec


def test_design_validator_requires_structure_collections_coverage():
    features = FeatureModel(
        structure={
            "sections": [Section(tag="section", text="Source section")],
            "forms": [Form(action="/submit", method="post", fields=["name"])],
        }
    )
    errors: list[str] = []
    _validate_content_coverage(make_spec(), features, errors)

    assert "missing content coverage: structure.sections" in errors
    assert "missing content coverage: structure.forms" in errors


def test_design_validator_accepts_structure_collection_references():
    features = FeatureModel(
        structure={
            "sections": [Section(tag="section", text="Source section")],
            "forms": [Form(action="/submit", method="post", fields=["name"])],
        }
    )
    spec_data = make_spec().model_dump()
    spec_data["sections"][0]["components"] = [
        {"type": "section", "purpose": "Source structure", "content_source": "structure.sections"},
        {"type": "form", "purpose": "Source form", "content_source": "structure.forms"},
    ]
    spec = DesignSpec.model_validate(spec_data)

    result = validate_design_spec(spec, features, FrameworkConfig())

    assert result.valid


def test_design_validator_enforces_coverage_at_low_and_medium_freedom():
    features = FeatureModel(structure={"sections": [Section(tag="section", text="Source section")]})

    for freedom in ("low", "medium"):
        result = validate_design_spec(make_spec(), features, FrameworkConfig(), freedom)

        assert not result.valid
        assert "missing content coverage: structure.sections" in result.errors


def test_design_validator_skips_coverage_above_medium_freedom():
    features = FeatureModel(structure={"sections": [Section(tag="section", text="Source section")]})

    for freedom in ("high", "ultra", "madmax"):
        result = validate_design_spec(make_spec(), features, FrameworkConfig(), freedom)

        assert result.valid


def test_design_validator_accepts_dot_and_bracket_index_forms():
    features = FeatureModel(
        content={"headings": [Heading(level=1, text="Title")]},
        media={"images": [Image(src="a.png", alt="A"), Image(src="b.png", alt="B")]},
    )
    spec_data = make_spec().model_dump()
    spec_data["sections"][0]["components"] = [
        {"type": "heading", "purpose": "Title", "content_source": "content.headings.0"},
        {"type": "figure", "purpose": "Lead image", "content_source": "media.images[1]"},
    ]
    spec_data["interaction"]["components"] = []
    spec = DesignSpec.model_validate(spec_data)

    result = validate_design_spec(spec, features, FrameworkConfig(), content_freedom="madmax")

    assert result.valid, result.errors


def test_design_validator_rejects_out_of_range_dot_index():
    features = FeatureModel(media={"images": [Image(src="a.png", alt="A")]})
    spec_data = make_spec().model_dump()
    spec_data["sections"][0]["components"] = [
        {"type": "figure", "purpose": "Lead image", "content_source": "media.images.3"},
    ]
    spec_data["interaction"]["components"] = []
    spec = DesignSpec.model_validate(spec_data)

    result = validate_design_spec(spec, features, FrameworkConfig(), content_freedom="madmax")

    error = next(error for error in result.errors if error.startswith("invalid content_source: media.images.3"))
    assert "highest index is 0" in error, "the limit has to travel with the error, or retries guess"


def _spec_sourcing(path: str):
    spec_data = make_spec().model_dump()
    spec_data["sections"][0]["components"] = [
        {"type": "figure", "purpose": "Lead image", "content_source": path},
    ]
    spec_data["interaction"]["components"] = []
    return DesignSpec.model_validate(spec_data)


def test_an_out_of_range_index_reports_the_real_size():
    """The failure that killed two runs: [8] on a collection of 7."""
    features = FeatureModel(media={"images": [Image(src=f"{n}.png", alt=str(n)) for n in range(7)]})

    result = validate_design_spec(_spec_sourcing("media.images[8]"), features, FrameworkConfig(), content_freedom="madmax")

    assert not result.valid
    assert any("media.images holds 7 items, so its highest index is 6" in error for error in result.errors)


def test_an_index_on_an_empty_collection_says_it_is_empty():
    result = validate_design_spec(_spec_sourcing("media.images[0]"), FeatureModel(), FrameworkConfig(), content_freedom="madmax")

    assert any("media.images is empty and has no valid index" in error for error in result.errors)


def test_an_index_on_an_empty_collection_points_at_source_assets_when_present():
    """The failure that killed a run: no `<img>` in the page, but Logo.png sits in source_assets.assets."""
    from wra.core.models import AssetInfo

    features = FeatureModel(source_assets={"assets": [AssetInfo(path="Logo.png", kind="image")]})

    result = validate_design_spec(_spec_sourcing("media.images[0]"), features, FrameworkConfig(), content_freedom="madmax")

    assert any("the input's image files are at `source_assets.assets[0]`..`[0]`" in error for error in result.errors)


def test_an_index_under_an_unknown_collection_says_so():
    result = validate_design_spec(_spec_sourcing("content.nope[1]"), FeatureModel(), FrameworkConfig(), content_freedom="madmax")

    assert any("content.nope does not resolve either" in error for error in result.errors)


def test_a_path_without_an_index_gets_no_index_hint():
    result = validate_design_spec(_spec_sourcing("content.nope"), FeatureModel(), FrameworkConfig(), content_freedom="madmax")

    error = next(error for error in result.errors if error.startswith("invalid content_source: content.nope"))
    assert "highest index" not in error
    assert "content has keys: headings" in error


def test_design_validator_names_declared_types_on_invalid_interaction_target():
    features = FeatureModel(content={"headings": [Heading(level=1, text="Title")]})
    spec_data = make_spec().model_dump()
    spec_data["sections"][0]["components"] = [
        {"type": "heading", "purpose": "Title", "content_source": "content.headings"},
    ]
    spec_data["interaction"]["components"] = [{"target": "cta", "behavior": "hover lift"}]
    spec = DesignSpec.model_validate(spec_data)

    result = validate_design_spec(spec, features, FrameworkConfig(), content_freedom="madmax")

    assert "invalid interaction target: cta; declared component types are: heading" in result.errors


def test_resolve_path_rejects_methods_dunder_and_unicode_digits():
    features = FeatureModel(
        content={"headings": [Heading(level=1, text="Title")]},
        media={"images": [Image(src="a.png", alt="a")]},
    )

    assert _resolve_path(features, "content.headings[0].text") == "Title"
    assert _resolve_path(features, "media.images.0.src") == "a.png"
    assert _resolve_path(features, "model_dump") is None
    assert _resolve_path(features, "__class__") is None
    assert _resolve_path(features, "content.__str__") is None
    assert _resolve_path(features, "media.images.²") is None


def _records_features():
    def group(index, heading, items):
        return {
            "id": f"section{index}",
            "heading": heading,
            "records": [{"id": f"section{index}.{n}", "fields": fields} for n, fields in enumerate(items)],
        }

    project = [{"설명": "a"}, {"주요 기능": "b"}, {"기술": "c"}, {"저장소": "d"}]
    return FeatureModel(records=[
        group(0, "소개", [{"이름": "x"}]),
        group(1, "기술 스택", [{"백엔드": "y"}]),
        group(2, "DMW", project),
        group(3, "WRA", project),
        group(4, "Token Monitor", project),
        group(5, "학력", [{"영남대학교 정보통신공학과": "재학"}]),
        group(6, "수상", [{"text": "t"}]),
    ])


def _hint(path):
    result = validate_design_spec(_spec_sourcing(path), _records_features(), FrameworkConfig(), content_freedom="madmax")
    return next(error for error in result.errors if error.startswith(f"invalid content_source: {path}"))


def test_a_shifted_records_group_index_names_the_group_and_its_keys():
    error = _hint("records[5].records[0].fields.설명")

    assert 'records[5] is "학력"' in error
    assert "records[5].records[0].fields has keys: 영남대학교 정보통신공학과" in error
    assert 'field "설명" exists under records[2], records[3], records[4]' in error


def test_a_records_item_index_past_the_end_reports_the_size_and_field_homes():
    error = _hint("records[5].records[2].fields.기술")

    assert 'records[5] is "학력"' in error
    assert "records[5].records holds 1 item, so its highest index is 0" in error
    assert 'field "기술" exists under records[2], records[3], records[4]' in error


def test_a_field_cited_under_the_wrong_group_points_at_the_right_one():
    error = _hint("records[6].records[0].fields.영남대학교 정보통신공학과")

    assert 'records[6] is "수상"' in error
    assert "records[6].records[0].fields has keys: text" in error
    assert 'field "영남대학교 정보통신공학과" exists under records[5]' in error


def test_dotted_indexes_get_the_same_records_hint():
    error = _hint("records.5.records.0.fields.설명")

    assert 'records.5 is "학력"' in error
    assert 'field "설명" exists under records[2]' in error


def test_a_group_index_out_of_range_inside_a_nested_path_reports_the_size():
    error = _hint("records[9].records[0]")

    assert "records holds 7 items, so its highest index is 6" in error


def test_a_nested_path_through_an_empty_list_says_it_is_empty():
    result = validate_design_spec(_spec_sourcing("source_assets.assets[99].url"), FeatureModel(), FrameworkConfig(), content_freedom="madmax")

    error = next(error for error in result.errors if error.startswith("invalid content_source: source_assets.assets[99].url"))
    assert "source_assets.assets is empty and has no valid index" in error
    assert "-1" not in error
