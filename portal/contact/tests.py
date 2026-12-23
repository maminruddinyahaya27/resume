from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from .broker import BrokerUnavailable

VALID = {
    "name": "Amin",
    "email": "amin@example.com",
    "subject": "Contract work",
    "message": "Hi, I would like to discuss a backend project with you.",
}


class ContactApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

    def post(self, payload, **extra):
        return self.client.post(
            "/api/contact/",
            data=__import__("json").dumps(payload),
            content_type="application/json",
            **extra,
        )

    @mock.patch("contact.views.publish_contact", return_value="11111111-1111-4111-8111-111111111111")
    def test_valid_message_is_queued(self, publish):
        response = self.post(VALID)
        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertEqual(body["status"], "queued")
        self.assertEqual(body["id"], "11111111-1111-4111-8111-111111111111")
        self.assertEqual(publish.call_count, 1)
        cleaned = publish.call_args.args[0]
        self.assertEqual(cleaned["email"], "amin@example.com")
        self.assertIn("x-client-ip", publish.call_args.kwargs["headers"])

    @mock.patch("contact.views.publish_contact")
    def test_invalid_email_is_rejected(self, publish):
        response = self.post({**VALID, "email": "not-an-email"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "validation_error")
        self.assertTrue(any("email" in field for field in response.json()["fields"]))
        publish.assert_not_called()

    @mock.patch("contact.views.publish_contact")
    def test_short_message_is_rejected(self, publish):
        response = self.post({**VALID, "message": "hi"})
        self.assertEqual(response.status_code, 400)
        publish.assert_not_called()

    @mock.patch("contact.views.publish_contact")
    def test_honeypot_returns_fake_success(self, publish):
        response = self.post({**VALID, "website": "http://spam.example"})
        self.assertEqual(response.status_code, 202)
        publish.assert_not_called()

    @mock.patch("contact.views.publish_contact", side_effect=BrokerUnavailable("down"))
    def test_broker_down_returns_503(self, publish):
        response = self.post(VALID)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "queue_unavailable")

    @mock.patch("contact.views.publish_contact", return_value="11111111-1111-4111-8111-111111111111")
    @override_settings(RATE_LIMIT_MAX=2, RATE_LIMIT_WINDOW_SECONDS=600)
    def test_rate_limit(self, publish):
        self.assertEqual(self.post(VALID).status_code, 202)
        self.assertEqual(self.post(VALID).status_code, 202)
        response = self.post(VALID)
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)

    @mock.patch("contact.views.publish_contact", return_value="11111111-1111-4111-8111-111111111111")
    def test_cors_allows_portfolio_origin(self, publish):
        response = self.post(VALID, HTTP_ORIGIN="https://maminruddinyahaya27.github.io")
        self.assertEqual(response["Access-Control-Allow-Origin"], "https://maminruddinyahaya27.github.io")

        response = self.post(VALID, HTTP_ORIGIN="https://evil.example")
        self.assertNotIn("Access-Control-Allow-Origin", response)

    def test_options_preflight(self):
        response = self.client.options(
            "/api/contact/", HTTP_ORIGIN="http://127.0.0.1:8080", HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST"
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["Access-Control-Allow-Origin"], "http://127.0.0.1:8080")

    def test_status_unknown_id_is_queued(self):
        response = self.client.get("/api/contact/22222222-2222-4222-8222-222222222222/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "queued")

    def test_status_invalid_id_is_404(self):
        response = self.client.get("/api/contact/not-a-uuid/")
        self.assertEqual(response.status_code, 404)
