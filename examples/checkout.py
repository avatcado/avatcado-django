"""Run a real Django request cycle with synthetic replies and no external network."""

from __future__ import annotations

import django
from avatcado import NetworkError, RateLimitError, UpstreamError
from django import forms
from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.test import Client
from django.urls import path
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from avatcado_django.forms import VATNumberField
from avatcado_django.testing import fake_avatcado
from avatcado_django.validators import RegistrationReviewRequired, RegistrationSimulated


class CheckoutForm(forms.Form):
    vat = VATNumberField(registered=True)


@sensitive_post_parameters("vat")
@require_POST
def checkout(request: HttpRequest) -> JsonResponse:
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

    if form.has_error("vat", "unregistered_vat"):
        return JsonResponse({"status": "unregistered"}, status=422)
    if form.has_error("vat", "unsupported_vat_country"):
        return JsonResponse({"status": "unsupported"}, status=422)
    return JsonResponse({"status": "format"}, status=422)


urlpatterns = [path("checkout/", checkout)]


def main() -> None:
    settings.configure(
        SECRET_KEY="local-checkout-example",
        INSTALLED_APPS=["avatcado_django"],
        ROOT_URLCONF=__name__,
        ALLOWED_HOSTS=["testserver"],
        MIDDLEWARE=["django.middleware.csrf.CsrfViewMiddleware"],
    )
    django.setup()
    browser = Client()
    with fake_avatcado() as http:
        http.vat("DE111111111", valid=True)
        http.vat("DE000000000", valid=False)
        http.error(503, "upstream_unavailable")
        http.vat("DE555555555", valid=False, source_status="unavailable", stale=True)
        for value in (
            "DE111111111",
            "DE000000000",
            "DE123",
            "ZZ123",
            "DE999999999",
            "DE555555555",
        ):
            response = browser.post("/checkout/", {"vat": value})
            print(response.status_code, response.json()["status"])


if __name__ == "__main__":
    main()
