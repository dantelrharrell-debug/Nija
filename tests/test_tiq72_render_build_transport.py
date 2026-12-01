"""Isolated transport tests: no Render API calls or credentials."""

import http.client
import io
import json
import unittest
from unittest.mock import Mock, patch

from scripts import tiq72_update_isolated_render_build as build


class TestRenderBuildTransport(unittest.TestCase):
    operator_fixture = "isolated-fixture-value"

    def response(self, body, status=200):
        response = io.BytesIO(body)
        response.status = status
        return response

    def test_requests_only_use_fixed_render_https_endpoint(self):
        for method, payload in (("GET", None), ("PATCH", {"serviceDetails": {"buildCommand": build.NEW_BUILD}})):
            with self.subTest(method=method):
                connection = Mock()
                connection.getresponse.return_value = self.response(b'{"service":"fixture"}')
                with patch.object(http.client, "HTTPSConnection", return_value=connection) as connect:
                    self.assertEqual(build.http_json(method, self.operator_fixture, payload), {"service": "fixture"})
                connect.assert_called_once_with("api.render.com", timeout=12)
                args, kwargs = connection.request.call_args
                self.assertEqual(args, (method, f"/v1/services/{build.SERVICE}"))
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + self.operator_fixture)
                self.assertEqual(json.loads(kwargs["body"]) if kwargs["body"] else None, payload)
                connection.close.assert_called_once()

    def test_redirect_status_is_rejected_without_a_second_request(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                connection = Mock()
                connection.getresponse.return_value = self.response(b"", status)
                with patch.object(http.client, "HTTPSConnection", return_value=connection) as connect:
                    with self.assertRaisesRegex(build.GuardDenied, "^render_api_unexpected_status$"):
                        build.http_json("GET", self.operator_fixture)
                connect.assert_called_once()
                connection.request.assert_called_once()
                connection.close.assert_called_once()

    def test_provider_failure_is_sanitized_and_closes_connection(self):
        connection = Mock()
        connection.getresponse.side_effect = http.client.HTTPException("private fixture diagnostic")
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            with self.assertRaisesRegex(build.GuardDenied, "^render_api_unavailable_or_denied$"):
                build.http_json("GET", self.operator_fixture)
        connection.close.assert_called_once()

    def test_untrusted_response_is_not_returned(self):
        cases = ((b"x" * 131073, "render_api_response_too_large"),
                 (b"[]", "render_api_response_shape_invalid"),
                 (b"not JSON", "render_api_unavailable_or_denied"))
        for body, error in cases:
            with self.subTest(error=error):
                connection = Mock()
                connection.getresponse.return_value = self.response(body)
                with patch.object(http.client, "HTTPSConnection", return_value=connection):
                    with self.assertRaisesRegex(build.GuardDenied, "^" + error + "$"):
                        build.http_json("GET", self.operator_fixture)
                connection.close.assert_called_once()

    def test_input_guards_reject_before_connection(self):
        with patch.object(http.client, "HTTPSConnection") as connect:
            with self.assertRaisesRegex(build.GuardDenied, "^invalid_http_method$"):
                build.http_json("DELETE", self.operator_fixture)
            with self.assertRaisesRegex(build.GuardDenied, "^protected_render_api_key_required$"):
                build.http_json("GET", "")
        connect.assert_not_called()


    def test_configuration_write_still_requires_exact_approval(self):
        service = {
            "id": build.SERVICE,
            "ownerId": build.WORKSPACE,
            "name": build.NAME,
            "repo": build.REPO,
            "branch": "main",
            "rootDir": "",
            "type": "web_service",
            "autoDeployTrigger": "off",
            "serviceDetails": {"envSpecificDetails": {
                "startCommand": build.START, "buildCommand": build.OLD_BUILD,
            }},
        }
        request = Mock(return_value=service)
        with self.assertRaisesRegex(build.GuardDenied, "^operator_review_required$"):
            build.reconcile_build(apply=True, request=request, token=self.operator_fixture)
        request.assert_called_once_with("GET", self.operator_fixture)
        request.reset_mock()
        self.assertEqual(
            build.reconcile_build(apply=False, request=request, token=self.operator_fixture),
            "reviewed_isolated_test_build_change_ready_not_applied",
        )
        request.assert_called_once_with("GET", self.operator_fixture)


if __name__ == "__main__":
    unittest.main()
