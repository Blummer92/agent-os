"""Shared confusable folding and digest-shape checks for CKR6 text.

Two layers fold untrusted text before judging it, and they must fold
it the same way or a forgery one layer catches slips past the other:

- ``ckr6_guidance_coding_session`` detects forged relay delimiters in
  relayed model output (extra/missing spaces, lowercase, en/fullwidth
  dashes, NBSP, Cyrillic/Greek lookalikes, a zero-width space inside,
  words split across lines).
- ``ckr6_applied_evidence`` normalizes QA producer identities, so
  "Wоrker" (Cyrillic о), fullwidth "ｗｏｒｋｅｒ", and "work\\u200ber"
  are still the worker and never count as independent QA.

This module is the one definition of that fold. It is detection
only: callers judge the folded copy and insert/record the original
text verbatim.

``fold_confusables`` step by step, in order:

1. NFKC normalization (fullwidth forms become ASCII, etc.).
2. Invisible characters stripped (zero-width space/joiner/non-joiner,
   word joiner, BOM, soft hyphen).
3. Cyrillic/Greek homoglyphs folded to their Latin lookalikes.
4. Unicode dashes folded to ``-`` and Unicode spaces folded to `` ``.
5. Case folded.

That is exactly the guidance session's former delimiter-check fold.
The evidence producer fold formerly stopped after step 3 and then
collapsed every run of non-``[a-z0-9]`` to ``-``; steps 4-5 do not
change its result, because a folded dash/space is a non-alphanumeric
separator exactly like the unfolded character, and case folding
happened there too, after the same translations.
"""
from __future__ import annotations

import unicodedata

# The shared digest itself lives in the model-gateway contract; it is
# re-exported here so a caller that folds and then digests needs one
# import. This is that implementation, not a second one.
from .ckr6_model_gateway.contract import sha256_text
from .ckr6_refused import Ckr6Refused

INVISIBLE = dict.fromkeys(
    map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
HOMOGLYPHS = str.maketrans({
    # Cyrillic lookalikes -> Latin.
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H",
    "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X", "а": "a",
    "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    # Greek lookalikes -> Latin.
    "Α": "A", "Β": "B", "Ε": "E", "Η": "H", "Ι": "I", "Κ": "K",
    "Μ": "M", "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Χ": "X",
    "Ζ": "Z", "α": "a", "ε": "e", "ι": "i", "κ": "k", "ν": "v",
    "ο": "o", "ρ": "p", "τ": "t", "χ": "x", "υ": "u", "ω": "w",
})
DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
SPACES = dict.fromkeys(
    map(ord, "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
             "\u2007\u2008\u2009\u200a\u202f\u205f\u3000"), " ")

# Underscore aliases: the names these tables had in the modules that
# used to define them, kept so existing references keep resolving.
_INVISIBLE = INVISIBLE
_HOMOGLYPHS = HOMOGLYPHS
_DASHES = DASHES
_SPACES = SPACES

_HEX64 = frozenset("0123456789abcdef")


def fold_confusables(text: str) -> str:
    """Fold ``text`` for forgery/identity detection; see module docstring."""
    folded = unicodedata.normalize("NFKC", text)
    folded = folded.translate(INVISIBLE).translate(HOMOGLYPHS)
    folded = folded.translate(DASHES).translate(SPACES)
    return folded.casefold()


def is_sha256_hex(value: object) -> bool:
    """True only for an exact ``str`` of 64 lowercase hex characters.

    Exact type, not ``isinstance``: a ``str`` subclass, an uppercase
    digest, or a bounded-but-not-hex field is not a sha256 digest.
    """
    return (
        type(value) is str
        and len(value) == 64
        and set(value) <= _HEX64
    )


__all__ = [
    "Ckr6Refused",
    "DASHES",
    "HOMOGLYPHS",
    "INVISIBLE",
    "SPACES",
    "fold_confusables",
    "is_sha256_hex",
    "sha256_text",
]
