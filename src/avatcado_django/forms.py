"""Number fields validate locally unless the form explicitly requests registration."""

from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from ._formats import checked_eori, checked_vat
from .validators import RegisteredEORI, RegisteredVAT


class _NumberField(forms.CharField):
    _remote: RegisteredVAT | RegisteredEORI | None = None

    @sensitive_variables()
    def clean(self, value: Any) -> Any:
        try:
            return super().clean(value)
        except ValidationError as error:
            # Conversion and the separate remote check run outside Django's
            # validator list. Respect per-field error_messages there too.
            if hasattr(error, "code") and error.code in self.error_messages:
                error.message = self.error_messages[error.code]
            raise

    def run_validators(self, value: Any) -> None:
        # Even a well-formed number must pass the caller's own validators before any network call.
        super().run_validators(value)
        if value not in self.empty_values and self._remote is not None:
            self._remote(value)


class VATNumberField(_NumberField):
    """A VAT or GST field that returns the normalized identifier in cleaned_data."""

    def __init__(
        self,
        *,
        registered: bool = False,
        requester_vat_number: str | None = None,
        cache: bool | None = None,
        fallback: bool | None = None,
        **kwargs: Any,
    ) -> None:
        if not isinstance(registered, bool):
            raise TypeError("registered must be a boolean")
        if not registered and any(
            option is not None for option in (requester_vat_number, cache, fallback)
        ):
            raise ValueError("Remote options require registered=True")
        super().__init__(**kwargs)
        if registered:
            self._remote = RegisteredVAT(
                requester_vat_number=requester_vat_number, cache=cache, fallback=fallback
            )

    def to_python(self, value: Any) -> str:
        value = super().to_python(value)
        return checked_vat(value) if value else value


class EORINumberField(_NumberField):
    """An EORI field with optional registration verification."""

    def __init__(
        self, *, registered: bool = False, cache: bool | None = None, **kwargs: Any
    ) -> None:
        if not isinstance(registered, bool):
            raise TypeError("registered must be a boolean")
        if not registered and cache is not None:
            raise ValueError("Remote options require registered=True")
        super().__init__(**kwargs)
        if registered:
            self._remote = RegisteredEORI(cache=cache)

    def to_python(self, value: Any) -> str:
        value = super().to_python(value)
        return checked_eori(value) if value else value
