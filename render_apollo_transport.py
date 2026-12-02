"""Keep authenticated Apollo requests on their original fixed HTTPS endpoint."""
from __future__ import annotations

from http.client import HTTPResponse
from urllib.error import HTTPError
from urllib.request import HTTPErrorProcessor, Request, build_opener


class _RejectApolloRedirects(HTTPErrorProcessor):
    """Reject every redirect before urllib can forward an authenticated request."""

    def http_response(self, request: Request, response: HTTPResponse) -> HTTPResponse:
        if 300 <= response.code < 400:
            response.close()
            raise HTTPError(
                request.full_url, response.code, "Apollo redirects are disabled", response.headers, None,
            )
        return super().http_response(request, response)

    https_response = http_response


def open_apollo_request(request: Request, *, timeout: float) -> HTTPResponse:
    """Preserve standard TLS/proxy behavior without installing a global opener.

    Callers own successful responses and ordinary HTTP error bodies, including
    the bounded validation details used by the CRM's HTTP 422 recovery path.
    Redirect responses are closed here without reading or following them.
    """
    return build_opener(_RejectApolloRedirects()).open(request, timeout=timeout)
