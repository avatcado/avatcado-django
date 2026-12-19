"""Syntax checks for supported VAT, GST and EORI prefixes. No registration lookup."""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

_SEPARATORS = re.compile(r"[\s.\ufeff-]")
_VAT_PATTERNS = {
    "AT": r"U\d{8}",
    "BE": r"[01]\d{9}",
    "BG": r"\d{9,10}",
    "CY": r"\d{8}[A-Z]",
    "CZ": r"\d{8,10}",
    "ES": r"[A-Z0-9]\d{7}[A-Z0-9]",
    "FR": r"[A-Z0-9]{2}\d{9}",
    "IE": r"(?:\d{7}[A-Z]{1,2}|\d[A-Z]\d{5}[A-Z])",
    "NL": r"\d{9}B\d{2}",
    "RO": r"\d{2,10}",
    "SE": r"\d{12}",
    **dict.fromkeys(("DK", "FI", "HU", "LU", "MT", "SI"), r"\d{8}"),
    **dict.fromkeys(("CH", "DE", "EE", "EL", "NO", "PT"), r"\d{9}"),
    **dict.fromkeys(("GB", "LT", "XI"), r"\d{9}(?:\d{3})?"),
    **dict.fromkeys(("AU", "HR", "IT", "LV"), r"\d{11}"),
    **dict.fromkeys(("PL", "SK"), r"\d{10}"),
}
_EORI_PREFIXES = frozenset(
    "AT BE BG CY CZ DE DK EE ES FI FR GB GR HR HU IE IT LT "
    "LU LV MT NL PL PT RO SE SI SK XI".split()
)


def normalize_vat(value: str) -> str:
    number = _SEPARATORS.sub("", value.upper())
    number = re.sub(r"(?:MWST|TVA|IVA|MVA)\Z", "", number)
    number = re.sub(r"^(?:CHE|LI)(?=[0-9])", "CH", number)
    return re.sub(r"^ABN(?=[0-9])", "AU", number)


def normalize_eori(value: str) -> str:
    number = _SEPARATORS.sub("", value.upper())
    return re.sub(r"^EL(?=[0-9])", "GR", number)


def _checksum(country: str, digits: str) -> bool:
    def weighted(weights: tuple[int, ...]) -> int:
        return sum(int(digit) * weight for digit, weight in zip(digits, weights, strict=True))

    if country == "CH":
        return weighted((5, 4, 3, 2, 7, 6, 5, 4, 1)) % 11 == 0
    if country == "NO":
        return weighted((3, 2, 7, 6, 5, 4, 3, 2, 1)) % 11 == 0
    if country == "AU":
        return (weighted((10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19)) - 10) % 89 == 0
    return True


def checked_vat(value: object) -> str:
    number = normalize_vat(value) if isinstance(value, str) else ""
    country, identifier = number[:2], number[2:]
    if re.fullmatch(r"[A-Z]{2}[A-Z0-9]+", number):
        if country not in _VAT_PATTERNS:
            raise ValidationError(
                _("This VAT or GST country prefix is unsupported."), code="unsupported_vat_country"
            )
        if re.fullmatch(_VAT_PATTERNS[country], identifier, re.ASCII) and _checksum(
            country, identifier
        ):
            return number
    raise ValidationError(_("Check the VAT or GST number format."), code="invalid_vat_format")


def checked_eori(value: object) -> str:
    number = normalize_eori(value) if isinstance(value, str) else ""
    if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{1,15}", number):
        if number[:2] not in _EORI_PREFIXES:
            raise ValidationError(
                _("This EORI country prefix is unsupported."), code="unsupported_eori_country"
            )
        if number[:2] != "GB" or re.fullmatch(r"[0-9]{12,15}", number[2:]):
            return number
    raise ValidationError(_("Check the EORI number format."), code="invalid_eori_format")
