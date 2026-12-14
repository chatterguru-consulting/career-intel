"""Tests for bounded careers-URL and job-board detector (Slice E3.5)."""

from __future__ import annotations

import http.client
import socket
import urllib.error

import pytest

from career_intel import company_detector
from career_intel.company_detector import (
    CompanyDetectorApprovalError,
    CompanyDetectorError,
    CompanyDetectorPolicyError,
    HttpProbeResponse,
    _match_board_url,
    _read_body_bounded,
    detect_company_careers_source,
    validate_careers_url,
)

PUBLIC_DNS = lambda host: ["93.184.216.34"]


def test_unconfirmed_detection_never_touches_network():
    called = False

    def _forbidden_fetcher(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        nonlocal called
        called = True
        return HttpProbeResponse(url=url, status_code=200, headers={})

    with pytest.raises(CompanyDetectorApprovalError, match="Explicit user confirmation"):
        detect_company_careers_source(
            "https://careers.example.com/jobs",
            confirmed=False,
            fetcher=_forbidden_fetcher,
            resolver=PUBLIC_DNS,
        )
    assert called is False


def test_ssrf_private_ip_scheme_and_aggregator_guardrails():
    # Blocked aggregators
    for url in (
        "https://www.linkedin.com/jobs/search/?keywords=python",
        "https://indeed.com/cmp/example",
        "https://www.glassdoor.com/Jobs/example",
        "https://www.ziprecruiter.com/jobs",
    ):
        with pytest.raises(CompanyDetectorPolicyError, match="aggregator"):
            validate_careers_url(url, resolver=PUBLIC_DNS)

    # Non-HTTP(S) schemes, credentials, localhost, and private/metadata IPs
    for bad_url in (
        "file:///etc/passwd",
        "ftp://careers.example.com/jobs",
        "https://user:pass@careers.example.com/jobs",
        "http://localhost:8080/careers",
        "http://127.0.0.1/careers",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal-jobs",
        "http://intranet.internal/jobs",
    ):
        with pytest.raises(CompanyDetectorPolicyError):
            validate_careers_url(bad_url, resolver=PUBLIC_DNS)

    # Public hostname resolving to private IP (DNS rebinding / internal SSRF)
    with pytest.raises(CompanyDetectorPolicyError, match="non-public IP"):
        validate_careers_url("https://careers.example.com", resolver=lambda host: ["10.1.2.3"])

    # Redirecting from a public host to a metadata/private IP must be blocked mid-chain.
    def _evil_redirect(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        return HttpProbeResponse(
            url=url,
            status_code=302,
            headers={"Location": "https://169.254.169.254/latest/meta-data/"},
        )

    with pytest.raises(CompanyDetectorPolicyError, match="non-public IP"):
        detect_company_careers_source(
            "https://careers.example.com",
            confirmed=True,
            fetcher=_evil_redirect,
            resolver=PUBLIC_DNS,
        )


@pytest.mark.parametrize(
    "start_url,html,expected_provider,expected_ident,expected_adapter",
    [
        (
            "https://careers.cedarcloud.example/jobs",
            '<iframe src="https://boards.greenhouse.io/embed/job_board?for=cedarcloud"></iframe>',
            "greenhouse",
            "cedarcloud",
            True,
        ),
        (
            "https://jobs.lever.co/harborlabs",
            "<html><body>Open roles</body></html>",
            "lever",
            "harborlabs",
            True,
        ),
        (
            "https://careers.solstice.example",
            '<a href="https://jobs.ashbyhq.com/solstice-grid">View open roles</a>',
            "ashby",
            "solstice-grid",
            True,
        ),
        (
            "https://apexsensor.wd5.myworkdayjobs.com/en-US/Apex_External",
            "<html></html>",
            "workday",
            "apexsensor:Apex_External",
            True,
        ),
        (
            "https://careers-meridian.icims.com/jobs/intro",
            "<html></html>",
            "icims",
            "careers-meridian.icims.com",
            True,
        ),
        (
            "https://jobs.smartrecruiters.com/NorthstarRobotics",
            "<html></html>",
            "smartrecruiters",
            "NorthstarRobotics",
            False,
        ),
        (
            "https://careers.customcorp.example/openings",
            "<html><body>Email careers page without ATS</body></html>",
            "custom_careers_page",
            "",
            False,
        ),
    ],
)
def test_detects_supported_providers_and_never_auto_approves(
    start_url, html, expected_provider, expected_ident, expected_adapter
):
    def _mock_fetch(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        return HttpProbeResponse(
            url=url,
            status_code=200,
            headers={"content-type": "text/html"},
            body_bytes=html.encode("utf-8"),
        )

    result = detect_company_careers_source(
        start_url,
        confirmed=True,
        fetcher=_mock_fetch,
        resolver=PUBLIC_DNS,
    )
    assert result.discovery_provider == expected_provider
    assert result.source_identifier == expected_ident
    assert result.has_supported_adapter is expected_adapter
    assert result.approval_status == "pending_review"
    draft = result.to_draft_registry_entry()
    assert draft["approval_status"] == "pending_review"
    assert draft["policy_status"] == "needs_review"


def test_bounded_redirects_follow_valid_hops_and_cap_loops():
    def _one_hop(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        if "cedarcloud.example" in url:
            return HttpProbeResponse(
                url=url,
                status_code=301,
                headers={"Location": "https://job-boards.greenhouse.io/cedarcloud"},
            )
        return HttpProbeResponse(url=url, status_code=200, headers={}, body_bytes=b"<html></html>")

    res = detect_company_careers_source(
        "https://cedarcloud.example/careers",
        company_name="Cedar Cloud",
        confirmed=True,
        fetcher=_one_hop,
        resolver=PUBLIC_DNS,
    )
    assert res.discovery_provider == "greenhouse"
    assert res.source_identifier == "cedarcloud"
    assert len(res.redirect_chain) == 2
    assert res.canonical_company_name == "Cedar Cloud"

    # Infinite redirect loop fails cleanly at max_redirects.
    def _loop(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        return HttpProbeResponse(url=url, status_code=302, headers={"Location": url})

    with pytest.raises(CompanyDetectorPolicyError, match="maximum redirect limit"):
        detect_company_careers_source(
            "https://careers.example.com/loop",
            confirmed=True,
            max_redirects=2,
            fetcher=_loop,
            resolver=PUBLIC_DNS,
        )


def test_default_fetcher_connects_to_vetted_address_without_proxy(monkeypatch):
    # A rebinding resolver would answer loopback on the second lookup; the fetcher must never
    # look the name up again, must ignore proxy settings, and must dial the vetted address.
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
    monkeypatch.setenv("https_proxy", "http://proxy.example.com:3128")

    def _rebound_getaddrinfo(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    dialled: list[tuple[str, int]] = []

    def _record_connection(address, *args, **kwargs):
        dialled.append(tuple(address))
        raise ConnectionRefusedError("refused in test")

    monkeypatch.setattr(socket, "getaddrinfo", _rebound_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", _record_connection)

    with pytest.raises(CompanyDetectorError, match="Could not fetch careers URL") as excinfo:
        detect_company_careers_source(
            "https://careers.example.com/jobs",
            confirmed=True,
            resolver=PUBLIC_DNS,
        )
    assert not isinstance(excinfo.value, CompanyDetectorPolicyError)
    assert dialled == [("93.184.216.34", 443)]


def test_shared_and_special_purpose_addresses_are_refused():
    for addr in ("100.64.0.1", "192.0.2.10", "198.18.0.1", "0.0.0.0", "::ffff:127.0.0.1"):
        with pytest.raises(CompanyDetectorPolicyError, match="non-public IP"):
            validate_careers_url("https://careers.example.com", resolver=lambda host, a=addr: [a])
    with pytest.raises(CompanyDetectorPolicyError, match="non-public IP"):
        validate_careers_url("https://100.64.0.1/careers", resolver=PUBLIC_DNS)


@pytest.mark.parametrize(
    "location,message",
    [
        ("http://careers.example.com/plain", "only https"),
        ("https://careers.example.com:8443/jobs", "port 8443"),
    ],
)
def test_redirect_hops_must_stay_https_on_port_443(location, message):
    def _redirect(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        return HttpProbeResponse(url=url, status_code=302, headers={"Location": location})

    with pytest.raises(CompanyDetectorPolicyError, match=message):
        detect_company_careers_source(
            "https://careers.example.com/start",
            confirmed=True,
            fetcher=_redirect,
            resolver=PUBLIC_DNS,
        )


def test_initial_url_must_be_https_on_port_443():
    with pytest.raises(CompanyDetectorPolicyError, match="only https"):
        validate_careers_url("http://careers.example.com/jobs", resolver=PUBLIC_DNS)
    with pytest.raises(CompanyDetectorPolicyError, match="port 8080"):
        validate_careers_url("https://careers.example.com:8080/jobs", resolver=PUBLIC_DNS)
    assert (
        validate_careers_url("https://Careers.Example.COM:443/jobs", resolver=PUBLIC_DNS)
        == "https://careers.example.com/jobs"
    )


def test_every_redirect_hop_is_repinned(monkeypatch):
    addresses = {"careers.example.com": ["93.184.216.34"], "jobs.example.org": ["93.184.216.35"]}
    calls: list[tuple[str, tuple[str, ...]]] = []

    def _fake_pinned_fetch(url, pinned, timeout, max_bytes):
        calls.append((url, tuple(pinned)))
        if "careers.example.com" in url:
            return HttpProbeResponse(
                url=url, status_code=301, headers={"Location": "https://jobs.example.org/open"}
            )
        return HttpProbeResponse(url=url, status_code=200, headers={}, body_bytes=b"<html></html>")

    monkeypatch.setattr(company_detector, "_pinned_single_hop_fetch", _fake_pinned_fetch)
    result = detect_company_careers_source(
        "https://careers.example.com/start",
        confirmed=True,
        resolver=lambda host: addresses[host],
    )
    assert calls == [
        ("https://careers.example.com/start", ("93.184.216.34",)),
        ("https://jobs.example.org/open", ("93.184.216.35",)),
    ]
    assert result.final_url == "https://jobs.example.org/open"


def test_full_width_hosts_are_normalized_before_aggregator_and_board_checks():
    full_width_linkedin = "ｌｉｎｋｅｄｉｎ.com"
    with pytest.raises(CompanyDetectorPolicyError, match="aggregator"):
        validate_careers_url(f"https://{full_width_linkedin}/jobs", resolver=PUBLIC_DNS)
    with pytest.raises(CompanyDetectorPolicyError, match="aggregator"):
        validate_careers_url("https://WWW.LinkedIn.com./jobs", resolver=PUBLIC_DNS)
    assert _match_board_url(f"https://{full_width_linkedin}/jobs/view/1") is None

    full_width_lever = "ＪＯＢＳ.lever.co"
    assert _match_board_url(f"https://{full_width_lever}/harborlabs") == (
        "lever",
        "harborlabs",
        "https://jobs.lever.co/harborlabs",
    )


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.URLError("connection refused"),
        http.client.RemoteDisconnected("closed"),
        TimeoutError("timed out"),
    ],
)
def test_transport_errors_are_wrapped(exc):
    def _failing(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        raise exc

    with pytest.raises(CompanyDetectorError, match="Could not fetch careers URL"):
        detect_company_careers_source(
            "https://careers.example.com/jobs",
            confirmed=True,
            fetcher=_failing,
            resolver=PUBLIC_DNS,
        )


def test_protocol_relative_embed_links_are_detected():
    html = '<iframe src="//boards.greenhouse.io/embed/job_board?for=cedarcloud"></iframe>'

    def _page(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        return HttpProbeResponse(url=url, status_code=200, headers={}, body_bytes=html.encode())

    result = detect_company_careers_source(
        "https://careers.cedarcloud.example/jobs",
        confirmed=True,
        fetcher=_page,
        resolver=PUBLIC_DNS,
    )
    assert result.discovery_provider == "greenhouse"
    assert result.source_identifier == "cedarcloud"


def test_smartrecruiters_has_no_stale_warning_and_skips_non_token_segments():
    def _page(url: str, timeout: int, max_bytes: int) -> HttpProbeResponse:
        return HttpProbeResponse(url=url, status_code=200, headers={}, body_bytes=b"<html></html>")

    result = detect_company_careers_source(
        "https://jobs.smartrecruiters.com/NorthstarRobotics",
        confirmed=True,
        fetcher=_page,
        resolver=PUBLIC_DNS,
    )
    assert result.discovery_provider == "smartrecruiters"
    assert result.warnings == ()

    for segment in ("jobs", "embed", "careers", "en"):
        assert _match_board_url(f"https://jobs.smartrecruiters.com/{segment}/123") is None


class _DripResponse:
    def __init__(self, chunk: bytes, clock_step: float, clock: list[float]):
        self._chunk = chunk
        self._step = clock_step
        self._clock = clock
        self.calls = 0

    def read1(self, n: int) -> bytes:
        self.calls += 1
        self._clock[0] += self._step
        return self._chunk[:n]


def test_body_read_has_total_time_budget_and_byte_cap():
    now = [0.0]
    slow = _DripResponse(b"x", clock_step=1.0, clock=now)
    with pytest.raises(CompanyDetectorError, match="longer than 5 seconds"):
        _read_body_bounded(slow, 4096, 5.0, clock=lambda: now[0])
    assert slow.calls <= 6

    now = [0.0]
    fast = _DripResponse(b"y" * 10_000, clock_step=0.0, clock=now)
    body = _read_body_bounded(fast, 2048, 5.0, clock=lambda: now[0])
    assert body == b"y" * 2048
