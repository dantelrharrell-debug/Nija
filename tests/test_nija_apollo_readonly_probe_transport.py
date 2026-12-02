"""Apollo diagnostic transport coverage with in-process fakes only."""

import http.client
import io
import json
import os
import secrets
import unittest
from unittest.mock import Mock, patch

from scripts import nija_apollo_readonly_probe as probe


class TestApolloReadonlyProbeTransport(unittest.TestCase):
    def setUp(self):
        self.fixture_key = secrets.token_hex(16)

    def response(self, body=b"{}", status=200):
        response = io.BytesIO(body)
        response.status = status
        return response

    def test_only_approved_verb_and_path_reach_apollo(self):
        with patch.dict(os.environ, {"APOLLO_API_KEY": self.fixture_key}):
            for path, method, data in (("/auth/health", "GET", None),
                                       ("/users/api_profile", "GET", None),
                                       ("/contacts/search", "POST", {"per_page": 1})):
                with self.subTest(path=path):
                    connection = Mock()
                    connection.getresponse.return_value = self.response()
                    with patch.object(http.client, "HTTPSConnection", return_value=connection) as connect:
                        self.assertEqual(probe._safe_request(path, data=data), {})
                    connect.assert_called_once_with("api.apollo.io", timeout=12.0)
                    args, kwargs = connection.request.call_args
                    self.assertEqual(args, (method, "/api/v1" + path))
                    self.assertEqual(kwargs["headers"]["x-api-key"], self.fixture_key)
                    self.assertEqual(json.loads(kwargs["body"]) if kwargs["body"] else None, data)
                    connection.close.assert_called_once()

    def test_redirect_is_refused_and_no_second_request_occurs(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                connection = Mock()
                connection.getresponse.return_value = self.response(status=status)
                with patch.dict(os.environ, {"APOLLO_API_KEY": self.fixture_key}), \
                        patch.object(http.client, "HTTPSConnection", return_value=connection) as connect:
                    self.assertEqual(probe._safe_request("/auth/health"), {"_error": f"http_{status}"})
                connect.assert_called_once()
                connection.request.assert_called_once()
                connection.close.assert_called_once()

    def test_missing_credentials_and_non_read_diagnostic_use_never_connect(self):
        with patch.object(http.client, "HTTPSConnection") as connect:
            with patch.dict(os.environ, {"APOLLO_API_KEY": ""}):
                self.assertEqual(probe.check(), {"key_present": False, "status": "blocked_missing_key"})
            with patch.dict(os.environ, {"APOLLO_API_KEY": self.fixture_key}):
                for path, data in (("/unknown", None), ("/auth/health", {}), ("/contacts/search", None)):
                    self.assertEqual(probe._safe_request(path, data=data),
                                     {"_error": "unexpected_endpoint_or_method"})
            connect.assert_not_called()

    def test_response_overflow_and_bad_json_are_sanitized(self):
        for body, category in ((b"x" * 100_001, "response_too_large"),
                               (b"diagnostic-only", "invalid_json"),
                               (b"[]", "unexpected_json_shape")):
            with self.subTest(category=category):
                connection = Mock()
                connection.getresponse.return_value = self.response(body=body)
                with patch.dict(os.environ, {"APOLLO_API_KEY": self.fixture_key}), \
                        patch.object(http.client, "HTTPSConnection", return_value=connection):
                    self.assertEqual(probe._safe_request("/auth/health"), {"_error": category})
                connection.close.assert_called_once()

    def test_operator_output_contains_counts_not_contact_records(self):
        replies = [{"healthy": True, "is_logged_in": True},
                   {"user": {"team_id": probe._EXPECTED_NIJA_TEAM}},
                   {"contacts": [{"name": "synthetic-private-record"}],
                    "pagination": {"total_entries": 1}}]
        with patch.dict(os.environ, {"APOLLO_API_KEY": self.fixture_key}), \
                patch.object(probe, "_safe_request", side_effect=replies):
            result = probe.check()
        self.assertEqual(result, {"key_present": True, "auth": "healthy",
                                  "profile": "expected_workspace", "contacts_search": "returned_contacts",
                                  "saved_contacts_reported": 1, "status": "ok"})


if __name__ == "__main__":
    unittest.main()
