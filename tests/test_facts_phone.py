from wra.core.models import BusinessInfo, FeatureModel
from wra.validator.facts import find_missing_business_facts


def _missing(html: str, phone: str = "02-123-4567") -> list[str]:
    return find_missing_business_facts(html, FeatureModel(business=BusinessInfo(phone=[phone])))


def test_a_phone_is_not_found_inside_a_longer_number() -> None:
    assert _missing("<p>02-1234-5678</p>") != []
    assert _missing("<p>02-123-4567</p>") == []


def test_a_phone_is_not_found_across_separate_numbers() -> None:
    assert _missing("<p>1-02-123-4567-9</p>") != []


def test_svg_viewbox_digits_do_not_make_a_phone_present() -> None:
    assert _missing('<svg viewBox="0 0 21 23456 7"><path d="M021234567"/></svg>') != []


def test_a_tel_href_still_counts() -> None:
    assert _missing('<a href="tel:021234567">call</a>') == []
