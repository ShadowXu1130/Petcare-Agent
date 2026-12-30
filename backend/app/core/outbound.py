"""Finite JSON reads for known outbound endpoints, without following redirects."""

import json
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint_url(
    url: str, *, host: str | None = None, loopback_http: bool = False
) -> str:
    value = urlsplit(url)
    local = value.hostname in {"127.0.0.1", "::1", "localhost"}
    if (
        not value.hostname
        or value.username is not None
        or value.fragment
        or (host and value.hostname != host)
        or (
            value.scheme != "https"
            and not (loopback_http and local and value.scheme == "http")
        )
    ):
        raise URLError("Invalid outbound endpoint.")
    return url


def bounded_json(request, *, timeout: float, max_bytes: int = 2_000_000):
    # Disable caller-controlled redirects even for already configured endpoints.
    with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError("Upstream JSON exceeded the response byte limit.")
    return json.loads(body)
