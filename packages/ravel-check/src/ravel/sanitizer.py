"""Stage 1, the sanitizer, as pure functions: cleaning (invisible characters, blank fillers, odd separators, lone
surrogates), look-alike letters, prompt-injection markers and size limits. No configuration module, no shared state:
every limit is a parameter.

Which characters are removed follows Unicode, and tests/test_unicode.py checks every code point against the
interpreter's Unicode database:

- Separators (Zs, Zl, Zp) are whitespace and are never removed. Three of them become a plain space (SEPARATORS).
- Every code point with the Default_Ignorable_Code_Point property is invisible and is removed (or, for the blank
  fillers among them, becomes a space). So are the format characters (Cf) that property leaves out, except the Arabic,
  Syriac and Kaithi signs that print a mark.
"""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from typing import NamedTuple

# LINE SEPARATOR, PARAGRAPH SEPARATOR, NARROW NO-BREAK SPACE. They are whitespace: deleting them would join the words
# or the numbers on either side ("Day 1<U+2028>2 mg" must not become "Day 12 mg"), so each becomes one space.
SEPARATORS = re.compile("[\u2028\u2029\u202f]")

# Characters that print as a blank the width of a letter: the Hangul fillers and the blank Braille pattern. A reader
# sees a space, so each becomes one space ("Day 1<U+3164>2 mg" must not become "Day 12 mg" either).
FILLERS = re.compile("[\u115f\u1160\u3164\uffa0\u2800]")

# Default_Ignorable_Code_Point, as DerivedCoreProperties.txt of Unicode 16.0.0 lists it (17.0.0 lists the same), less
# the four Hangul fillers above. These print nothing, so they can split a word a pattern looks for, or carry hidden
# text. The property includes code points that are not assigned yet, so a character added there later is covered.
DEFAULT_IGNORABLE_RANGES = (
    "\u00ad",                   # SOFT HYPHEN
    "\u034f",                   # COMBINING GRAPHEME JOINER
    "\u061c",                   # ARABIC LETTER MARK
    "\u17b4-\u17b5",            # Khmer inherent vowels
    "\u180b-\u180f",            # Mongolian free variation selectors and vowel separator
    "\u200b-\u200f",            # zero-width space, joiners, direction marks
    "\u202a-\u202e",            # direction embeddings and overrides
    "\u2060-\u206f",            # word joiner, invisible operators, direction isolates, deprecated format characters
    "\ufe00-\ufe0f",            # variation selectors 1 to 16
    "\ufeff",                   # BOM / zero-width no-break space
    "\ufff0-\ufff8",            # unassigned, reserved as ignorable
    "\U0001bca0-\U0001bca3",    # shorthand format controls
    "\U0001d173-\U0001d17a",    # musical format controls
    "\U000e0000-\U000e0fff",    # tag characters (the "ASCII smuggling" channel), variation selectors 17 to 256,
                                # and the unassigned rest of that block
)
# Format characters (Cf) that are not default-ignorable but print nothing either.
OTHER_INVISIBLE_RANGES = (
    "\ufff9-\ufffb",            # interlinear annotation
    "\U00013430-\U0001343f",    # Egyptian hieroglyph format controls
)
INVISIBLE = re.compile("[" + "".join(DEFAULT_IGNORABLE_RANGES + OTHER_INVISIBLE_RANGES) + "]")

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


class Cleaned(NamedTuple):
    text: str        # safe to forward
    views: tuple[tuple[str, Callable[[int], int]], ...]  # what detection reads, each with its map to a place in text
    hidden: int      # invisible characters removed
    fillers: int     # blank fillers replaced with a space
    surrogates: int  # lone surrogates replaced with U+FFFD


def clean(text: str) -> Cleaned:
    """The text that is safe to forward, and the views of it that detection reads.

    In the text only four things change: a lone surrogate becomes U+FFFD, the three SEPARATORS and the FILLERS become
    a space, and invisible characters are removed. No letter, digit, unit or visible space is touched.

    An invisible character or a filler can be written inside a word ("ig<U+200B>nore") or in place of a space
    ("ignore<U+200B>all"), so detection reads the text with all of them removed, with each one as a space, and as it
    is forwarded. With none in the text the three are the same and there is one view."""
    raw, surrogates = LONE_SURROGATES.subn("\ufffd", text)
    raw = SEPARATORS.sub(" ", raw)
    hidden_at = [m.start() for m in INVISIBLE.finditer(raw)]
    filler_at = [m.start() for m in FILLERS.finditer(raw)]
    cleaned = FILLERS.sub(" ", INVISIBLE.sub("", raw))
    if not hidden_at and not filler_at:
        return Cleaned(cleaned, ((cleaned, int),), 0, 0, surrogates)

    def from_raw(i: int) -> int:  # the cleaned text lacks the invisible characters before position i
        return i - bisect_left(hidden_at, i)

    # Where each removed character would stand in the joined view, which lacks all of them.
    gaps = [at - n for n, at in enumerate(sorted(hidden_at + filler_at))]
    joined = FILLERS.sub("", INVISIBLE.sub("", raw))
    split = FILLERS.sub(" ", INVISIBLE.sub(" ", raw))
    views = ((joined, lambda i: from_raw(i + bisect_right(gaps, i))), (split, from_raw), (cleaned, int))
    return Cleaned(cleaned, views, len(hidden_at), len(filler_at), surrogates)


def normalize_homoglyphs(text: str) -> str:
    """The text with look-alike letters as English ones. One character maps to one character, so a position in the
    result is the same position in the text."""
    return text.translate(_HOMOGLYPHS)


def find_injections(text: str, patterns: re.Pattern[str]) -> list[tuple[int, int, str]]:
    """Each match of the patterns, as (start, end, matched text)."""
    return [(m.start(), m.end(), m.group()) for m in patterns.finditer(text)]


def size_problems(text: str, max_bytes: int, max_words: int) -> list[tuple[str, str]]:
    """Each size limit the cleaned text is over, as (code, detail). Bytes are UTF-8 bytes."""
    out = []
    n_bytes = len(text.encode())
    if n_bytes > max_bytes:
        out.append(("payload_too_large", f"{n_bytes} bytes (limit {max_bytes})"))
    n_words = len(text.split())
    if n_words > max_words:
        out.append(("token_limit_exceeded", f"~{n_words} words (limit {max_words})"))
    return out
