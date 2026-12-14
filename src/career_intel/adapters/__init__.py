"""Discovery adapter factory."""

from __future__ import annotations

from .ashby import ASHBY_API_HOST, AshbyPostingsAdapter
from .base import DiscoveryAdapterError
from .greenhouse import GREENHOUSE_API_HOST, GreenhousePostingsAdapter
from .http import UrlLibJsonTransport
from .icims import IcimsPostingsAdapter, UrlLibIcimsTransport, icims_source_contract
from .jhuapl import JhuaplPostingsAdapter, UrlLibJhuaplTransport, jhuapl_source_contract
from .lever import LEVER_API_HOST, LeverPostingsAdapter
from .smartrecruiters import (
    SMARTRECRUITERS_API_HOST,
    SmartRecruitersPostingsAdapter,
)
from .successfactors import (
    SuccessFactorsPostingsAdapter,
    UrlLibSuccessFactorsTransport,
    successfactors_source_contract,
)
from .workday import (
    UrlLibWorkdayTransport,
    WorkdayPostingsAdapter,
    workday_source_contract,
)

SUPPORTED_DISCOVERY_CONTRACTS = {
    "ashby": {("structured_api", "approved_structured_public")},
    "greenhouse": {("structured_api", "approved_structured_public")},
    "lever": {("structured_api", "approved_structured_public")},
    "workday": {("structured_api", "approved_structured_public")},
    "successfactors": {("public_career_page", "approved_public_page")},
    "icims": {("public_career_page", "approved_public_page")},
    "jhuapl": {("structured_api", "approved_structured_public")},
    "smartrecruiters": {("structured_api", "approved_structured_public")},
}
SUPPORTED_DISCOVERY_PROVIDERS = set(SUPPORTED_DISCOVERY_CONTRACTS)


def create_discovery_adapter(source, transport=None):
    """Create a provider adapter using the public discovery provider."""
    if source.discovery_provider == "ashby":
        return AshbyPostingsAdapter(
            transport=transport
            or UrlLibJsonTransport(
                allowed_hosts={ASHBY_API_HOST}, provider_label="Ashby API"
            )
        )
    if source.discovery_provider == "greenhouse":
        return GreenhousePostingsAdapter(
            transport=transport
            or UrlLibJsonTransport(
                allowed_hosts={GREENHOUSE_API_HOST},
                provider_label="Greenhouse API",
            )
        )
    if source.discovery_provider == "lever":
        return LeverPostingsAdapter(
            transport=transport
            or UrlLibJsonTransport(
                allowed_hosts={LEVER_API_HOST}, provider_label="Lever API"
            )
        )
    if source.discovery_provider == "workday":
        contract = workday_source_contract(source)
        return WorkdayPostingsAdapter(
            transport=transport or UrlLibWorkdayTransport(contract)
        )
    if source.discovery_provider == "successfactors":
        contract = successfactors_source_contract(source)
        return SuccessFactorsPostingsAdapter(
            transport=transport or UrlLibSuccessFactorsTransport(contract)
        )
    if source.discovery_provider == "icims":
        contract = icims_source_contract(source)
        return IcimsPostingsAdapter(
            transport=transport or UrlLibIcimsTransport(contract)
        )
    if source.discovery_provider == "jhuapl":
        contract = jhuapl_source_contract(source)
        return JhuaplPostingsAdapter(
            transport=transport or UrlLibJhuaplTransport(contract)
        )
    if source.discovery_provider == "smartrecruiters":
        return SmartRecruitersPostingsAdapter(
            transport=transport
            or UrlLibJsonTransport(
                allowed_hosts={SMARTRECRUITERS_API_HOST},
                provider_label="SmartRecruiters API",
            )
        )
    raise DiscoveryAdapterError(
        f"Unsupported discovery provider: {source.discovery_provider}"
    )


def is_supported_discovery_provider(provider: str) -> bool:
    return str(provider or "").strip().lower() in SUPPORTED_DISCOVERY_PROVIDERS


def is_supported_discovery_contract(
    provider: str,
    discovery_mode: str,
    source_policy_status: str,
) -> bool:
    """Return whether one provider explicitly implements this mode/policy pair."""
    provider_key = str(provider or "").strip().lower()
    pair = (
        str(discovery_mode or "").strip().lower(),
        str(source_policy_status or "").strip().lower(),
    )
    return pair in SUPPORTED_DISCOVERY_CONTRACTS.get(provider_key, set())
