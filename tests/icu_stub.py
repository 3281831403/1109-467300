"""Pure-Python stand-in for PyICU transliteration, for tests only.

The native ICU libraries that PyICU links against are not loadable in this
environment, so ``import icu`` fails and with it all of ``normality``. This
module implements just enough of the ``icu.Transliterator`` API for normality
to work: the ``Any-Latin`` script transliteration (Cyrillic and Greek tables)
plus the ASCII fold (NFKD, nonspacing-mark removal, a handful of Latin
letters without decompositions, symbol removal).

Anything not covered (e.g. CJK) falls through to normality's own
``encode("ascii", "replace")`` fallback, exactly like an unknown ICU output
would. It is only installed by ``tests/conftest.py`` when the real ``icu``
module cannot be imported.
"""

import unicodedata

# Scientific transliteration, matching ICU's Cyrillic-Latin for the
# characters exercised by the test-suite.
CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "ë",
    "ж": "ž", "з": "z", "и": "i", "й": "j", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "č", "ш": "š", "щ": "šč",
    "ъ": "ʺ", "ы": "y", "ь": "ʹ", "э": "è", "ю": "ju", "я": "ja",
    "і": "i", "ї": "ï", "є": "ê", "ґ": "g",
}

GREEK = {
    "α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i",
    "θ": "th", "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x",
    "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "y",
    "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o",
    "ά": "á", "έ": "é", "ή": "í", "ί": "í", "ό": "ó", "ύ": "ý", "ώ": "ó",
    "ϊ": "i", "ϋ": "y", "ΐ": "í", "ΰ": "ý",
}

# Latin letters that have no NFKD decomposition, plus modifier letters that
# ICU's Latin-ASCII folds to quotes.
LATIN_SPECIAL = {
    "ə": "a", "ı": "i", "ł": "l", "đ": "d", "ð": "d", "þ": "th",
    "æ": "ae", "œ": "oe", "ø": "o", "ß": "ss", "ŋ": "n", "ħ": "h",
    "ʹ": "'", "ʺ": '"',
}


def _with_uppercase(table):
    full = dict(table)
    for char, repl in table.items():
        upper = char.upper()
        if upper != char and upper not in full:
            full[upper] = repl.upper() if len(repl) == 1 else repl.capitalize()
    return full


ANY_LATIN = _with_uppercase({**CYRILLIC, **GREEK})
LATIN_SPECIAL = _with_uppercase(LATIN_SPECIAL)
LATIN_SPECIAL["ẞ"] = "SS"


def _any_latin(text):
    return "".join(ANY_LATIN.get(char, char) for char in text)


def _ascii_transform(text):
    # Any-Latin; NFKD; [:Nonspacing Mark:] Remove; Latin-ASCII
    text = _any_latin(text)
    text = unicodedata.normalize("NFKD", text)
    chars = []
    for char in text:
        if unicodedata.combining(char):
            continue
        for folded in LATIN_SPECIAL.get(char, char):
            if unicodedata.category(folded).startswith("S"):
                continue
            chars.append(folded)
    return "".join(chars)


class Transliterator:
    """Minimal drop-in for ``icu.Transliterator``."""

    def __init__(self, transform_id):
        self.transform_id = transform_id

    @classmethod
    def createInstance(cls, transform_id):
        return cls(transform_id)

    def transliterate(self, text):
        if "Latin-ASCII" in self.transform_id:
            return _ascii_transform(text)
        return _any_latin(text)
