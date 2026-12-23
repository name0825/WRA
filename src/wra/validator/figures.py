import logging
import re
from decimal import Decimal

from wra.validator.brief_facts import _MAX_FINDINGS, _URL_RE, _blocks
from wra.validator.dates import without_dates
from wra.validator.quantities import _NUMBER, _PARTICLES, _number_key

logger = logging.getLogger(__name__)

INVENTED_FIGURE_PREFIX = "invented figure"

_SCALES = {"백": 100, "천": 1_000, "만": 10_000, "억": 100_000_000}
_SCALE = "(?:[천만억]|백(?!엔드))"
_AMOUNT = rf"(?:(?:{_NUMBER})\s?{_SCALE}+\s?)*(?:{_NUMBER})(?:\s?{_SCALE}+)?"
_RANGE = rf"(?P<first>{_AMOUNT})(?:\s?[-–—~]\s?(?P<second>{_AMOUNT}))?"
_COUNT_UNITS = frozenset({"배", "명", "건"})
_MIN_COUNT = 100
_FIGURE_RE = re.compile(
    rf"(?<![A-Za-z0-9_.,/#=])(?<![A-Za-z0-9]-){_RANGE}\s?"
    r"(?P<unit>%|(?:[KMGT]B|ms|fps|[MG]?Hz)(?![A-Za-z])|원|회|배|명|건)"
)
_BRIEF_NUMBER_RE = re.compile(_RANGE)
_SECONDS_RE = re.compile(rf"(?P<number>{_NUMBER})\s?(?:초|s(?:ec(?:onds?)?)?(?![A-Za-z]))")
_TERM_RE = re.compile(rf"(?P<number>{_NUMBER})\s?(?P<scales>[백천만억]*)")
_HIDDEN_RE = re.compile(r"<(svg|pre|code|kbd|samp)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_KOREAN_FOLLOWERS = _PARTICLES + "로나여였인"
_CONTEXT_CHARS = 40


def _values(match: re.Match[str]) -> list[str]:
    amounts = [_TERM_RE.findall(amount) for amount in (match.group("first"), match.group("second")) if amount]
    if len(amounts) == 2 and not amounts[0][-1][1]:
        amounts[0][-1] = (amounts[0][-1][0], amounts[1][-1][1])
    values = []
    for terms in amounts:
        total = Decimal(0)
        for number, scales in terms:
            value = Decimal(number.replace(",", ""))
            for scale in scales:
                value *= _SCALES[scale]
            total += value
        values.append(_number_key(str(total)))
    return values


def _is_other_word(text: str, match: re.Match[str]) -> bool:
    following = text[match.end() : match.end() + 1]
    return match.group("unit")[-1] in "원회배명건" and "가" <= following <= "힣" and following not in _KOREAN_FOLLOWERS


def _context(blocks: list[str], index: int, text: str, match: re.Match[str]) -> str:
    before = text[: match.start()].strip(" :|·,()+-")
    after = text[match.end() :].strip(" :|·,()+-")
    nearby = before[-_CONTEXT_CHARS:] or after[:_CONTEXT_CHARS]
    if not nearby and index:
        nearby = blocks[index - 1][-_CONTEXT_CHARS:]
    return nearby.strip()


def find_invented_figures(html: str, brief: str) -> list[str]:
    """Measurement and achievement figures in the page's visible text whose value the brief never states."""
    if not brief or not brief.strip():
        return []
    stated = without_dates(_URL_RE.sub(" ", brief))
    known = {value for match in _BRIEF_NUMBER_RE.finditer(stated) for value in _values(match)}
    known_ms = {_number_key(match.group("number"), 1000) for match in _SECONDS_RE.finditer(stated)}
    blocks = _blocks(_HIDDEN_RE.sub(" ", html))
    findings: dict[tuple[str, str], str] = {}
    for index, block in enumerate(blocks):
        text = without_dates(_URL_RE.sub(" ", block))
        for match in _FIGURE_RE.finditer(text):
            unit = match.group("unit")
            if _is_other_word(text, match) or (unit in ("원", "회") and not set("만억") & set(match.group(0))):
                continue
            for value in _values(match):
                if Decimal(value) == 0 or value in known or (unit == "ms" and value in known_ms):
                    continue
                if (unit == "%" and value == "100") or (unit in _COUNT_UNITS and Decimal(value) < _MIN_COUNT):
                    continue
                nearby = _context(blocks, index, text, match)
                label = f" ({nearby})" if nearby else ""
                findings.setdefault((value, unit), f'{INVENTED_FIGURE_PREFIX}: "{match.group(0)}"{label} is not in the brief; remove it or replace it with something the brief states')
    result = list(findings.values())[:_MAX_FINDINGS]
    if result:
        logger.warning("Invented figures detected: %s", result)
    return result
