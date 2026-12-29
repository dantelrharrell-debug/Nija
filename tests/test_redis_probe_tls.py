"""Offline transport tests: authenticate Redis only after certificate verification."""
import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
import socket
import ssl
import types
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlparse, urlunparse


def isolated_probe() -> types.ModuleType:
    """Load probe functions without importing the bot startup package."""
    source = Path(__file__).resolve().parents[1] / "scripts/redis_endpoint_probe.py"
    tree = ast.parse(source.read_text())
    names = {"_ping_once", "_resp", "_read_line", "_read_resp", "_tls_auto_insecure",
             "main", "_redact", "_print_candidate_matrix", "_build_candidates",
             "_prioritized_alt_urls", "_is_tlsish_error"}
    selected = ast.Module(body=[node for node in tree.body
                                if isinstance(node, ast.FunctionDef) and node.name in names], type_ignores=[])
    module = types.ModuleType("isolated_redis_probe")
    module.__dict__.update(socket=socket, ssl=ssl, urlparse=urlparse,
                           get_all_redis_urls=lambda: [], parse_args=lambda: None)
    exec(compile(ast.fix_missing_locations(selected), str(source), "exec"), module.__dict__)
    return module


class RedisProbeTLSTests(unittest.TestCase):
    """Prevent credential transmission after TLS verification failures."""

    def probe_url(self) -> str:
        """Build an offline fixture with a reserved example host and fake password."""
        return urlunparse(("rediss", "default:synthetic@redis.example:6379", "", "", "", ""))

    def test_certificate_failure_closes_socket_without_auth_or_fallback(self) -> None:
        """A rejected certificate must abort before Redis credentials are sent."""
        probe = isolated_probe()
        raw = Mock()
        context = Mock()
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError("untrusted test certificate")
        with patch.object(socket, "create_connection", return_value=raw) as connect, \
                patch.object(ssl, "create_default_context", return_value=context), \
                patch.object(probe, "_tls_auto_insecure", return_value=True), \
                patch.object(probe, "_read_resp") as read:
            with self.assertRaises(ssl.SSLCertVerificationError):
                probe._ping_once(self.probe_url())
        connect.assert_called_once()
        context.wrap_socket.assert_called_once_with(raw, server_hostname="redis.example")
        raw.sendall.assert_not_called()
        read.assert_not_called()
        raw.close.assert_called_once()

    def test_verified_tls_authenticates_and_pings_then_closes_both_sockets(self) -> None:
        """Successful TLS keeps Redis AUTH/PING behavior and socket cleanup."""
        probe = isolated_probe()
        raw, wrapped, context = Mock(), Mock(), Mock()
        context.wrap_socket.return_value = wrapped
        with patch.object(socket, "create_connection", return_value=raw), \
                patch.object(ssl, "create_default_context", return_value=context), \
                patch.object(probe, "_read_resp", side_effect=["OK", "PONG"]):
            self.assertEqual(probe._ping_once(self.probe_url()), "PONG")
        context.wrap_socket.assert_called_once_with(raw, server_hostname="redis.example")
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(wrapped.sendall.call_count, 2)
        raw.sendall.assert_not_called()
        wrapped.close.assert_called_once()
        raw.close.assert_called_once()

    def test_default_context_requires_valid_certificate_and_hostname(self) -> None:
        """Use the standard trust store, required verification and hostname checks."""
        context = ssl.create_default_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_server_error_reply_does_not_escape_in_exception(self) -> None:
        """A server can reflect credentials in an error; discard its payload."""
        probe = isolated_probe()
        sock = Mock()
        sock.recv.side_effect = [b"-"] + [bytes([c]) for c in b"ERR private fixture\r\n"]
        with self.assertRaisesRegex(RuntimeError, "^Redis error reply$"):
            probe._read_resp(sock)

    def test_plaintext_credentials_are_rejected_before_connect(self) -> None:
        """The diagnostic must never send AUTH over an unencrypted socket."""
        probe = isolated_probe()
        url = self.probe_url().replace("rediss://", "redis://", 1)
        with patch.object(socket, "create_connection") as connect:
            with self.assertRaisesRegex(RuntimeError, "^Redis credentials require TLS$"):
                probe._ping_once(url)
        connect.assert_not_called()

    def test_plaintext_ping_without_credentials_remains_supported(self) -> None:
        """A credential-free local diagnostic can still issue a plain PING."""
        probe = isolated_probe()
        raw = Mock()
        with patch.object(socket, "create_connection", return_value=raw), \
                patch.object(probe, "_read_resp", return_value="PONG"):
            self.assertEqual(probe._ping_once("redis://localhost:6379"), "PONG")
        raw.sendall.assert_called_once_with(probe._resp(["PING"]))
        raw.close.assert_called_once()

    def test_unexpected_ping_response_fails_and_closes_socket(self) -> None:
        """Only a real PONG establishes successful connectivity."""
        probe = isolated_probe()
        raw, context = Mock(), Mock()
        context.wrap_socket.return_value = raw
        with patch.object(socket, "create_connection", return_value=raw), \
                patch.object(ssl, "create_default_context", return_value=context), \
                patch.object(probe, "_read_resp", side_effect=["OK", "private fixture"]):
            with self.assertRaisesRegex(RuntimeError, "^Unexpected Redis PING response$"):
                probe._ping_once(self.probe_url())
        raw.close.assert_called_once()

    def test_main_never_prints_transport_exception_contents(self) -> None:
        """Retain failure status without exposing credentials from exceptions."""
        probe = isolated_probe()
        args = types.SimpleNamespace(redis_url=self.probe_url(), retries=1, delay=0)
        output = io.StringIO()
        with patch.object(probe, "parse_args", return_value=args), \
                patch.object(probe, "_ping_once", side_effect=RuntimeError("private fixture " + self.probe_url())), \
                redirect_stdout(output):
            self.assertEqual(probe.main(), 1)
        self.assertNotIn("private fixture", output.getvalue())
        self.assertNotIn("synthetic", output.getvalue())
        self.assertIn("FAILED (RuntimeError)", output.getvalue())


if __name__ == "__main__":
    unittest.main()
