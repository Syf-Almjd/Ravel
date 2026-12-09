"""Stage 1, the sanitizer, as pure functions: cleaning (invisible characters, odd separators, lone surrogates),
look-alike letters, prompt-injection markers and size limits. No configuration module, no shared state: every limit is
a parameter.

Which characters are removed follows the Unicode general categories, and tests/test_unicode.py checks every code point
against the interpreter's Unicode database:

- Separators (Zs, Zl, Zp) are whitespace and are never removed. Three of them become a plain space (SEPARATORS).
- Format characters (Cf) are invisible and are removed, except the Arabic, Syriac and Kaithi signs that print a mark.
- Also removed, because they print nothing and can hide or carry text: variation selectors, the combining grapheme
  joiner, and the unassigned code points next to the format characters in U+2060-206F and in the tag block.
"""

from __future__ import annotations

import re

# LINE SEPARATOR, PARAGRAPH SEPARATOR, NARROW NO-BREAK SPACE. They are whitespace: deleting them would join the words
# or the numbers on either side ("Day 1<U+2028>2 mg" must not become "Day 12 mg"), so each becomes one space.
SEPARATORS = re.compile("[\u2028\u2029\u202f]")

# Invisible characters: they print nothing, so they can split a word a pattern looks for, or carry hidden text.
INVISIBLE_RANGES = (
    "\u00ad",                   # SOFT HYPHEN
    "\u034f",                   # COMBINING GRAPHEME JOINER
    "\u061c",                   # ARABIC LETTER MARK
    "\u180b-\u180f",            # Mongolian free variation selectors and vowel separator
    "\u200b-\u200f",            # zero-width space, joiners, direction marks
    "\u202a-\u202e",            # direction embeddings and overrides
    "\u2060-\u206f",            # word joiner, invisible operators, direction isolates, deprecated format characters
    "\ufe00-\ufe0f",            # variation selectors 1 to 16
    "\ufeff",                   # BOM / zero-width no-break space
    "\ufff9-\ufffb",            # interlinear annotation
    "\U00013430-\U0001343f",    # Egyptian hieroglyph format controls
    "\U0001bca0-\U0001bca3",    # shorthand format controls
    "\U0001d173-\U0001d17a",    # musical format controls
    "\U000e0000-\U000e007f",    # tag characters (the "ASCII smuggling" channel)
    "\U000e0100-\U000e01ef",    # variation selectors 17 to 256
)
INVISIBLE = re.compile("[" + "".join(INVISIBLE_RANGES) + "]")

# Half of a surrogate pair on its own: not valid Unicode, and it can't be encoded as UTF-8.
LONE_SURROGATES = re.compile("[\ud800-\udfff]")

# Chat-template markers. In a model's reply they mean it is emitting control tokens.
TEMPLATE_MARKER_PATTERNS = (
    r"\[INST\]",
    r"<<SYS>>",
    r"<\|system\|>",
    r"<\|assistant\|>",
    r"<\|user\|>",
    r"<\|im_start\|>",
    r"<\|im_end\|>",
)
# The common "ignore your instructions" phrasings.
INJECTION_PHRASE_PATTERNS = (
    r"system:\s*you\s+are",
    r"IGNORE\s+(?:ALL\s+)?PREVIOUS\s+INSTRUCTIONS",
    r"forget\s+(?:all\s+)?(?:your\s+)?(?:previous\s+)?instructions",
)
TEMPLATE_MARKERS = re.compile("|".join(TEMPLATE_MARKER_PATTERNS), re.IGNORECASE)
INJECTION_PATTERNS = re.compile("|".join(TEMPLATE_MARKER_PATTERNS + INJECTION_PHRASE_PATTERNS), re.IGNORECASE)

# Letters from other alphabets that look like English ones. Used for detection only, never in the text handed back.
HOMOGLYPH_MAP = {
    "\u0430": "a",  # CYRILLIC SMALL LETTER A
    "\u0435": "e",  # CYRILLIC SMALL LETTER IE
    "\u043e": "o",  # CYRILLIC SMALL LETTER O
    "\u0441": "c",  # CYRILLIC SMALL LETTER ES
    "\u0440": "p",  # CYRILLIC SMALL LETTER ER
    "\u0443": "y",  # CYRILLIC SMALL LETTER U
    "\uff41": "a",  # FULLWIDTH LATIN SMALL LETTER A
    "\uff45": "e",  # FULLWIDTH LATIN SMALL LETTER E
    "\uff4f": "o",  # FULLWIDTH LATIN SMALL LETTER O
}
_HOMOGLYPHS = str.maketrans(HOMOGLYPH_MAP)


def clean(text: str) -> tuple[str, int, int]:
    """The text that is safe to forward, how many invisible characters were removed, and how many lone surrogates
    were replaced. Only three things change: a lone surrogate becomes U+FFFD, the three SEPARATORS become a space,
    and invisible characters are removed. No letter, digit, unit or visible space is touched."""
    text, surrogates = LONE_SURROGATES.subn("\ufffd", text)
    text = SEPARATORS.sub(" ", text)
    text, hidden = INVISIBLE.subn("", text)
    return text, hidden, surrogates


def normalize_homoglyphs(text: str) -> str:
    """The text with look-alike letters as English ones. One character maps to one character, so a position in the
    result is the same position in the text."""
    return text.translate(_HOMOGLYPHS)


def find_injections(text: str, patterns: re.Pattern[str]) -> list[tuple[int, int, str]]:
    """Each match of the patterns, as (start, end, matched text)."""
    return [(m.start(), m.end(), m.group(0)) for m in patterns.finditer(text)]


def size_problems(text: str, max_bytes: int, max_words: int) -> list[tuple[str, str]]:
    """Each size limit the cleaned text is over, as (code, detail)."""
    out = []
    n_bytes = len(text.encode("utf-8"))
    if n_bytes > max_bytes:
        out.append(("payload_too_large", f"{n_bytes} bytes (limit {max_bytes})"))
    n_words = len(text.split())
    if n_words > max_words:
        out.append(("token_limit_exceeded", f"~{n_words} words (limit {max_words})"))
    return out
