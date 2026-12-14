"""Bounded JSON HTTP transport for approved public discovery adapters."""

from __future__ import annotations

import json
import ssl
import socket
import urllib.error
import urllib.request
from typing import Mapping
from urllib.parse import urljoin, urlparse

from .base import DiscoveryProviderError


ALLOWED_LEVER_API_HOSTS = {"api.lever.co"}


class UrlLibJsonTransport:
    """GET-only HTTPS JSON transport with host allowlisting."""

    def __init__(self, allowed_hosts=None, opener=None, provider_label: str = "Lever API"):
        self.allowed_hosts = set(allowed_hosts or ALLOWED_LEVER_API_HOSTS)
        self.provider_label = provider_label
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(),
            SafeJsonRedirectHandler(self.allowed_hosts, provider_label=self.provider_label),
        )

    def get_json(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object:
        self._validate_url(url)
        request = urllib.request.Request(url, headers=dict(headers), method="GET")
        try:
            with self.opener.open(request, timeout=timeout_seconds) as response:
                final_url = response.geturl()
                self._validate_url(final_url)
                content_type = response.headers.get_content_type()
                if "json" not in content_type.lower():
                    raise DiscoveryProviderError(f"Unsupported content type: {content_type or 'unknown'}")
                raw = response.read(max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
            if exc.code == 429:
                suffix = f"; Retry-After: {retry_after}" if retry_after else ""
                raise DiscoveryProviderError(f"{self.provider_label} rate limit (HTTP 429){suffix}") from exc
            if 400 <= exc.code < 500:
                raise DiscoveryProviderError(f"{self.provider_label} client error: HTTP {exc.code}") from exc
            if exc.code >= 500:
                raise DiscoveryProviderError(f"{self.provider_label} server error: HTTP {exc.code}") from exc
            raise DiscoveryProviderError(f"{self.provider_label} HTTP error: HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise DiscoveryProviderError(f"Network timeout while contacting {self.provider_label}.") from exc
        except socket.timeout as exc:
            raise DiscoveryProviderError(f"Network timeout while contacting {self.provider_label}.") from exc
        except ssl.SSLError as exc:
            raise DiscoveryProviderError(f"TLS failure while contacting {self.provider_label}.") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise DiscoveryProviderError(f"Network failure while contacting {self.provider_label}: {reason}") from exc

        if len(raw) > max_response_bytes:
            raise DiscoveryProviderError(f"{self.provider_label} response exceeded configured size limit.")
        if not raw:
            raise DiscoveryProviderError(f"{self.provider_label} returned an empty response.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DiscoveryProviderError(f"{self.provider_label} response was not valid UTF-8.") from exc
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise DiscoveryProviderError(f"{self.provider_label} returned malformed JSON.") from exc

    def _validate_url(self, url: str) -> None:
        validate_json_api_url(url, self.allowed_hosts, provider_label=self.provider_label)


class SafeJsonRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate redirect targets before urllib can issue the redirected request."""

    def __init__(self, allowed_hosts=None, provider_label: str = "JSON API"):
        self.allowed_hosts = set(allowed_hosts or ALLOWED_LEVER_API_HOSTS)
        self.provider_label = provider_label
        super().__init__()

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(req.full_url, str(newurl))
        validate_json_api_url(target, self.allowed_hosts, provider_label=self.provider_label)
        return super().redirect_request(req, fp, code, msg, headers, target)


class SafeLeverRedirectHandler(SafeJsonRedirectHandler):
    """Backward-compatible Lever redirect handler name used by tests/docs."""

    def __init__(self, allowed_hosts=None):
        super().__init__(allowed_hosts=allowed_hosts, provider_label="Lever API")


def validate_json_api_url(url: str, allowed_hosts=None, provider_label: str = "JSON API") -> None:
    allowed_hosts = set(allowed_hosts or ALLOWED_LEVER_API_HOSTS)
    parsed = urlparse(str(url).strip())
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise DiscoveryProviderError(f"{provider_label} URL contains an invalid port.") from exc
    if parsed.scheme != "https":
        raise DiscoveryProviderError(f"{provider_label} URL must use HTTPS.")
    if not host or host not in allowed_hosts:
        raise DiscoveryProviderError(f"{provider_label} host is not allowlisted: {host or 'unknown'}")
    if parsed.username or parsed.password:
        raise DiscoveryProviderError(f"{provider_label} URL must not contain credentials.")
    if parsed.fragment:
        raise DiscoveryProviderError(f"{provider_label} URL must not contain a fragment.")
    if port not in {None, 443}:
        raise DiscoveryProviderError(f"{provider_label} URL must not use an arbitrary port.")


def validate_lever_api_url(url: str, allowed_hosts=None) -> None:
    validate_json_api_url(url, allowed_hosts=allowed_hosts, provider_label="Lever API")
