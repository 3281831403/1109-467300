"""GTIN recognition for the batch reconciliation.

The forecast batches in this project use three supplier qualifier codes with
fixed original widths:

* ``UP`` -> 12 digits (UPC-A)
* ``EN`` -> 13 digits (EAN-13)
* ``UK`` -> 14 digits (GTIN-14)

A code is only trusted after its GS1 mod-10 check digit validates **in its
original width**.  Valid codes are then compared at the common 14-digit
canonical form (left zero padding), so a 12-digit UPC-A and its 13-digit
EAN-13 writing of the same item collapse to one identity while a genuinely
different 14-digit packaging code stays separate.

The module never converts a barcode to an ``int``: leading zeros are part of
the original element and must survive every step.
"""

from __future__ import annotations

from dataclasses import dataclass

CANONICAL_WIDTH = 14

#: Original digit width约定 for each LIN product-id qualifier in this batch.
QUALIFIER_WIDTHS: dict[str, int] = {
    "UP": 12,
    "EN": 13,
    "UK": 14,
}


def gs1_check_digit(payload: str) -> int:
    """Return the GS1 mod-10 check digit for all digits except the last.

    Weights are applied from the rightmost payload digit with 3 then 1
    alternating (the digit adjacent to the check position carries weight 3).
    """

    if not payload.isdigit():
        raise ValueError(f"GTIN payload must be digits only, got {payload!r}")

    total = 0
    for position, char in enumerate(reversed(payload)):
        weight = 3 if position % 2 == 0 else 1
        total += int(char) * weight
    return (10 - total % 10) % 10


def check_digit_valid(code: str) -> bool:
    """Validate the trailing GS1 mod-10 check digit of a full code."""

    if not code or not code.isdigit() or len(code) < 2:
        return False
    return gs1_check_digit(code[:-1]) == int(code[-1])


def canonical_gtin14(code: str) -> str:
    """Left-pad a valid-width code to the 14-digit canonical GTIN form."""

    if not code.isdigit():
        raise ValueError(f"cannot canonicalize non-digit code {code!r}")
    if len(code) > CANONICAL_WIDTH:
        raise ValueError(f"code {code!r} longer than canonical width {CANONICAL_WIDTH}")
    return code.zfill(CANONICAL_WIDTH)


@dataclass(frozen=True)
class GtinVerdict:
    """Result of recognizing one original qualifier/id element."""

    qualifier: str
    raw: str
    expected_width: int | None
    actual_width: int
    width_matches_convention: bool
    check_digit: str | None
    check_valid: bool
    canonical: str | None
    identity_key: str | None
    reason: str

    @property
    def accepted(self) -> bool:
        """True only when width convention and check digit both pass."""

        return (
            self.width_matches_convention
            and self.check_valid
            and self.canonical is not None
            and self.identity_key is not None
        )


def recognize(qualifier: str, raw: str, convention: dict[str, int] | None = None) -> GtinVerdict:
    """Recognize a single ``(LIN qualifier, element)`` pair.

    Bad check codes and width mismatches are reported in place; they never
    raise and never borrow validity from a sibling code.
    """

    widths = convention or QUALIFIER_WIDTHS
    qualifier_key = qualifier.strip().upper()
    expected = widths.get(qualifier_key)
    actual = len(raw) if raw else 0
    digits_only = bool(raw) and raw.isdigit()
    width_ok = expected is not None and actual == expected and digits_only

    check_digit = raw[-1] if digits_only else None
    check_ok = digits_only and check_digit_valid(raw)

    canonical = None
    identity_key = None
    reasons: list[str] = []

    if expected is None:
        reasons.append(f"qualifier {qualifier!r} is not a barcode width qualifier in this batch")
    if not digits_only:
        reasons.append("element is not all digits")
    elif expected is not None and actual != expected:
        reasons.append(
            f"{qualifier_key} expects {expected} digits by original width, found {actual}"
        )
    if digits_only and not check_ok:
        expected_check = gs1_check_digit(raw[:-1]) if len(raw) >= 2 else None
        reasons.append(
            f"GS1 mod-10 check invalid: trailing {raw[-1]} but computed {expected_check}"
        )

    if width_ok and check_ok:
        canonical = canonical_gtin14(raw)
        identity_key = f"GTIN14:{canonical}"
    elif check_ok and digits_only and len(raw) <= CANONICAL_WIDTH:
        # Width convention mismatch but check itself is structurally valid;
        # keep the canonical attempt only for diagnostics, never as accepted.
        canonical = canonical_gtin14(raw)

    return GtinVerdict(
        qualifier=qualifier_key,
        raw=raw,
        expected_width=expected,
        actual_width=actual,
        width_matches_convention=width_ok,
        check_digit=check_digit,
        check_valid=check_ok,
        canonical=canonical,
        identity_key=identity_key,
        reason="; ".join(reasons),
    )
