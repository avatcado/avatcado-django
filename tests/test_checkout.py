from django.test import SimpleTestCase, override_settings

from avatcado_django.testing import fake_avatcado


@override_settings(ROOT_URLCONF="examples.checkout", ALLOWED_HOSTS=["testserver"])
class CheckoutTests(SimpleTestCase):
    def test_test_key_is_explicitly_simulated_in_the_example(self):
        from .test_decisions import answer, config

        with config(answer(mode="test", source="test"), "avat_test_synthetic"):
            response = self.client.post("/checkout/", {"vat": "DE111111111"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"status": "simulated"})

    def test_application_handles_fresh_negative_malformed_outage_and_stale(self):
        with fake_avatcado() as http:
            http.vat("DE111111111", valid=True)
            http.vat("DE000000000", valid=False)
            http.error(503, "upstream_unavailable")
            http.vat("DE555555555", valid=False, source_status="unavailable", stale=True)
            for value, code, status in (
                ("DE111111111", 200, "registered"),
                ("DE000000000", 422, "unregistered"),
                ("DE123", 422, "format"),
                ("ZZ123", 422, "unsupported"),
                ("DE999999999", 503, "pending"),
                ("DE555555555", 409, "review"),
            ):
                response = self.client.post("/checkout/", {"vat": value})
                self.assertEqual(response.status_code, code)
                self.assertEqual(response.json(), {"status": status})
                self.assertNotIn(value.encode(), response.content)
            self.assertEqual(http.call_count, 4)

    def test_wrong_method_never_sends_customer_input(self):
        with fake_avatcado() as http:
            self.assertEqual(self.client.get("/checkout/").status_code, 405)
            self.assertEqual(http.call_count, 0)
