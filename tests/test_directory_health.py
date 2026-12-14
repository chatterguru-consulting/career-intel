"""Mocked-HTTP unit tests for directory health check and stale-source reporting (Slice E3.2)."""

from __future__ import annotations

import json
from pathlib import Path

from career_intel.company_directory import DirectoryCompany, DirectoryPack
from career_intel.directory_health import (
    ProbeOutcome,
    render_health_report_markdown,
    run_directory_health_check,
    write_health_report,
)


def _sample_pack() -> DirectoryPack:
    return DirectoryPack(
        schema_version="1",
        pack_id="sample_pack",
        display_name="Sample Pack",
        description="Mocked HTTP test pack.",
        upkeep_owner="Test Owner",
        companies=(
            DirectoryCompany(
                pack_id="sample_pack",
                canonical_company_name="Alpha Live Corp",
                official_careers_url="https://careers.alpha.example/jobs",
                careers_domain="careers.alpha.example",
                mission_summary="Live company.",
                size_band="midsize",
                remote_posture="hybrid",
                hub_metros=("Austin TX",),
                industry_tags=("software",),
                discovery_provider="greenhouse",
                source_identifier="alphacorp",
            ),
            DirectoryCompany(
                pack_id="sample_pack",
                canonical_company_name="Beta Moved Inc",
                official_careers_url="https://careers.beta.example/jobs",
                careers_domain="careers.beta.example",
                mission_summary="Moved careers page.",
                size_band="midsize",
                remote_posture="hybrid",
                hub_metros=("Seattle WA",),
                industry_tags=("cloud",),
                discovery_provider="custom_careers_page",
            ),
            DirectoryCompany(
                pack_id="sample_pack",
                canonical_company_name="Gamma Dead Labs",
                official_careers_url="https://careers.gamma.example/jobs",
                careers_domain="careers.gamma.example",
                mission_summary="Dead 404 careers page.",
                size_band="startup",
                remote_posture="remote_first",
                hub_metros=("Remote US",),
                industry_tags=("robotics",),
                discovery_provider="custom_careers_page",
            ),
            DirectoryCompany(
                pack_id="sample_pack",
                canonical_company_name="Delta Blocked Co",
                official_careers_url="https://careers.delta.example/jobs",
                careers_domain="careers.delta.example",
                mission_summary="Rate-limited or bot-blocked page.",
                size_band="growth",
                remote_posture="hybrid",
                hub_metros=("Denver CO",),
                industry_tags=("energy",),
                discovery_provider="custom_careers_page",
            ),
            DirectoryCompany(
                pack_id="sample_pack",
                canonical_company_name="Epsilon Aggregator Redirect",
                official_careers_url="https://careers.epsilon.example/jobs",
                careers_domain="careers.epsilon.example",
                mission_summary="Redirects onto LinkedIn.",
                size_band="startup",
                remote_posture="hybrid",
                hub_metros=("Boston MA",),
                industry_tags=("biotech",),
                discovery_provider="custom_careers_page",
            ),
            DirectoryCompany(
                pack_id="sample_pack",
                canonical_company_name="Zeta Dead Board Corp",
                official_careers_url="https://careers.zeta.example/jobs",
                careers_domain="careers.zeta.example",
                mission_summary="Live homepage but dead ATS board.",
                size_band="midsize",
                remote_posture="hybrid",
                hub_metros=("Austin TX",),
                industry_tags=("fintech",),
                discovery_provider="ashby",
                source_identifier="zetadead",
            ),
        ),
    )


def test_directory_health_check_classifies_live_moved_dead_and_policy_blocked_never_drops(
    tmp_path,
):
    responses = {
        "https://careers.alpha.example/jobs": ProbeOutcome(
            requested_url="https://careers.alpha.example/jobs",
            final_url="https://careers.alpha.example/jobs",
            http_status=200,
        ),
        "https://job-boards.greenhouse.io/alphacorp": ProbeOutcome(
            requested_url="https://job-boards.greenhouse.io/alphacorp",
            final_url="https://job-boards.greenhouse.io/alphacorp",
            http_status=200,
        ),
        "https://careers.beta.example/jobs": ProbeOutcome(
            requested_url="https://careers.beta.example/jobs",
            final_url="https://jobs.beta-new.example/openings",
            http_status=200,
            redirect_codes=(301,),
        ),
        "https://careers.gamma.example/jobs": ProbeOutcome(
            requested_url="https://careers.gamma.example/jobs",
            final_url="https://careers.gamma.example/jobs",
            http_status=404,
        ),
        "https://careers.delta.example/jobs": ProbeOutcome(
            requested_url="https://careers.delta.example/jobs",
            final_url="https://careers.delta.example/jobs",
            http_status=403,
        ),
        "https://careers.epsilon.example/jobs": ProbeOutcome(
            requested_url="https://careers.epsilon.example/jobs",
            final_url="https://www.linkedin.com/company/epsilon/jobs/",
            http_status=200,
            redirect_codes=(302,),
        ),
        "https://careers.zeta.example/jobs": ProbeOutcome(
            requested_url="https://careers.zeta.example/jobs",
            final_url="https://careers.zeta.example/jobs",
            http_status=200,
        ),
        "https://jobs.ashbyhq.com/zetadead": ProbeOutcome(
            requested_url="https://jobs.ashbyhq.com/zetadead",
            final_url="https://jobs.ashbyhq.com/zetadead",
            http_status=404,
        ),
    }

    def fake_probe(url: str, timeout: float) -> ProbeOutcome:
        return responses[url]

    report = run_directory_health_check(
        [_sample_pack()],
        probe=fake_probe,
        checked_at="2026-12-04T12:00:00Z",
    )

    # Never silently drops any company (all 6 present).
    assert report.total_companies == 6
    assert len(report.entries) == 6
    by_name = {e.canonical_company_name: e for e in report.entries}

    assert by_name["Alpha Live Corp"].overall_status == "live"
    assert by_name["Alpha Live Corp"].needs_attention is False
    assert by_name["Alpha Live Corp"].board_status == "live"

    assert by_name["Beta Moved Inc"].overall_status == "moved"
    assert by_name["Beta Moved Inc"].needs_attention is True
    assert by_name["Beta Moved Inc"].careers_final_url == "https://jobs.beta-new.example/openings"

    assert by_name["Gamma Dead Labs"].overall_status == "dead"
    assert by_name["Gamma Dead Labs"].needs_attention is True

    assert by_name["Delta Blocked Co"].overall_status == "policy_blocked"
    assert by_name["Epsilon Aggregator Redirect"].overall_status == "policy_blocked"

    # Live careers page + dead ATS board escalates overall status to dead.
    assert by_name["Zeta Dead Board Corp"].careers_status == "live"
    assert by_name["Zeta Dead Board Corp"].board_status == "dead"
    assert by_name["Zeta Dead Board Corp"].overall_status == "dead"

    assert report.flagged_count == 5
    assert report.counts_by_status == {
        "live": 1,
        "moved": 1,
        "dead": 2,
        "policy_blocked": 2,
        "error": 0,
    }

    json_out = tmp_path / "health.json"
    md_out = tmp_path / "health.md"
    write_health_report(report, json_path=json_out, markdown_path=md_out)
    parsed = json.loads(json_out.read_text(encoding="utf-8"))
    assert parsed["total_companies"] == 6
    assert parsed["flagged_count"] == 5

    md_text = render_health_report_markdown(report)
    assert "Alpha Live Corp" in md_text
    assert "Zeta Dead Board Corp" in md_text
    assert md_out.read_text(encoding="utf-8") == md_text


# --- Review additions: the real probe, classification edges and the scheduled CLI. ---

import email.message
import socket
import urllib.error

import pytest

import career_intel.directory_health as dh
from career_intel.directory_health import classify_probe_outcome, default_http_probe


class _Resp:
    def __init__(self, status: int, location: str = ""):
        self.status = status
        self.headers = email.message.Message()
        if location:
            self.headers["Location"] = location

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeOpener:
    """Answers (method, url) pairs from a table; records every request it sees."""

    def __init__(self, table):
        self.table = table
        self.calls: list[tuple[str, str]] = []

    def open(self, req, timeout=None):
        key = (req.get_method(), req.full_url)
        self.calls.append(key)
        answer = self.table.get(key, self.table.get(("*", req.full_url)))
        if isinstance(answer, BaseException):
            raise answer
        status, location = answer
        if status >= 400:
            headers = email.message.Message()
            raise urllib.error.HTTPError(req.full_url, status, "err", headers, None)
        return _Resp(status, location)


def _public_dns(monkeypatch, overrides=None):
    overrides = overrides or {}

    def fake_getaddrinfo(host, port, *args, **kwargs):
        ip = overrides.get(host, "93.184.216.34")
        if isinstance(ip, BaseException):
            raise ip
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(dh.socket, "getaddrinfo", fake_getaddrinfo)


def _use_opener(monkeypatch, opener):
    def build(pinned_ip):
        opener.pinned.append(pinned_ip)
        return opener

    opener.pinned = []
    monkeypatch.setattr(dh, "_build_opener", build)


def test_head_error_is_retried_with_get(monkeypatch):
    _public_dns(monkeypatch)
    opener = _FakeOpener(
        {
            ("HEAD", "https://careers.alpha.example/jobs"): (403, ""),
            ("GET", "https://careers.alpha.example/jobs"): (200, ""),
        }
    )
    _use_opener(monkeypatch, opener)
    outcome = default_http_probe("https://careers.alpha.example/jobs", 1.0)
    assert outcome.http_status == 200
    assert opener.calls == [
        ("HEAD", "https://careers.alpha.example/jobs"),
        ("GET", "https://careers.alpha.example/jobs"),
    ]
    assert classify_probe_outcome(outcome)[0] == "live"


def test_every_redirect_hop_is_checked_before_it_is_requested(monkeypatch):
    _public_dns(monkeypatch, {"intranet.alpha.example": "10.0.0.5"})
    opener = _FakeOpener(
        {
            ("*", "https://careers.alpha.example/jobs"): (302, "https://intranet.alpha.example/x"),
        }
    )
    _use_opener(monkeypatch, opener)
    outcome = default_http_probe("https://careers.alpha.example/jobs", 1.0)
    assert outcome.policy_blocked is True
    assert all(url != "https://intranet.alpha.example/x" for _, url in opener.calls)
    assert classify_probe_outcome(outcome)[0] == "policy_blocked"


@pytest.mark.parametrize("ip", ["100.64.0.9", "0.0.0.0", "::ffff:127.0.0.1", "169.254.169.254", "::1"])
def test_non_public_resolved_addresses_are_blocked(monkeypatch, ip):
    _public_dns(monkeypatch, {"careers.alpha.example": ip})
    opener = _FakeOpener({})
    _use_opener(monkeypatch, opener)
    outcome = default_http_probe("https://careers.alpha.example/jobs", 1.0)
    assert outcome.policy_blocked is True
    assert opener.calls == []


def test_redirect_onto_aggregator_and_odd_port_are_blocked(monkeypatch):
    _public_dns(monkeypatch)
    opener = _FakeOpener(
        {
            ("*", "https://careers.alpha.example/jobs"): (301, "https://www.indeed.com/cmp/alpha"),
            ("*", "https://careers.beta.example/jobs"): (302, "https://careers.beta.example:8443/jobs"),
        }
    )
    _use_opener(monkeypatch, opener)
    assert default_http_probe("https://careers.alpha.example/jobs", 1.0).policy_blocked
    assert default_http_probe("https://careers.beta.example/jobs", 1.0).policy_blocked


def test_redirect_cap_and_relative_location(monkeypatch):
    _public_dns(monkeypatch)
    loop = {("*", "https://careers.alpha.example/a"): (302, "/a")}
    _use_opener(monkeypatch, _FakeOpener(loop))
    outcome = default_http_probe("https://careers.alpha.example/a", 1.0)
    assert "Exceeded maximum redirects" in outcome.error_reason
    assert len(outcome.redirect_codes) == dh.MAX_REDIRECT_HOPS

    moved = {
        ("*", "https://careers.alpha.example/old"): (301, "/new"),
        ("*", "https://careers.alpha.example/new"): (200, ""),
    }
    _use_opener(monkeypatch, _FakeOpener(moved))
    outcome = default_http_probe("https://careers.alpha.example/old", 1.0)
    assert outcome.final_url == "https://careers.alpha.example/new"
    assert classify_probe_outcome(outcome)[0] == "moved"


def test_network_failures_are_classified_by_kind(monkeypatch):
    _public_dns(monkeypatch)
    _use_opener(
        monkeypatch,
        _FakeOpener(
            {
                ("*", "https://gone.alpha.example/"): urllib.error.URLError(socket.gaierror(11001, "not found")),
                ("*", "https://slow.alpha.example/"): urllib.error.URLError(TimeoutError("timed out")),
            }
        ),
    )
    gone = default_http_probe("https://gone.alpha.example/", 1.0)
    slow = default_http_probe("https://slow.alpha.example/", 1.0)
    assert (gone.error_kind, classify_probe_outcome(gone)[0]) == ("dns", "dead")
    assert (slow.error_kind, classify_probe_outcome(slow)[0]) == ("timeout", "error")


def test_server_errors_are_errors_and_bad_ports_never_crash():
    ok = "https://careers.alpha.example/jobs"
    assert classify_probe_outcome(dh.ProbeOutcome(ok, ok, 503))[0] == "error"
    assert classify_probe_outcome(dh.ProbeOutcome(ok, ok, 410))[0] == "dead"
    assert classify_probe_outcome(dh.ProbeOutcome(ok, ok, 401))[0] == "policy_blocked"
    bad = "https://careers.alpha.example:99999/jobs"
    assert classify_probe_outcome(dh.ProbeOutcome(bad, bad, None))[0] == "error"


def test_a_crashing_probe_still_reports_every_company():
    def broken_probe(url: str, timeout: float) -> ProbeOutcome:
        raise ValueError("boom")

    report = run_directory_health_check([_sample_pack()], probe=broken_probe, checked_at="t")
    assert report.total_companies == 6
    assert {e.overall_status for e in report.entries} == {"error"}
    assert all("boom" in e.detail for e in report.entries)


def test_markdown_cells_escape_pipes_and_line_breaks():
    def probe(url: str, timeout: float) -> ProbeOutcome:
        return ProbeOutcome(url, url, None, error_reason="reset | by\npeer", error_kind="network")

    report = run_directory_health_check([_sample_pack()], probe=probe, checked_at="t")
    rows = [line for line in render_health_report_markdown(report).splitlines() if line.startswith("| `")]
    assert len(rows) == 6
    for row in rows:
        assert row.replace("\\|", "").count("|") == 7


def test_pause_runs_between_companies_only():
    pauses: list[float] = []

    def probe(url: str, timeout: float) -> ProbeOutcome:
        return ProbeOutcome(url, url, 200)

    run_directory_health_check(
        [_sample_pack()], probe=probe, checked_at="t", pause_seconds=0.5, sleep=pauses.append
    )
    assert pauses == [0.5] * 5


def test_cli_writes_both_reports_and_can_fail_on_flagged(tmp_path, capsys):
    import importlib.util

    tool = Path(__file__).resolve().parents[1] / "tools" / "check_directory_health.py"
    spec = importlib.util.spec_from_file_location("check_directory_health", tool)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def probe(url: str, timeout: float) -> ProbeOutcome:
        status = 404 if "ashbyhq" in url else 200
        return ProbeOutcome(url, url, status)

    json_out, md_out = tmp_path / "h.json", tmp_path / "h.md"
    args = ["--json", str(json_out), "--markdown", str(md_out), "--pause", "0"]
    assert module.main(args, probe=probe) == 0
    data = json.loads(json_out.read_text(encoding="utf-8"))
    assert data["total_companies"] >= 30
    assert md_out.read_text(encoding="utf-8").startswith("# Curated Directory Source Health Report")
    flagged = data["flagged_count"]
    assert module.main([*args, "--fail-on-flagged"], probe=probe) == (1 if flagged else 0)
    assert "flagged for review" in capsys.readouterr().out


def test_requests_go_to_the_vetted_address(monkeypatch):
    _public_dns(monkeypatch, {"careers.alpha.example": "93.184.216.34", "jobs.alpha.example": "151.101.1.69"})
    opener = _FakeOpener(
        {
            ("*", "https://careers.alpha.example/jobs"): (301, "https://jobs.alpha.example/"),
            ("*", "https://jobs.alpha.example/"): (200, ""),
        }
    )
    _use_opener(monkeypatch, opener)
    default_http_probe("https://careers.alpha.example/jobs", 1.0)
    assert opener.pinned == ["93.184.216.34", "151.101.1.69"]


def test_pinned_connection_connects_to_the_ip_but_verifies_the_name(monkeypatch):
    seen = {}

    def fake_create_connection(address, timeout=None, source_address=None):
        seen["address"] = address
        return "raw-socket"

    class FakeContext:
        def wrap_socket(self, sock, server_hostname=None):
            seen["sni"] = server_hostname
            return "tls-socket"

    monkeypatch.setattr(dh.socket, "create_connection", fake_create_connection)
    conn = dh._PinnedHTTPSConnection("careers.alpha.example", pinned_ip="93.184.216.34", timeout=1)
    conn._context = FakeContext()
    conn.connect()
    assert seen == {"address": ("93.184.216.34", 443), "sni": "careers.alpha.example"}
    assert conn.sock == "tls-socket"


def test_resolver_outage_is_an_error_but_a_missing_name_is_dead(monkeypatch):
    again = getattr(socket, "EAI_AGAIN", 11002)
    noname = getattr(socket, "EAI_NONAME", 11001)
    _public_dns(
        monkeypatch,
        {
            "flaky.alpha.example": socket.gaierror(again, "try again"),
            "gone.alpha.example": socket.gaierror(noname, "no such host"),
        },
    )
    opener = _FakeOpener({})
    _use_opener(monkeypatch, opener)
    flaky = default_http_probe("https://flaky.alpha.example/", 1.0)
    gone = default_http_probe("https://gone.alpha.example/", 1.0)
    assert classify_probe_outcome(flaky)[0] == "error"
    assert classify_probe_outcome(gone)[0] == "dead"
    assert opener.calls == []


def test_https_downgrade_redirect_is_policy_blocked(monkeypatch):
    _public_dns(monkeypatch)
    _use_opener(
        monkeypatch,
        _FakeOpener({("*", "https://careers.alpha.example/jobs"): (302, "http://careers.alpha.example/jobs")}),
    )
    outcome = default_http_probe("https://careers.alpha.example/jobs", 1.0)
    assert classify_probe_outcome(outcome)[0] == "policy_blocked"



def test_pinned_connection_falls_back_through_every_vetted_address(monkeypatch):
    tried = []

    def fake_create_connection(address, timeout=None, source_address=None):
        tried.append(address[0])
        if ":" in address[0]:
            raise OSError("network unreachable")
        return "raw-socket"

    class FakeContext:
        def wrap_socket(self, sock, server_hostname=None):
            return "tls-socket"

    monkeypatch.setattr(dh.socket, "create_connection", fake_create_connection)
    conn = dh._PinnedHTTPSConnection(
        "careers.alpha.example", pinned_ip="2606:2800:220:1::1,93.184.216.34", timeout=1
    )
    conn._context = FakeContext()
    conn.connect()
    assert tried == ["2606:2800:220:1::1", "93.184.216.34"]
    assert conn.sock == "tls-socket"

    monkeypatch.setattr(dh.socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    with pytest.raises(OSError, match="down"):
        conn.connect()


def test_every_resolved_address_is_vetted_and_kept(monkeypatch):
    def two_addresses(host, port, *args, **kwargs):
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1::1", port, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
        ]

    monkeypatch.setattr(dh.socket, "getaddrinfo", two_addresses)
    assert dh._resolve_public_ip("careers.alpha.example") == ("2606:2800:220:1::1,93.184.216.34", "", "")
