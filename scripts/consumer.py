"""Exercise an installed Django integration offline or configure a synthetic loopback broker."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import django
from django.conf import settings


def configure_gateway(origin: str) -> None:
    """Set up a new Django process with a fixed synthetic credential and no proxy inheritance."""
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", origin)
    if not match or int(match[1]) > 65535:
        raise ValueError("A numeric loopback URL and port are required")
    settings.configure(
        SECRET_KEY="local-consumer",
        INSTALLED_APPS=["avatcado_django"],
        AVATCADO={
            "API_KEY": "avat_test_sdk_fixture",
            "BASE_URL": origin,
            "TIMEOUT": 300,
            "MAX_RETRIES": 0,
            "TRUST_ENV": False,
        },
    )
    django.setup()


def main() -> None:
    for unsafe in (
        "",
        "https://api.avatcado.com",
        "http://localhost:8000",
        "http://127.0.0.1:65536",
    ):
        try:
            configure_gateway(unsafe)
        except ValueError:
            continue
        raise RuntimeError("Accepted an unsafe broker")
    configure_gateway("http://127.0.0.1:8800")

    from avatcado import UpstreamError
    from django.core.exceptions import ValidationError

    import avatcado_django
    from avatcado_django.forms import EORINumberField, VATNumberField
    from avatcado_django.testing import fake_avatcado

    if not Path(avatcado_django.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("The integration came from outside the clean consumer")
    if EORINumberField().clean("EL-123") != "GR123":
        raise RuntimeError("Unexpected local syntax result")

    with fake_avatcado() as http:
        http.vat("DE000000000", valid=False).error(503, "upstream_unavailable")
        field = VATNumberField(registered=True)
        try:
            field.clean("DE000000000")
        except ValidationError as error:
            if error.code != "unregistered_vat":
                raise
        else:
            raise RuntimeError("Negative registration went unnoticed")
        try:
            field.clean("DE999999999")
        except UpstreamError:
            pass
        else:
            raise RuntimeError("Outage went unnoticed")
    print(f"Django {django.get_version()} installed consumer passed.")


if __name__ == "__main__":
    main()
