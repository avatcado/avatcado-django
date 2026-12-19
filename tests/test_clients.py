from __future__ import annotations

import asyncio
from unittest.mock import patch

import httpx
from avatcado import NetworkError
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from avatcado_django import get_async_client, get_client
from avatcado_django.testing import fake_avatcado


def rates_transport():
    def handle(request):
        return httpx.Response(200, json={"data": [], "meta": {"request_id": "expected"}})

    return httpx.MockTransport(handle)


class ClientTests(SimpleTestCase):
    def test_key_only_required_on_remote_use(self):
        with override_settings(AVATCADO={}):
            self.assertEqual(run_checks(), [])
            with patch.dict("os.environ", {}, clear=True), self.assertRaises(ImproperlyConfigured):
                get_client()

    def test_unsafe_configuration_is_flagged_and_redacted(self):
        for config in (
            "bad",
            {"API_KEY": "avat_test_private", "TIMEOUT": 0},
            {"API_KEY": "avat_test_private", "TOTAL_TIMEOUT": float("inf")},
            {"API_KEY": "avat_test_private", "MAX_RETRIES": False},
            {"API_KEY": "avat_test_private", "MAX_RETRY_DELAY": -1},
            {"API_KEY": "avat_test_private", "TRUST_ENV": "true"},
            {"API_KEY": "avat_test_private", "BASE_URL": "http://example.test/"},
            {"API_KEY": "avat_test_private", "BASE_URL": "https://user@host/"},
            {"API_KEY": "avat_test_private", "BASE_URL": "https://host/path?x=1"},
            {"API_KEY": "avat_test_private", "BASE_URL": ""},
            {"API_KEY": "avat_test_private", "BASE_URL": "https://host:99999"},
            {"API_KEY": "avat_test_private", "BASE_URL": "http://[::1]outside.invalid/"},
            {"API_KEY": "avat_test_private extra"},
            {"API_KEY": "avat_test_private", "TIMEOUT": 10**400},
            {"API_KEY": "avat_test_private", "UNRECOGNIZED": True},
            {"API_KEY": "avat_test_private", "TRANSPORT_FACTORY": []},
        ):
            with self.subTest(config_type=type(config)), override_settings(AVATCADO=config):
                errors = [item for item in run_checks() if item.id.startswith("avatcado_django.")]
                self.assertEqual(len(errors), 1)
                self.assertNotIn("avat_test_private", str(errors))
                with self.assertRaises(ImproperlyConfigured) as caught:
                    get_client()
                self.assertNotIn("avat_test_private", str(caught.exception))

    def test_layered_settings_and_custom_transport_cleanup(self):
        events = []

        class Transport(httpx.BaseTransport):
            def handle_request(self, request):
                events.append((str(request.url), request.headers["authorization"]))
                self_timeout = request.extensions["timeout"]["read"]
                events.append(self_timeout)
                return httpx.Response(200, json={"data": [], "meta": {"request_id": "trace"}})

            def close(self):
                events.append("closed")

        config = {
            "API_KEY": "avat_test_local",
            "TRANSPORT_FACTORY": Transport,
            "BASE_URL": "https://proxy.example.test/service",
            "TIMEOUT": 2.5,
            "TOTAL_TIMEOUT": 5,
            "MAX_RETRIES": 1,
            "MAX_RETRY_DELAY": 0,
        }
        with override_settings(AVATCADO=config), get_client() as client:
            self.assertEqual(client.rates.list().meta.request_id, "trace")
        self.assertEqual(
            events,
            [
                ("https://proxy.example.test/service/v1/rates", "Bearer avat_test_local"),
                2.5,
                "closed",
            ],
        )

    def test_dotted_path_and_environment_key(self):
        config = {"TRANSPORT_FACTORY": "tests.test_clients.rates_transport"}
        with (
            override_settings(AVATCADO=config),
            patch.dict("os.environ", {"AVATCADO_API_KEY": "avat_test_local"}),
            get_client() as client,
        ):
            self.assertEqual(client.rates.list().meta.request_id, "expected")

    def test_bad_factories_fail_before_any_request(self):
        for factory in ["not_a_module.factory", lambda: None, lambda: object()]:
            with (
                self.subTest(factory=type(factory)),
                override_settings(
                    AVATCADO={"API_KEY": "avat_test_local", "TRANSPORT_FACTORY": factory}
                ),
                self.assertRaises(ImproperlyConfigured),
            ):
                get_client()

    def test_network_failure_does_not_prevent_cleanup(self):
        def broken(request):
            raise httpx.ConnectError("unavailable")

        with (
            override_settings(
                AVATCADO={
                    "API_KEY": "avat_test_local",
                    "TRANSPORT_FACTORY": lambda: httpx.MockTransport(broken),
                }
            ),
            get_client() as client,
            self.assertRaises(NetworkError),
        ):
            client.rates.list()

    def test_numeric_loopback_is_accepted_only_when_explicit(self):
        with (
            override_settings(
                AVATCADO={"API_KEY": "avat_test_local", "BASE_URL": "http://127.0.0.1:8800"}
            ),
            get_client() as client,
        ):
            self.assertTrue(callable(client.rates.list))

    async def test_async_cancellation_is_propagated(self):
        closed = []

        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                raise asyncio.CancelledError()

            async def aclose(self):
                closed.append(True)

        with (
            override_settings(
                AVATCADO={"API_KEY": "avat_test_local", "ASYNC_TRANSPORT_FACTORY": Transport}
            ),
            self.assertRaises(asyncio.CancelledError),
        ):
            async with get_async_client() as client:
                await client.rates.list()
        self.assertEqual(closed, [True])

    async def test_async_transport_factory(self):
        with override_settings(
            AVATCADO={"API_KEY": "avat_test_local", "ASYNC_TRANSPORT_FACTORY": rates_transport}
        ):
            async with get_async_client() as client:
                self.assertEqual((await client.rates.list()).meta.request_id, "expected")

    def test_nested_fakes_reset_after_failure(self):
        with fake_avatcado() as outer:
            outer.vat("DE111111111", valid=True)
            with self.assertRaisesRegex(RuntimeError, "example"), fake_avatcado() as inner:
                inner.vat("DE000000000", valid=False)
                raise RuntimeError("example")
            with get_client() as client:
                self.assertTrue(client.vat.validate("DE111111111").data.valid)
        with self.assertRaises(ImproperlyConfigured):
            get_client()

    def test_unused_or_unexpected_calls_fail_locally(self):
        with self.assertRaises(AssertionError), fake_avatcado() as http:
            http.vat("DE111111111", valid=True)
        with self.assertRaises(AssertionError), fake_avatcado(), get_client() as client:
            client.rates.list()

    async def test_concurrent_async_contexts_do_not_share_replies(self):
        async def run(number, valid):
            with fake_avatcado() as http:
                http.vat(number, valid=valid)
                await asyncio.sleep(0)
                async with get_async_client() as client:
                    result = await client.vat.validate(number)
                return result.data.valid

        outcomes = await asyncio.gather(run("DE111111111", True), run("DE000000000", False))
        self.assertEqual(outcomes, [True, False])
