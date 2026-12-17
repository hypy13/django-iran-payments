"""Validation and normalization helpers for Iranian payment primitives."""

from __future__ import annotations

import re

_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_digits(value: str) -> str:
    """Convert Persian and Arabic-Indic digits to ASCII digits."""
    return str(value or "").translate(_DIGIT_TRANSLATION)


def clean_card_number(value: str) -> str:
    """Strip whitespace and separators from a card number."""
    normalized = normalize_digits(value)
    return re.sub(r"[\s\-_]+", "", normalized).strip()


def validate_iran_card_number(value: str) -> str:
    """Validate a 16-digit Iranian bank card number using the Luhn algorithm."""
    digits = clean_card_number(value)
    if not re.fullmatch(r"\d{16}", digits):
        raise ValueError("شماره کارت بانکی باید ۱۶ رقم معتبر باشد.")

    total = 0
    for idx, ch in enumerate(digits):
        num = int(ch)
        if idx % 2 == 0:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    if total % 10 != 0:
        raise ValueError("شماره کارت بانکی نامعتبر است (خطای کنترلی).")
    return digits


def format_card_number(value: str) -> str:
    """Format a 16-digit card number in readable 4-digit groups."""
    digits = clean_card_number(value)
    if len(digits) != 16:
        return digits
    return "-".join(digits[i : i + 4] for i in range(0, 16, 4))


def validate_iran_iban(value: str) -> str:
    """Validate a 26-character Iranian Sheba (IR + 24 digits) via ISO-13616 MOD-97."""
    cleaned = re.sub(r"[\s\-_]+", "", normalize_digits(value)).upper().strip()
    if not cleaned:
        return ""
    if not re.fullmatch(r"IR\d{24}", cleaned):
        raise ValueError("شماره شبا باید با IR شروع شود و ۲۴ رقم داشته باشد.")
    # Move 'IR' (I=18, R=27) + 2 check digits to the end.
    rearranged = cleaned[4:] + "1827" + cleaned[2:4]
    if int(rearranged) % 97 != 1:
        raise ValueError("شماره شبای واردشده معتبر نیست.")
    return cleaned
