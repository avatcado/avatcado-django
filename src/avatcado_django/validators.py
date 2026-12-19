"""Django validators with separate local syntax and opt-in registration checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from avatcado import EoriValidateResponse, ValidateResponse
from avatcado import ValidationError as APIValidationError
from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from ._formats import checked_eori, checked_vat
from .clients import _client_with_mode, _Mode


class RegistrationReviewRequired(RuntimeError):
    """The available answer requires a decision about freshness or source."""

    message = "The registration requires review. Check the source and freshness."

    def __init__(self) -> None:
        super().__init__(self.message)


class RegistrationSimulated(RegistrationReviewRequired):
    """A test-key response cannot establish or deny a customer registration."""

    message = "Simulated registration check using a test key."

    def __init__(self, valid: bool) -> None:
        super().__init__()
        self.valid = valid


def validate_vat_format(value: object) -> None:
    """Validate local VAT or GST syntax and applicable checksums."""
    checked_vat(value)


def validate_eori_format(value: object) -> None:
    """Validate local customs number syntax."""
    checked_eori(value)


def _timestamp(value: str | None) -> bool:
    if not value or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


@sensitive_variables()
def _confirmed(
    result: ValidateResponse | EoriValidateResponse, number: str, mode: _Mode, cache: bool | None
) -> bool:
    country = number[:2]
    same_country = result.data.country_code == country
    if isinstance(result, EoriValidateResponse):
        returned = result.data.eori_number
        source = "hmrc" if country == "GB" else "ec_eos"
    else:
        returned = result.data.vat_number
        # A Swiss UID can belong to a Liechtenstein business.
        if country == "CH" and result.data.country_code == "LI":
            same_country = True
        source = {"GB": "hmrc", "CH": "bfs", "NO": "brreg", "AU": "abr"}.get(country, "vies")

    meta = result.meta
    live = meta.source_status == "live" and meta.cached is False and meta.cached_at is None
    cached = (
        cache is not False
        and meta.source_status == "cached"
        and meta.cached is True
        and _timestamp(meta.cached_at)
    )
    if (
        number != returned
        or not same_country
        or not _timestamp(result.data.requested_at)
        or meta.stale is not False
        or not (live or cached)
    ):
        raise RegistrationReviewRequired()
    if meta.mode == "test" and meta.source == "test":
        if mode == "test":
            raise RegistrationSimulated(result.data.valid)
        if mode == "offline":
            return result.data.valid
    if mode == "test" or meta.mode is not None or meta.source != source:
        raise RegistrationReviewRequired()
    return result.data.valid


@dataclass(kw_only=True, repr=False)
class RegisteredVAT:
    """Perform a synchronous VAT or GST check after local validation."""

    requester_vat_number: str | None = None
    cache: bool | None = None
    fallback: bool | None = None

    def __post_init__(self) -> None:
        if self.requester_vat_number is not None and not isinstance(
            self.requester_vat_number, str
        ):
            raise TypeError("requester_vat_number must be a string")
        if any(
            value is not None and not isinstance(value, bool)
            for value in (self.cache, self.fallback)
        ):
            raise TypeError("cache and fallback must be booleans")

    def deconstruct(self) -> tuple[str, tuple[()], dict[str, bool]]:
        """Only persist non-sensitive options in a model migration."""
        if self.requester_vat_number is not None:
            raise ValueError("Supply the requester number at runtime, outside model migrations.")
        options = {"cache": self.cache, "fallback": self.fallback}
        return (
            f"{type(self).__module__}.{type(self).__qualname__}",
            (),
            {name: value for name, value in options.items() if value is not None},
        )

    @sensitive_variables()
    def __call__(self, value: object) -> None:
        number = checked_vat(value)
        try:
            client, mode = _client_with_mode()
            with client:
                result = client.vat.validate(
                    number,
                    requester_vat_number=self.requester_vat_number,
                    cache=self.cache,
                    fallback=self.fallback,
                )
        except APIValidationError as exc:
            if exc.status_code != 422 or exc.code != "invalid_vat_format":
                raise
            raise ValidationError(
                _("Check the VAT or GST number format."), code="invalid_vat_format"
            ) from None
        # Preserve omitted flags on the wire and check freshness against the API default.
        allow_cached = self.cache if self.cache is not None else self.requester_vat_number is None
        if not _confirmed(result, number, mode, allow_cached):
            raise ValidationError(
                _("This VAT or GST number is not registered."), code="unregistered_vat"
            )


@deconstructible
@dataclass(kw_only=True, repr=False)
class RegisteredEORI:
    """Perform a synchronous EORI check after local validation."""

    cache: bool | None = None

    def __post_init__(self) -> None:
        if self.cache is not None and not isinstance(self.cache, bool):
            raise TypeError("cache must be a boolean")

    @sensitive_variables()
    def __call__(self, value: object) -> None:
        number = checked_eori(value)
        try:
            client, mode = _client_with_mode()
            with client:
                result = client.eori.validate(number, cache=self.cache)
        except APIValidationError as exc:
            if exc.status_code != 422 or exc.code != "invalid_eori_format":
                raise
            raise ValidationError(
                _("Check the EORI number format."), code="invalid_eori_format"
            ) from None
        if not _confirmed(result, number, mode, self.cache):
            raise ValidationError(
                _("This EORI number is not registered."), code="unregistered_eori"
            )
