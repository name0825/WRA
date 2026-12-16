import logging
import re
import unicodedata
from difflib import SequenceMatcher
from html.parser import HTMLParser

from wra.validator.tokens import extract_visible_text

logger = logging.getLogger(__name__)

DROPPED_DATE_PREFIX = "dropped source date"
MISPAIRED_DATE_PREFIX = "mispaired source date"

DateKey = tuple[int, int, int | None]

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_NAME = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9_./])(?P<ny>20\d{2})(?:\s*[.\-/]\s*(?P<nm>\d{1,2})\s*[.\-/]\s*(?P<nd>\d{1,2})|[.\-/](?P<nm2>\d{1,2}))(?!\d|[.\-/](?!20\d{2})\d)"
    r"|(?<!\d)(?P<ky>20\d{2})\s*년\s*(?P<km>\d{1,2})\s*월(?:\s*(?P<kd>\d{1,2})\s*일)?"
    rf"|(?<!\d)(?P<fd>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<fm>{_MONTH_NAME})\b\.?,?\s+(?P<fy>20\d{{2}})(?!\d)"
    rf"|(?<![A-Za-z])(?P<em>{_MONTH_NAME})\b\.?\s+(?:(?P<ed>\d{{1,2}})(?:st|nd|rd|th)?,?\s+)?(?P<ey>20\d{{2}})(?!\d)",
    re.IGNORECASE,
)


def _key(year: str, month: str, day: str | None) -> DateKey | None:
    month_number = _MONTHS.get(month[:3].lower()) if month.isalpha() else int(month)
    day_number = int(day) if day else None
    if month_number is None or not 1 <= month_number <= 12:
        return None
    if day_number is not None and not 1 <= day_number <= 31:
        return None
    return int(year), month_number, day_number


def _parse_dates(text: str) -> list[tuple[DateKey, str, tuple[int, int]]]:
    found = []
    normalized = unicodedata.normalize("NFKC", text)
    previous_end = -1
    for match in _DATE_RE.finditer(normalized):
        groups = match.groupdict()
        if groups["ny"] and match.start() and normalized[match.start() - 1] == "-" and previous_end != match.start() - 1:
            continue
        previous_end = match.end()
        if groups["ny"]:
            key = _key(groups["ny"], groups["nm"] or groups["nm2"], groups["nd"])
        elif groups["ky"]:
            key = _key(groups["ky"], groups["km"], groups["kd"])
        elif groups["fy"]:
            key = _key(groups["fy"], groups["fm"], groups["fd"])
        else:
            key = _key(groups["ey"], groups["em"], groups["ed"])
        if key is not None:
            found.append((key, " ".join(match.group(0).split()), match.span()))
    return found


def date_keys(text: str) -> list[DateKey]:
    return [key for key, _, _ in _parse_dates(text)]


def without_dates(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    spans = [span for _, _, span in _parse_dates(text)]
    for start, end in reversed(spans):
        normalized = normalized[:start] + " " + normalized[end:]
    return normalized


_OPEN_RANGE_TAIL_RE = re.compile(r"\s*(?:[~\-–—]|부터)\s*(?:현재|재직\s*중|재학\s*중|present|now|current)(?![가-힣A-Za-z])", re.IGNORECASE)


def _after_dot(text: str, end: int) -> int:
    return end + 1 if text[end:end + 1] == "." else end


def split_leading_date(text: str) -> tuple[str, str] | None:
    text = text.strip()
    if len(unicodedata.normalize("NFKC", text)) != len(text):
        return None
    dates = _parse_dates(text)
    if not dates or dates[0][2][0] != 0:
        return None
    end = _after_dot(text, dates[0][2][1])
    for _, _, (start, stop) in dates[1:]:
        if not _DATE_GAP_RE.match(text[end:start]):
            break
        end = _after_dot(text, stop)
    tail = _OPEN_RANGE_TAIL_RE.match(text, end)
    if tail:
        end = tail.end()
    rest = text[end:].lstrip(" :,|·/~-–—").strip()
    if not re.search(r"[A-Za-z가-힣]", without_dates(rest)):
        return None
    leading = _parse_dates(rest)
    if leading and leading[0][2][0] == 0:
        return None
    return text[:end], rest


def date_is_present(key: DateKey, present: list[DateKey]) -> bool:
    year, month, day = key
    return any(other[:2] == (year, month) and (day is None or other[2] == day) for other in present)


def find_dropped_dates(html: str, source_html: str, check_pairs: bool = True) -> list[str]:
    """Source dates the page no longer carries, compared by (year, month, day) rather than spelling.

    A month-only source date is satisfied by any date in that month; a full source
    date only by the same day. Each distinct source date needs at least one page
    date, so a source that repeats a date (a hidden duplicate menu) is not held to
    repeating it.
    """
    if not source_html or not source_html.strip():
        return []
    source_dates = _parse_dates(extract_visible_text(source_html))
    if not source_dates:
        return []
    spellings: dict[DateKey, str] = {}
    for key, spelling, _ in source_dates:
        spellings.setdefault(key, spelling)
    present = date_keys(extract_visible_text(html))

    findings = [
        f"{DROPPED_DATE_PREFIX}: '{spelling}' is in the source but not on the page"
        for key, spelling in spellings.items()
        if not date_is_present(key, present)
    ]
    if findings:
        logger.warning("Dropped source dates detected: %s", findings)
    if check_pairs:
        mispaired = find_mispaired_dates(html, source_html)
        if mispaired:
            logger.warning("Mispaired source dates detected: %s", mispaired)
        findings += mispaired
    return findings


_SKIP_TEXT_TAGS = frozenset({"script", "style", "template", "noscript"})
_VOID_TAGS = frozenset({"br", "hr", "img", "input", "meta", "link", "source", "wbr", "col", "area", "base", "embed", "param", "track"})
_DATE_GAP_RE = re.compile(r"^\s*(?:[~\-–—]|to|until|부터)?\s*$", re.IGNORECASE)
_WORD_MATCH_SHARE = 0.6
_PAGE_EVIDENCE_SHARE = 0.8
_WORD_SIMILARITY = 0.8
_SOURCE_ITEM_MAX_CHARS = 160
_PAGE_ITEM_MAX_CHARS = 600


class _EntryTree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pieces: list[str] = []
        self.owners: list[int] = []
        self.parents: list[int] = [-1]
        self.starts: list[int] = [0]
        self.ends: list[int | None] = [None]
        self._open: list[int] = [0]
        self._tags: list[str] = [""]
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            return
        self.parents.append(self._open[-1])
        self.starts.append(len(self.pieces))
        self.ends.append(None)
        self._open.append(len(self.parents) - 1)
        self._tags.append(tag)
        if tag in _SKIP_TEXT_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_TAGS:
            return
        for position in range(len(self._open) - 1, 0, -1):
            if self._tags[self._open[position]] == tag:
                for node in self._open[position:]:
                    self.ends[node] = len(self.pieces)
                    if self._tags[node] in _SKIP_TEXT_TAGS and self._skip_depth:
                        self._skip_depth -= 1
                del self._open[position:]
                return

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data.strip():
            self.pieces.append(data)
            self.owners.append(self._open[-1])

    def close(self) -> None:
        super().close()
        self.ends = [len(self.pieces) if end is None else end for end in self.ends]


def _date_group_count(text: str) -> int:
    normalized = unicodedata.normalize("NFKC", text)
    groups = 0
    previous_end: int | None = None
    for _, _, (start, end) in _parse_dates(text):
        if previous_end is None or not _DATE_GAP_RE.match(normalized[previous_end:start]):
            groups += 1
        previous_end = end
    return groups


def _words(text: str) -> list[str]:
    return [word for word in re.findall(r"\w+", unicodedata.normalize("NFKC", text).lower()) if not any(char.isdigit() for char in word)]


def _digit_runs(text: str) -> set[str]:
    return set(re.findall(r"\d+", without_dates(text)))


def _date_entries(html: str, max_chars: int, widen: bool = False) -> list[tuple[DateKey, str, str | None]]:
    tree = _EntryTree()
    tree.feed(html)
    tree.close()
    entries: list[tuple[DateKey, str, str | None]] = []
    for index, piece in enumerate(tree.pieces):
        dates = _parse_dates(piece)
        if not dates:
            continue
        item: str | None = None
        node = tree.owners[index]
        while node > 0:
            text = " ".join(tree.pieces[tree.starts[node]:tree.ends[node]])
            if _date_group_count(text) > 1:
                break
            candidate = " ".join(without_dates(text).split())
            if len(_words(candidate)) >= 2:
                item = None if len(candidate) > max_chars else candidate
                while widen and item is not None and tree.parents[node] > 0:
                    node = tree.parents[node]
                    wider_text = " ".join(tree.pieces[tree.starts[node]:tree.ends[node]])
                    wider = " ".join(without_dates(wider_text).split())
                    if _date_group_count(wider_text) > 1 or len(wider) > max_chars:
                        break
                    item = wider
                break
            node = tree.parents[node]
        entries.extend((key, spelling, item) for key, spelling, _ in dates)
    return entries


def _word_in(word: str, pool: set[str]) -> bool:
    if word in pool:
        return True
    for other in pool:
        if min(len(word), len(other)) >= 2 and (other.startswith(word) or word.startswith(other)):
            return True
        matcher = SequenceMatcher(None, word, other)
        if matcher.real_quick_ratio() >= _WORD_SIMILARITY and matcher.quick_ratio() >= _WORD_SIMILARITY and matcher.ratio() >= _WORD_SIMILARITY:
            return True
    return False


def _words_covered(item_words: list[str], text: str, share: float) -> bool:
    pool = set(_words(text))
    return sum(_word_in(word, pool) for word in item_words) >= share * len(item_words)


def _item_matches(item: str, entry_text: str) -> bool:
    return _digit_runs(item) <= _digit_runs(entry_text) and _words_covered(_words(item), entry_text, _WORD_MATCH_SHARE)


def find_mispaired_dates(html: str, source_html: str) -> list[str]:
    """Source dates still on the page but no longer in the same entry as their item text."""
    if not source_html or not source_html.strip():
        return []
    source_entries: dict[tuple[DateKey, str], str] = {}
    spellings: dict[tuple[DateKey, str], str] = {}
    for key, spelling, item in _date_entries(source_html, _SOURCE_ITEM_MAX_CHARS):
        if item is not None and len(_words(item)) >= 2:
            source_entries.setdefault((key, item), item)
            spellings.setdefault((key, item), spelling)
    if not source_entries:
        return []
    page_entries = _date_entries(html, _PAGE_ITEM_MAX_CHARS, widen=True)
    page_text = extract_visible_text(html)
    findings = []
    for (key, item), spelling in spellings.items():
        candidates = [entry_item for page_key, _, entry_item in page_entries if date_is_present(key, [page_key])]
        if not candidates or any(entry_item is None or _item_matches(item, entry_item) for entry_item in candidates):
            continue
        if _words_covered(_words(item), page_text, _PAGE_EVIDENCE_SHARE):
            findings.append(f"{MISPAIRED_DATE_PREFIX}: '{spelling}' should go with '{item[:60]}'")
    if findings:
        logger.debug("Mispaired source dates: %s", findings)
    return findings
