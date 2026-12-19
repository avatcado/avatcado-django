"""Read current settings lazily and scope each HTTP client to its caller."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Literal, TypedDict, TypeVar
from urllib.parse import urlsplit

import httpx
from avatcado import AsyncAvatcado, Avatcado
from avatcado.testing import FakeTransport
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string
from django.views.decorators.debug import sensitive_variables


class _Options(TypedDict):
    api_key: str
    base_url: str
    timeout: float
    total_timeout: float | None
    max_retries: int
    max_retry_delay: float
    trust_env: bool


_fake: ContextVar[FakeTransport | None] = ContextVar("avatcado_django_fake", default=None)
_Mode = Literal["live", "test", "offline"]
_Transport = TypeVar("_Transport", httpx.BaseTransport, httpx.AsyncBaseTransport)
_NAMES = {
    "API_KEY",
    "BASE_URL",
    "TIMEOUT",
    "TOTAL_TIMEOUT",
    "MAX_RETRIES",
    "MAX_RETRY_DELAY",
    "TRUST_ENV",
    "TRANSPORT_FACTORY",
    "ASYNC_TRANSPORT_FACTORY",
}


def _seconds(value: object, *, zero: bool = False) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not 0 <= value <= sys.float_info.max
        or (value == 0 and not zero)
    ):
        raise ImproperlyConfigured("Check AVATCADO timeouts and retry delays in seconds.")
    return float(value)


@sensitive_variables()
def _base_url(value: object) -> str:
    if isinstance(value, str) and value.isprintable() and not any(c in value for c in " \\?#"):
        try:
            url = urlsplit(value)
            endpoint = httpx.URL(value)
            if (
                url.hostname
                and endpoint.host == url.hostname
                and url.username is None
                and url.password is None
                and url.port != 0
                and (
                    url.scheme == "https"
                    or re.fullmatch(
                        r"http://(?:127\.0\.0\.1|\[::1\])(?::[1-9][0-9]{0,4})?(?:/[^?#]*)?",
                        value,
                    )
                )
            ):
                return value
        except (ValueError, httpx.InvalidURL):
            pass
    raise ImproperlyConfigured("Set AVATCADO BASE_URL to an HTTPS or numeric loopback URL.")


@sensitive_variables()
def _options(*, require_key: bool = True) -> _Options:
    values = getattr(settings, "AVATCADO", {})
    if not isinstance(values, Mapping) or set(values) - _NAMES:
        raise ImproperlyConfigured("AVATCADO must be a mapping with supported setting names.")
    key = values.get("API_KEY", os.environ.get("AVATCADO_API_KEY", ""))
    if not isinstance(key, str) or (
        key and (not key.isascii() or not key.isprintable() or " " in key)
    ):
        raise ImproperlyConfigured("Set AVATCADO API_KEY to a string without whitespace.")
    if not key and require_key:
        raise ImproperlyConfigured(
            "Set AVATCADO API_KEY or AVATCADO_API_KEY before remote checks."
        )
    retries = values.get("MAX_RETRIES", 0)
    if type(retries) is not int or retries < 0:
        raise ImproperlyConfigured("AVATCADO MAX_RETRIES must be a nonnegative integer.")
    trust = values.get("TRUST_ENV", False)
    if not isinstance(trust, bool):
        raise ImproperlyConfigured("AVATCADO TRUST_ENV must be a boolean.")
    for name in ("TRANSPORT_FACTORY", "ASYNC_TRANSPORT_FACTORY"):
        factory = values.get(name)
        if factory is not None and not (callable(factory) or isinstance(factory, str)):
            raise ImproperlyConfigured(f"AVATCADO {name} must be a callable or dotted import.")
    total = values.get("TOTAL_TIMEOUT")
    return _Options(
        api_key=key,
        base_url=_base_url(values.get("BASE_URL", "https://api.avatcado.com")),
        timeout=_seconds(values.get("TIMEOUT", 30.0)),
        total_timeout=_seconds(total) if total is not None else None,
        max_retries=retries,
        max_retry_delay=_seconds(values.get("MAX_RETRY_DELAY", 60.0), zero=True),
        trust_env=trust,
    )


@sensitive_variables()
def _transport(name: str, expected: type[_Transport]) -> _Transport | None:
    factory = getattr(settings, "AVATCADO", {}).get(name)
    if factory is None:
        return None
    try:
        if isinstance(factory, str):
            factory = import_string(factory)
        transport = factory()
        if isinstance(transport, expected):
            return transport
    except Exception:
        # A third-party transport error can include the endpoint and credentials.
        pass
    raise ImproperlyConfigured(f"AVATCADO {name} must return a compatible HTTPX transport.")


@sensitive_variables()
def _client_with_mode() -> tuple[Avatcado, _Mode]:
    """Derive the mode from the same settings snapshot as the outgoing request."""
    fake = _fake.get()
    if fake is not None:
        return fake.client(), "offline"
    options = _options()
    client = Avatcado(**options, transport=_transport("TRANSPORT_FACTORY", httpx.BaseTransport))
    if options["api_key"].startswith(("avat_test_", "vtly_test_")):
        return client, "test"
    return client, "live"


def get_client() -> Avatcado:
    """Create a synchronous client. Use it as a context manager to close the transport."""
    return _client_with_mode()[0]


@sensitive_variables()
def get_async_client() -> AsyncAvatcado:
    """Create a client for an async view or task. Use it in an async with block."""
    fake = _fake.get()
    if fake is not None:
        return fake.async_client()
    options = _options()
    return AsyncAvatcado(
        **options, transport=_transport("ASYNC_TRANSPORT_FACTORY", httpx.AsyncBaseTransport)
    )
