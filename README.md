# Avatcado for Django

<img src="https://www.avatcado.com/logo-512.png" width="64" height="64" alt="" />

[![CI](https://github.com/avatcado/avatcado-django/actions/workflows/ci.yml/badge.svg)](https://github.com/avatcado/avatcado-django/actions/workflows/ci.yml)
![Django](https://img.shields.io/badge/Django-5.2%20%7C%206.0%20%7C%206.1-0c4b33)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/avatcado/avatcado-django/blob/main/LICENSE)

Validate VAT, GST and EORI formats locally in Django models and forms. Ask a registry for a registration check only when your workflow needs it. Use the same [Python SDK](https://github.com/avatcado/avatcado-python) settings from synchronous code and async views.

Install from your application's virtual environment with `python -m pip install avatcado-django`. The integration requires the Python SDK 0.8 series or a later compatible 0.x release. For development, see [local setup](https://github.com/avatcado/avatcado-django/blob/main/CONTRIBUTING.md).

| Django | Supported Python versions |
| --- | --- |
| 5.2 LTS | 3.10 through 3.14 |
| 6.0 | 3.12 through 3.14 |
| 6.1 | 3.12 through 3.15 |

Use a Python version still receiving upstream security updates and the latest supported Django patch. Python 3.15 needs Django 6.1.3 or later.

## Start with a local form

Add `"avatcado_django"` to `INSTALLED_APPS` to enable configuration checks. The integration has no database tables. It needs no credentials for local validation.

```python
from django import forms

from avatcado_django.forms import EORINumberField, VATNumberField


class CustomerForm(forms.Form):
    vat = VATNumberField()
    eori = EORINumberField(required=False)


form = CustomerForm({"vat": "de 111 111 111"})
if form.is_valid():
    print(form.cleaned_data["vat"])  # DE111111111
```

Both fields normalize case and common separators. VAT and GST syntax checks cover the supported prefixes and applicable Swiss, Norwegian and Australian checksums. Customs numbers follow separate EORI rules. A locally accepted number can still have no active registration.

For model fields, reuse the migration-serializable local validators. Django validators run during model validation. Call `full_clean()` if your save path needs validation outside a form.

```python
from django.db import models

from avatcado_django.validators import validate_eori_format, validate_vat_format


class Customer(models.Model):
    vat = models.CharField(max_length=32, validators=[validate_vat_format])
    eori = models.CharField(max_length=32, blank=True, validators=[validate_eori_format])
```

The validator functions check syntax. The form fields also return normalized values in `cleaned_data`. Set `error_messages={"invalid_vat_format": "Check the number and country prefix."}` on a form field to customize a message while keeping the error code.

## Configure remote operations

Store the API key in the server environment. A test key is suitable for simulated individual validations. Keep secret values out of the database, client code, migrations and source control.

```python
# settings.py
import os

AVATCADO = {
    "API_KEY": os.environ.get("AVATCADO_API_KEY", ""),
    "TIMEOUT": 5,
    "TOTAL_TIMEOUT": 8,
    "MAX_RETRIES": 1,
    "MAX_RETRY_DELAY": 2,
}
```

Run `python manage.py check` to detect unsupported settings and invalid time budgets. This performs no HTTP requests. The client reads current settings when created, including changes made by `override_settings`.

| Option | Default |
| --- | --- |
| `API_KEY` | `AVATCADO_API_KEY` if omitted. Required for remote work |
| `BASE_URL` | `https://api.avatcado.com` |
| `TIMEOUT` | 30 seconds per I/O phase |
| `TOTAL_TIMEOUT` | No additional call budget |
| `MAX_RETRIES` | 0 |
| `MAX_RETRY_DELAY` | 60 seconds |
| `TRUST_ENV` | `False` |
| `TRANSPORT_FACTORY` | Default synchronous HTTPX transport |
| `ASYNC_TRANSPORT_FACTORY` | Default asynchronous HTTPX transport |

Use a trusted HTTPS endpoint. Plain HTTP is restricted to numeric loopback addresses. For custom transports provide a zero-argument callable or its dotted import path. It must create a new `httpx.BaseTransport` or `httpx.AsyncBaseTransport` for each client. The context manager closes it. Keep transport-level retries and redirects disabled. The SDK avoids repeating ambiguous write outcomes.

## Ask for registration explicitly

```python
from django import forms

from avatcado_django.forms import EORINumberField, VATNumberField


class CheckoutForm(forms.Form):
    vat = VATNumberField(registered=True, cache=False, fallback=False)
    eori = EORINumberField(required=False, registered=True)
```

The registration step runs only after the field's local checks pass. Each populated field with `registered=True` can make a synchronous API request. Use it at submission time and protect the endpoint with rate limits. When other form fields must be valid first, submit the local form and call `RegisteredVAT()` or `RegisteredEORI()` only after the complete form passes.

`VATNumberField` accepts `requester_vat_number`, `cache` and `fallback` in registration mode. Providing a requester disables cache and fallback by default. If a cached answer arrives for a requester without explicit `cache=True`, the validator raises `RegistrationReviewRequired` for either result. Omit a flag to preserve the API default. Explicit `True` and `False` pass through unchanged. Supply requester numbers at runtime on a form or direct validator call. Django migrations cannot serialize a `RegisteredVAT` instance that contains a requester number.

| Outcome | Django behavior |
| --- | --- |
| Malformed number | `invalid_vat_format` or `invalid_eori_format` |
| Unsupported prefix | `unsupported_vat_country` or `unsupported_eori_country` |
| Completed negative registration | `unregistered_vat` or `unregistered_eori` |
| Simulated answer from a test key | `RegistrationSimulated` with the synthetic answer in `.valid`. Keep customer decisions separate |
| Stale, fallback, inconsistent identity or uncertain source | `RegistrationReviewRequired` for business review |
| Network, quota or registry outage | Typed SDK exception. Leave registration pending |
| Missing key or invalid configuration | `ImproperlyConfigured` or an SDK credential error |

Use `form.has_error("vat", "unregistered_vat")` for a completed negative answer. Missing public company details alone say nothing about registration. Handle temporary failures separately. Discard a form after interrupted validation. Django caches form errors, so build a fresh form for any retry.

Catch `RegistrationSimulated` before its parent `RegistrationReviewRequired` to distinguish a test run. A test key can exercise this route without authorizing or rejecting a customer.

```python
from avatcado import NetworkError, RateLimitError, UpstreamError
from django.http import JsonResponse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from avatcado_django.validators import RegistrationReviewRequired, RegistrationSimulated


@sensitive_post_parameters("vat", "eori")
@require_POST
def submit(request):
    form = CheckoutForm(request.POST)
    try:
        if form.is_valid():
            return JsonResponse({"status": "registered"})
    except RegistrationSimulated:
        return JsonResponse({"status": "simulated"}, status=409)
    except RegistrationReviewRequired:
        return JsonResponse({"status": "review"}, status=409)
    except (NetworkError, RateLimitError, UpstreamError):
        return JsonResponse({"status": "pending"}, status=503)
    return JsonResponse({"errors": form.errors.get_json_data()}, status=422)
```

## Use the client directly

The client exposes VAT, GST, EORI, rates, batches, asynchronous submissions, webhook configuration and delivery history. Use the synchronous client as a context manager. Its response is the original SDK result. Inspect the returned number, `meta.mode`, registry and freshness before using a decision. A test key can return `valid=True` here.

```python
from avatcado_django import get_client

with get_client() as client:
    check = client.vat.validate("DE111111111", request_id="checkout-example")
    source = check.meta.source_status
    request_id = check.meta.request_id
    valid = check.data.valid
```

In async views, use `get_async_client()` for network operations. Avoid blocking the event loop with a synchronous remote form validator.

```python
from avatcado_django import get_async_client


async def registration(number):
    async with get_async_client() as client:
        return await client.vat.validate(number)
```

A test key cannot submit asynchronous jobs. Webhook administration can still trigger real deliveries. For incoming callbacks verify the original `request.body` and `request.headers` with `avatcado.verify_webhook` before decoding or processing. Deduplicate using signed job or batch IDs.

## Test offline

```python
from django import forms

from avatcado_django.forms import VATNumberField
from avatcado_django.testing import fake_avatcado


class TestForm(forms.Form):
    vat = VATNumberField(registered=True)


with fake_avatcado() as http:
    http.vat("DE000000000", valid=False)
    form = TestForm({"vat": "DE000000000"})
    assert form.has_error("vat", "unregistered_vat")
```

The explicit `fake_avatcado()` context lets you test both registered and unregistered branches offline. A configured test key outside this context raises `RegistrationSimulated` for a completed synthetic check. The queue works for synchronous and asynchronous clients created in its context. Unexpected requests and unused replies fail locally. Nested contexts restore their parent on exit. Use `http.respond()` for exact query matching when passing requester or cache flags. Supply matching identifiers, a timestamp with a time zone and complete registry and cache metadata. Simulate an outage with `http.error(503, "upstream_unavailable")`.

After development setup run `PYTHONPATH=src python examples/checkout.py`. The [example](https://github.com/avatcado/avatcado-django/blob/main/examples/checkout.py) sends synthetic POST requests through Django's request handling and demonstrates six outcomes without contacting any authority.

See [contributing and compatibility](https://github.com/avatcado/avatcado-django/blob/main/CONTRIBUTING.md), [changes](https://github.com/avatcado/avatcado-django/blob/main/CHANGELOG.md) and [security reporting](https://github.com/avatcado/avatcado-django/blob/main/SECURITY.md).
