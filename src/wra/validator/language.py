import re

from wra.validator.tokens import extract_visible_text

_CODE_RE = re.compile(r"<(code|pre)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_URL_OR_EMAIL_RE = re.compile(r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_MIN_LETTERS = 200
_KO_INFERENCE_SHARE = 0.3
_KO_DRIFT_SHARE = 0.15
_EN_DRIFT_SHARE = 0.5
_EN_INFERENCE_LATIN_SHARE = 0.8
_EN_INFERENCE_HANGUL_SHARE = 0.02
_EN_INFERENCE_WORD_SHARE = 0.1
_EN_FUNCTION_WORDS = frozenset("the and of to is are was were for with on at by from this that these we our you your i my it its be have has will can not".split())
_WORD_RE = re.compile(r"[^\W\d_]+")


def _is_hangul(char: str) -> bool:
    return "가" <= char <= "힣" or "ㄱ" <= char <= "ㆎ"


def _is_latin(char: str) -> bool:
    return ("a" <= char <= "z") or ("A" <= char <= "Z")


def _script_counts(text: str) -> tuple[int, int, int]:
    hangul = latin = letters = 0
    for char in text:
        if not char.isalpha():
            continue
        letters += 1
        if _is_hangul(char):
            hangul += 1
        elif _is_latin(char):
            latin += 1
    return hangul, latin, letters


def infer_language(text: str) -> str | None:
    """`ko` when Hangul is a real share of the letters, `en` when Latin dominates with no Hangul and the words read as English, else None."""
    hangul, latin, letters = _script_counts(text)
    if not letters:
        return None
    if hangul / letters >= _KO_INFERENCE_SHARE:
        return "ko"
    if latin / letters >= _EN_INFERENCE_LATIN_SHARE and hangul / letters < _EN_INFERENCE_HANGUL_SHARE and _reads_as_english(text):
        return "en"
    return None


def _reads_as_english(text: str) -> bool:
    words = _WORD_RE.findall(text.lower())
    return bool(words) and sum(word in _EN_FUNCTION_WORDS for word in words) / len(words) >= _EN_INFERENCE_WORD_SHARE


def output_language_rule(language: str) -> str:
    return (
        f"Output language is fixed to `{language}`: every heading, paragraph, list item, button label, alt text and aria-label is written in it; "
        f"never translate the brief; names, URLs and technical terms stay as written; `<html lang=\"{language}\">`."
    )


def find_language_drift(html: str, language: str | None) -> list[str]:
    """Flag a page whose body text is written in a different script than the expected language."""
    if not language:
        return []
    expected = language.strip().lower()[:2]
    if expected not in ("ko", "en"):
        return []
    text = _URL_OR_EMAIL_RE.sub(" ", extract_visible_text(_CODE_RE.sub(" ", html)))
    hangul, _, letters = _script_counts(text)
    if letters < _MIN_LETTERS:
        return []
    share = hangul / letters
    if expected == "ko" and share < _KO_DRIFT_SHARE:
        return ["output language drifted: expected ko, page is mostly Latin"]
    if expected == "en" and share > _EN_DRIFT_SHARE:
        return ["output language drifted: expected en, page is mostly Hangul"]
    return []
