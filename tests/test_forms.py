from __future__ import annotations

from avatcado import AuthenticationError, RateLimitError, UpstreamError
from avatcado import ValidationError as APIValidationError
from django import forms
from django.core.exceptions import ValidationError
from django.db.migrations.writer import MigrationWriter
from django.test import SimpleTestCase

from avatcado_django.forms import EORINumberField, VATNumberField
from avatcado_django.testing import fake_avatcado
from avatcado_django.validators import (
    RegisteredEORI,
    RegisteredVAT,
    RegistrationReviewRequired,
    validate_eori_format,
    validate_vat_format,
)


class Checkout(forms.Form):
    vat = VATNumberField(registered=True)
    eori = EORINumberField(required=False)


class LocalTests(SimpleTestCase):
    def test_local_fields_require_no_key(self):
        field = VATNumberField()
        self.assertEqual(field.clean("  de 000.000.000 "), "DE000000000")
        self.assertEqual(field.clean("CHE-123.456.788 TVA"), "CH123456788")
        self.assertEqual(field.clean("LI123456788"), "CH123456788")
        self.assertEqual(field.clean("ABN 51 824 753 556"), "AU51824753556")
        self.assertEqual(field.clean("NO123456785MVA"), "NO123456785")
        self.assertEqual(EORINumberField().clean("EL-1234"), "GR1234")
        self.assertEqual(EORINumberField(required=False).clean(None), "")
        with self.assertRaises(ValidationError) as error:
            field.clean("")
        self.assertEqual(error.exception.code, "required")

    def test_local_checks_are_explicit_and_never_repeat_normalization(self):
        for field in (VATNumberField, EORINumberField):
            with self.assertRaises(TypeError):
                field(registered="true")
            with self.assertRaises(ValueError):
                field(cache=False)
            with self.assertRaises(TypeError):
                field(registered=True, cache="false")
        with self.assertRaises(ValidationError):
            VATNumberField().clean("DE111111111MVATVA")

    def test_country_formats(self):
        examples = (
            "ATU12345678 BE0123456789 BG123456789 HR12345678901 CY12345678A CZ12345678 "
            "DK12345678 EE123456789 FI12345678 FRAB123456789 DE123456789 EL123456789 "
            "HU12345678 IE1234567A IE1A12345B IT12345678901 LV12345678901 LT123456789 "
            "LU12345678 MT12345678 NL123456789B01 PL1234567890 PT123456789 RO12 "
            "SK1234567890 SI12345678 ESA12345678 SE123456789012 XI123456789 GB123456789012 "
            "CH123456788 NO123456785 AU51824753556"
        )
        for example in examples.split():
            with self.subTest(example=example):
                validate_vat_format(example)

    def test_format_problems_and_unsupported_prefixes_are_different(self):
        cases = [
            (validate_vat_format, "ZZ123", "unsupported_vat_country"),
            (validate_vat_format, "DE123", "invalid_vat_format"),
            (validate_vat_format, "DE１２３４５６７８９", "invalid_vat_format"),
            (validate_vat_format, "CH123456789", "invalid_vat_format"),
            (validate_vat_format, "NO123456780", "invalid_vat_format"),
            (validate_vat_format, "AU51824753557", "invalid_vat_format"),
            (validate_vat_format, "NL123456789", "invalid_vat_format"),
            (validate_vat_format, 123, "invalid_vat_format"),
            (validate_eori_format, "GB123", "invalid_eori_format"),
            (validate_eori_format, "NL1234567890123456", "invalid_eori_format"),
            (validate_eori_format, "AU123", "unsupported_eori_country"),
        ]
        for validator, value, code in cases:
            with self.subTest(code=code), self.assertRaises(ValidationError) as caught:
                validator(value)
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn(str(value), str(caught.exception))

    def test_migration_serialization(self):
        for validator in (
            validate_vat_format,
            validate_eori_format,
            RegisteredVAT(cache=False, fallback=True),
            RegisteredEORI(cache=True),
        ):
            expression, imports = MigrationWriter.serialize(validator)
            self.assertIn("avatcado_django.validators", expression)
            self.assertTrue(imports)
        self.assertEqual(RegisteredVAT(cache=False), RegisteredVAT(cache=False))
        self.assertNotEqual(RegisteredVAT(cache=False), RegisteredVAT())
        self.assertNotIn(
            "NL111111111B01", repr(RegisteredVAT(requester_vat_number="NL111111111B01"))
        )

    def test_no_remote_call_for_bad_input_or_local_validation_failure(self):
        with fake_avatcado() as http:
            self.assertFalse(Checkout({"vat": "DE123"}).is_valid())
            self.assertFalse(Checkout({"vat": "ZZ123"}).is_valid())
            self.assertFalse(Checkout({"vat": ""}).is_valid())
            field = VATNumberField(registered=True, min_length=16)
            with self.assertRaises(ValidationError):
                field.clean("DE111111111")
            self.assertEqual(http.call_count, 0)


class RegistrationTests(SimpleTestCase):
    def test_registration_is_opt_in(self):
        with fake_avatcado() as http:
            http.vat("DE000000000", valid=False).vat("DE111111111", valid=True)
            self.assertEqual(VATNumberField().clean("DE000000000"), "DE000000000")
            form = Checkout({"vat": "de 000 000 000"})
            self.assertFalse(form.is_valid())
            self.assertTrue(form.has_error("vat", "unregistered_vat"))
            valid = Checkout({"vat": "DE111111111"})
            self.assertTrue(valid.is_valid())
            self.assertEqual(valid.cleaned_data["vat"], "DE111111111")
            self.assertEqual(http.call_count, 2)

    def test_requester_and_explicit_flags(self):
        with fake_avatcado() as http:
            http.respond(
                "GET",
                "/v1/validate",
                query={
                    "vat_number": "DE111111111",
                    "requester_vat_number": "NL111111111B01",
                    "cache": "false",
                    "fallback": "true",
                },
                json={
                    "data": {
                        "valid": True,
                        "country_code": "DE",
                        "vat_number": "DE111111111",
                        "requested_at": "2026-01-15T12:00:00.000Z",
                    },
                    "meta": {
                        "source": "vies",
                        "source_status": "live",
                        "cached": False,
                        "stale": False,
                    },
                },
            )
            field = VATNumberField(
                registered=True, requester_vat_number="NL111111111B01", cache=False, fallback=True
            )
            self.assertEqual(field.clean("de-111111111"), "DE111111111")

    def test_eori_registration(self):
        with fake_avatcado() as http:
            http.respond(
                "GET",
                "/v1/eori/validate",
                query={"eori_number": "GR123", "cache": "false"},
                json={
                    "data": {
                        "valid": False,
                        "country_code": "GR",
                        "eori_number": "GR123",
                        "requested_at": "2026-01-15T12:00:00.000Z",
                    },
                    "meta": {
                        "source": "ec_eos",
                        "source_status": "live",
                        "cached": False,
                        "stale": False,
                    },
                },
            )
            with self.assertRaises(ValidationError) as error:
                EORINumberField(registered=True, cache=False).clean("el 123")
            self.assertEqual(error.exception.code, "unregistered_eori")

    def test_outages_are_never_form_errors(self):
        for status, code, error in (
            (503, "upstream_unavailable", UpstreamError),
            (429, "burst_limit_exceeded", RateLimitError),
            (401, "unauthorized", AuthenticationError),
            (400, "validation_error", APIValidationError),
        ):
            with self.subTest(status=status), fake_avatcado() as http:
                http.error(status, code)
                with self.assertRaises(error):
                    Checkout({"vat": "DE111111111"}).is_valid()

    def test_server_format_errors_map_to_django_errors(self):
        with fake_avatcado() as http:
            http.error(422, "invalid_vat_format")
            form = Checkout({"vat": "DE111111111"})
            self.assertFalse(form.is_valid())
            self.assertTrue(form.has_error("vat", "invalid_vat_format"))

    def test_stale_and_fallback_checks_require_review(self):
        for status in ("unavailable", "fallback", "degraded"):
            with self.subTest(status=status), fake_avatcado() as http:
                http.vat(
                    "DE111111111", valid=False, source_status=status, stale=status != "fallback"
                )
                with self.assertRaises(RegistrationReviewRequired) as error:
                    Checkout({"vat": "DE111111111"}).is_valid()
                self.assertNotIn("DE111111111", str(error.exception))

    def test_eori_outcomes_and_server_format_errors(self):
        with fake_avatcado() as http:
            http.respond(
                "GET",
                "/v1/eori/validate",
                json={
                    "data": {
                        "valid": True,
                        "country_code": "NL",
                        "eori_number": "NL123",
                        "requested_at": "2026-01-15T12:00:00.000Z",
                    },
                    "meta": {
                        "source": "ec_eos",
                        "source_status": "live",
                        "cached": False,
                        "stale": False,
                    },
                },
            )
            http.error(422, "invalid_eori_format", path="/v1/eori/validate")
            http.error(400, "validation_error", path="/v1/eori/validate")
            RegisteredEORI()("NL123")
            with self.assertRaises(ValidationError) as error:
                RegisteredEORI()("NL123")
            self.assertEqual(error.exception.code, "invalid_eori_format")
            with self.assertRaises(APIValidationError):
                RegisteredEORI()("NL123")

    def test_requester_type_is_checked_before_remote_work(self):
        with self.assertRaises(TypeError):
            RegisteredVAT(requester_vat_number=123)

    def test_remote_validator_is_separate_from_form_validation(self):
        with fake_avatcado() as http:
            http.vat("DE111111111", valid=True)
            RegisteredVAT()("de 111111111")
            with self.assertRaises(ValidationError):
                RegisteredEORI()("GB123")
            self.assertEqual(http.call_count, 1)
