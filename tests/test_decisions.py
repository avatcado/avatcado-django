from __future__ import annotations

import httpx
from avatcado import UpstreamError, WebhookVerificationError, verify_webhook
from avatcado.testing import signed_webhook_headers
from django.core.exceptions import ValidationError
from django.db.migrations.writer import MigrationWriter
from django.test import RequestFactory, SimpleTestCase, override_settings

from avatcado_django import get_client, validators
from avatcado_django.forms import EORINumberField, VATNumberField
from avatcado_django.testing import fake_avatcado
from avatcado_django.validators import RegisteredVAT, RegistrationReviewRequired

DATE = "2026-01-15T12:00:00.000Z"


def answer(number="DE111111111", *, eori=False, valid=True, country=None, **meta):
    return {
        "data": {
            "eori_number" if eori else "vat_number": number,
            "country_code": country or number[:2],
            "valid": valid,
            "requested_at": DATE,
            "company": None,
        },
        "meta": {
            "request_id": "checkout-example",
            "source": "ec_eos" if eori else "vies",
            "source_status": "live",
            "stale": False,
            "cached": False,
            **meta,
        },
    }


def config(payload, key="avat_live_synthetic"):
    return override_settings(
        AVATCADO={
            "API_KEY": key,
            "TRANSPORT_FACTORY": lambda: httpx.MockTransport(
                lambda request: httpx.Response(200, json=payload)
            ),
        }
    )


class DecisionTests(SimpleTestCase):
    def test_test_keys_report_simulation_instead_of_authorizing_or_denying(self):
        for field, number, is_eori in (
            (VATNumberField, "DE111111111", False),
            (EORINumberField, "NL111111111", True),
        ):
            for valid in (True, False):
                payload = answer(number, eori=is_eori, valid=valid, source="test", mode="test")
                for key in ("avat_test_synthetic", "vtly_test_synthetic"):
                    with (
                        self.subTest(field=field, valid=valid),
                        config(payload, key),
                        self.assertRaises(RegistrationReviewRequired) as caught,
                    ):
                        field(registered=True).clean(number)
                    self.assertIsInstance(caught.exception, validators.RegistrationSimulated)
                    self.assertIs(caught.exception.valid, valid)
                    self.assertNotIn(number, str(caught.exception))
                    self.assertNotIn(key, repr(caught.exception))

    def test_mismatched_results_and_incomplete_provenance_never_decide(self):
        for valid in (True, False):
            for payload in (
                answer("DE222222222", valid=valid),
                answer(country="GB", valid=valid),
                answer(source="hmrc", valid=valid),
                answer(source="unknown", valid=valid),
                answer(source=None, valid=valid),
                answer(source="test", valid=valid),
                answer(mode="test", valid=valid),
                answer(mode="test", source="test", valid=valid),
                answer(mode="unknown", valid=valid),
                answer(cached=None, valid=valid),
                answer(cached=True, valid=valid),
                answer(cached_at=DATE, valid=valid),
                answer(source_status="cached", cached=True, valid=valid),
                answer(source_status="cached", cached=True, cached_at="bad", valid=valid),
                answer(source_status="cached", cached=True, cached_at="badTtime", valid=valid),
            ):
                with (
                    self.subTest(payload=payload),
                    config(payload),
                    self.assertRaises(RegistrationReviewRequired),
                ):
                    VATNumberField(registered=True).clean("DE111111111")
        for payload in (
            answer("GR555", eori=True),
            answer("GR123", eori=True, source="vies"),
            answer("GR123", eori=True, country="NL"),
        ):
            with config(payload), self.assertRaises(RegistrationReviewRequired):
                EORINumberField(registered=True).clean("EL123")
        with (
            config(answer(), "avat_test_synthetic"),
            self.assertRaises(RegistrationReviewRequired),
        ):
            VATNumberField(registered=True).clean("DE111111111")

    def test_live_and_consistent_cached_results_respect_requested_freshness(self):
        with config(answer()):
            self.assertEqual(VATNumberField(registered=True).clean("de111111111"), "DE111111111")
        with config(answer("CH123456788", country="LI", source="bfs")):
            self.assertEqual(VATNumberField(registered=True).clean("LI123456788"), "CH123456788")
        with config(
            answer("GR123", eori=True, cached=True, source_status="cached", cached_at=DATE)
        ):
            self.assertEqual(EORINumberField(registered=True).clean("el 123"), "GR123")
            with self.assertRaises(RegistrationReviewRequired):
                EORINumberField(registered=True, cache=False).clean("el 123")

    def test_requester_requires_a_fresh_result_unless_cache_is_explicit(self):
        number = "DE111111111"
        requester = "NL111111111B01"
        for valid in (True, False):
            for cache in (None, False, True):
                query = {"vat_number": number, "requester_vat_number": requester}
                if cache is not None:
                    query["cache"] = "true" if cache else "false"
                with self.subTest(valid=valid, cache=cache), fake_avatcado() as http:
                    http.respond(
                        "GET",
                        "/v1/validate",
                        query=query,
                        json=answer(
                            valid=valid, cached=True, source_status="cached", cached_at=DATE
                        ),
                    )
                    field = VATNumberField(
                        registered=True, requester_vat_number=requester, cache=cache
                    )
                    if cache is not True:
                        with self.assertRaises(RegistrationReviewRequired):
                            field.clean(number)
                    elif valid:
                        self.assertEqual(field.clean(number), number)
                    else:
                        with self.assertRaises(ValidationError) as caught:
                            field.clean(number)
                        self.assertEqual(caught.exception.code, "unregistered_vat")

    def test_requester_accepts_live_and_no_requester_accepts_cached_by_default(self):
        with config(answer()):
            RegisteredVAT(requester_vat_number="NL111111111B01")("DE111111111")
        with config(answer(cached=True, source_status="cached", cached_at=DATE)):
            RegisteredVAT()("DE111111111")
        number = "DE111111111"
        for valid in (True, False):
            with self.subTest(valid=valid), fake_avatcado() as http:
                http.respond(
                    "GET",
                    "/v1/validate",
                    query={"vat_number": number, "requester_vat_number": ""},
                    json=answer(valid=valid, cached=True, source_status="cached", cached_at=DATE),
                )
                field = VATNumberField(registered=True, requester_vat_number="")
                if valid:
                    self.assertEqual(field.clean(number), number)
                else:
                    with self.assertRaises(ValidationError) as caught:
                        field.clean(number)
                    self.assertEqual(caught.exception.code, "unregistered_vat")

    def test_requester_numbers_cannot_be_persisted_by_migration_serialization(self):
        number = "NL111111111B01"
        with self.assertRaises(ValueError) as caught:
            MigrationWriter.serialize(RegisteredVAT(requester_vat_number=number))
        self.assertNotIn(number, str(caught.exception))
        expression, _ = MigrationWriter.serialize(RegisteredVAT(cache=False, fallback=True))
        self.assertIn("cache=False", expression)
        self.assertIn("fallback=True", expression)

    def test_field_errors_honor_django_message_overrides(self):
        field = VATNumberField(
            registered=True,
            error_messages={"invalid_vat_format": "Fix format", "unregistered_vat": "No match"},
        )
        with fake_avatcado() as http:
            http.vat("DE000000000", valid=False)
            for value, code, message in (
                ("DE123", "invalid_vat_format", "Fix format"),
                ("DE000000000", "unregistered_vat", "No match"),
            ):
                with self.assertRaises(ValidationError) as caught:
                    field.clean(value)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.messages, [message])

    def test_retry_setting_only_retries_transient_reads_after_server_failure(self):
        requests = []

        def transport(request):
            requests.append((request.method, request.url.path))
            if len(requests) == 2:
                return httpx.Response(200, json=answer())
            return httpx.Response(
                503,
                json={
                    "error": {"code": "upstream_unavailable", "message": "Synthetic failure"},
                    "meta": {"request_id": "retry-example"},
                },
            )

        with override_settings(
            AVATCADO={
                "API_KEY": "avat_live_synthetic",
                "MAX_RETRIES": 1,
                "MAX_RETRY_DELAY": 0,
                "TRANSPORT_FACTORY": lambda: httpx.MockTransport(transport),
            }
        ):
            RegisteredVAT()("DE111111111")
            with get_client() as client, self.assertRaises(UpstreamError):
                client.webhooks.test()
        self.assertEqual(
            requests,
            [("GET", "/v1/validate"), ("GET", "/v1/validate"), ("POST", "/v1/webhooks/test")],
        )

    def test_django_request_preserves_the_original_signed_bytes(self):
        body = b'{"event":"test", "data":{"message":"OK"},"created_at":"2026-01-15T12:00:00Z"}'
        secret = "local-receiver-example"
        headers = signed_webhook_headers(body, secret, timestamp=1768478400)
        request = RequestFactory().post(
            "/events/", body, content_type="application/json", headers=headers
        )
        event = verify_webhook(request.body, request.headers, secret, now=1768478400)
        self.assertEqual(event.event, "test")
        for data, now in ((request.body + b" ", 1768478400), (request.body, 1768478701)):
            with self.assertRaises(WebhookVerificationError):
                verify_webhook(data, request.headers, secret, now=now)
