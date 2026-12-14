"""Optional, privacy-first AI provider layer with key isolation and outbound preview (Slice E4.1).

Default provider is ``none`` (offline, zero network calls, zero cost).
Cloud providers (OpenAI, Anthropic, Gemini) are restricted to the desktop tier
in v1, keep keys solely in process memory or an OS keyring adapter (never in
YAML, logs, or portable bundles), enforce an allowlist-only outbound payload
firewall that blocks raw resumes/private notes/contact info/secrets, and
require explicit approval of an exact "what will be sent" preview before any
transport call can occur.

What the firewall blocks automatically: forbidden keys (raw resumes, notes,
secrets, contact fields), secret-like tokens, email addresses, US phone numbers
(separated or a bare 10-digit run), simple US street addresses, and raw resume
or private-note markers. What it does NOT pattern-block: pay figures and
personal or company names. Those are too ambiguous to detect reliably, so they
are protected by preview consent only: the user sees the exact payload JSON in
the outbound preview and must approve its SHA-256 before anything is sent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import yaml

AI_CONFIG_SCHEMA_VERSION = "1"
VALID_PROVIDERS = frozenset({"none", "openai", "anthropic", "gemini", "ollama"})
CLOUD_PROVIDERS = frozenset({"openai", "anthropic", "gemini"})
VALID_RUNTIME_TIERS = frozenset({"desktop", "web"})

DEFAULT_OLLAMA_ENDPOINT = "http://127.0.0.1:11434/api/chat"
_CLOUD_ENDPOINTS: Mapping[str, str] = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
}
_CLOUD_ALLOWED_HOSTS: Mapping[str, frozenset[str]] = {
    "openai": frozenset({"api.openai.com"}),
    "anthropic": frozenset({"api.anthropic.com"}),
    "gemini": frozenset({"generativelanguage.googleapis.com"}),
}
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

ALLOWED_EVIDENCE_FIELDS = frozenset(
    {
        "workflow",
        "instruction",
        "approved_profile_summary",
        "approved_capabilities",
        "approved_evidence_anchors",
        "posting_summary",
        "posting_requirements",
        "target_role",
        "target_company",
    }
)
FORBIDDEN_PAYLOAD_KEYS = frozenset(
    {
        "raw_resume",
        "master_resume_raw",
        "resume_text",
        "private_notes",
        "human_notes",
        "notes",
        "api_key",
        "apikey",
        "secret",
        "password",
        "token",
        "authorization",
        "email",
        "phone",
        "ssn",
    }
)
_CONFIG_SECRET_KEYS = frozenset(
    {"api_key", "apikey", "secret", "password", "token", "authorization", "credentials"}
)
# Secret-looking config keys such as ``openai_api_key``, ``access_token`` or
# ``client_secret``. Anchored at the end so ``max_input_tokens`` stays allowed.
_CONFIG_SECRET_KEY_RE = re.compile(
    r"(?:^|[_.-])(?:api[_-]?key|secret|password|passwd|token|authorization|"
    r"credentials?|bearer)$"
)
_SENSITIVE_HEADER_NAMES = frozenset({"authorization", "x-api-key", "x-goog-api-key"})
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SECRET_VALUE_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE),
    re.compile(
        r"\b(?:OPENAI|ANTHROPIC|GEMINI)_API_KEY\s*[:=]\s*['\"]?[A-Za-z0-9._-]{12,}",
        re.IGNORECASE,
    ),
)
_PII_CONTACT_PATTERNS = (
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    # Separated US number: "555-555-0142", "(555) 555-0142", "(555)555-0142",
    # "(555)5550142".
    re.compile(
        r"(?:\+?1[\s.-]?)?(?:\(\d{3}\)[\s.-]?\d{3}[\s.-]?\d{4}|\d{3}[\s.-]\d{3}[\s.-]\d{4})"
    ),
    # Bare 10-digit US number (optionally +1/1 prefixed). NANP area and exchange
    # codes start with 2-9, and the run must not sit inside a longer number or
    # identifier, which keeps years, long IDs, and requisition codes out.
    re.compile(r"(?<![\w-])(?:\+?1)?[2-9]\d{2}[2-9]\d{6}(?![\w-])"),
    # Simple US street address. All three parts are required, which keeps
    # resume list text such as "Organized 2 Blood Drive, Food Drive events" out:
    #   1. a house number that is not a 19xx/20xx year and does not follow a
    #      thousands separator ("2,000 Google Drive"),
    #   2. one to four capitalized name words, a case-sensitive street suffix
    #      (so a state code like "CT" is not read as "Ct"), and an optional
    #      N/S/E/W/NE/NW/SE/SW,
    #   3. an address continuation: ", City, ST", a standalone 5-digit ZIP or
    #      ZIP+4, or Apt/Suite/Ste/Unit followed by a digit.
    re.compile(
        r"(?<![\w-])(?<!\d,)(?!(?:19|20)\d\d\b)\d{1,6}\s+(?:[A-Z][A-Za-z0-9'.-]*\s+){1,4}"
        r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Ln|Lane|Dr|Drive|Ct|Court|"
        r"Way|Pl|Place|Ter|Terrace|Pkwy|Parkway|Cir|Circle|Hwy|Highway)\b\.?"
        r"(?:\s+(?:NE|NW|SE|SW|N|S|E|W)\b\.?)?"
        r"(?:\s*,\s*[A-Z][A-Za-z.'-]*(?:\s+[A-Z][A-Za-z.'-]*){0,3}\s*,\s*[A-Z]{2}\b"
        r"|\s+\d{5}(?:-\d{4})?(?![\w-])"
        r"|\s*,?\s*(?:Apt|Suite|Ste|Unit)\.?\s*#?\s*\d)"
    ),
)
_RAW_RESUME_MARKERS = (
    re.compile(r"(?im)^\s*#\s+.*master\s+resume\b"),
    re.compile(r"(?im)^\s*##\s+contact\s+information\b"),
    re.compile(r"(?i)\b(?:private\s+note|do\s+not\s+share|confidential\s+resume)\b"),
)


class AIProviderError(RuntimeError):
    """Base error for optional AI provider configuration and execution."""


class AIProviderPolicyError(AIProviderError):
    """Raised when an endpoint, provider tier, or config violates safety policy."""


class AIProviderFirewallError(AIProviderError):
    """Raised when an outbound payload includes forbidden or unapproved data."""


class AIProviderLimitError(AIProviderError):
    """Raised when an outbound payload exceeds configured token or cost caps."""


class AIProviderApprovalError(AIProviderError):
    """Raised when execution is attempted without matching explicit preview approval."""


class AIProviderAuthError(AIProviderError):
    """Raised when a cloud provider lacks a session or OS-keyring API key."""


class KeyringBackend(Protocol):
    """Minimal OS keyring protocol compatible with the optional ``keyring`` library."""

    def get_password(self, service_name: str, username: str) -> str | None: ...
    def set_password(self, service_name: str, username: str, password: str) -> None: ...
    def delete_password(self, service_name: str, username: str) -> None: ...


class AIKeyStore:
    """Keeps optional provider API keys strictly in memory or an OS keyring.

    Keys are never written to workspace YAML, JSON, logs, or portable bundles.
    """

    SERVICE_NAME = "career_intel_ai_keys"

    def __init__(self, keyring_backend: KeyringBackend | None = None) -> None:
        self._keyring = keyring_backend
        self._session_keys: dict[str, str] = {}

    def __repr__(self) -> str:
        stored = sorted(self._session_keys.keys())
        return f"AIKeyStore(session_providers={stored!r}, has_keyring={self._keyring is not None})"

    def set_key(self, provider: str, api_key: str, *, persist_to_keyring: bool = False) -> None:
        norm = _normalize_provider(provider)
        if norm not in CLOUD_PROVIDERS:
            raise AIProviderPolicyError(
                f"Provider {provider!r} does not accept cloud API keys."
            )
        cleaned = str(api_key or "").strip()
        if not cleaned or any(ch in cleaned for ch in "\r\n\x00"):
            raise AIProviderAuthError("API key must be a non-empty single-line string.")
        self._session_keys[norm] = cleaned
        if persist_to_keyring:
            if self._keyring is None:
                raise AIProviderPolicyError(
                    "OS keyring backend is not configured; key kept in session memory only."
                )
            self._keyring.set_password(self.SERVICE_NAME, norm, cleaned)

    def get_key(self, provider: str) -> str | None:
        norm = _normalize_provider(provider)
        if norm not in CLOUD_PROVIDERS:
            return None
        if norm in self._session_keys:
            return self._session_keys[norm]
        if self._keyring is not None:
            stored = self._keyring.get_password(self.SERVICE_NAME, norm)
            if stored and stored.strip():
                return stored.strip()
        return None

    def has_key(self, provider: str) -> bool:
        return bool(self.get_key(provider))

    def clear_key(self, provider: str, *, clear_keyring: bool = False) -> None:
        norm = _normalize_provider(provider)
        self._session_keys.pop(norm, None)
        if clear_keyring and self._keyring is not None:
            try:
                self._keyring.delete_password(self.SERVICE_NAME, norm)
            except Exception:
                pass

    def redact_text(self, text: str) -> str:
        """Scrub both known key patterns and any active session keys from text."""
        redacted = str(text or "")
        for key in self._session_keys.values():
            if key:
                redacted = redacted.replace(key, "[REDACTED_KEY]")
        for pattern in _SECRET_VALUE_PATTERNS:
            redacted = pattern.sub("[REDACTED_SECRET]", redacted)
        return redacted


@dataclass(frozen=True)
class AIProviderConfig:
    """Config-driven AI provider settings (never holds API keys)."""

    provider: str = "none"
    model: str = ""
    endpoint_url: str = ""
    max_input_tokens: int = 4000
    max_output_tokens: int = 1200
    max_estimated_cost_usd: float = 0.25
    cost_per_1k_input_usd: float = 0.0
    cost_per_1k_output_usd: float = 0.0
    timeout_seconds: int = 30
    schema_version: str = AI_CONFIG_SCHEMA_VERSION

    def __post_init__(self) -> None:
        norm = _normalize_provider(self.provider)
        object.__setattr__(self, "provider", norm)
        model_clean = str(self.model or "").strip()
        object.__setattr__(self, "model", model_clean)
        endpoint_clean = str(self.endpoint_url or "").strip()
        object.__setattr__(self, "endpoint_url", endpoint_clean)

        if norm != "none":
            if not model_clean:
                raise AIProviderPolicyError(
                    f"Provider {norm!r} requires a config-supplied model name (never hardcoded)."
                )
            if not _MODEL_NAME_RE.match(model_clean):
                raise AIProviderPolicyError(
                    f"Invalid model name {model_clean!r}: use letters, digits, '.', '_', ':', or '-' only."
                )
        if (
            isinstance(self.max_input_tokens, bool)
            or isinstance(self.max_output_tokens, bool)
            or self.max_input_tokens < 1
            or self.max_output_tokens < 1
        ):
            raise AIProviderPolicyError("Token caps must be positive integers.")
        if (
            isinstance(self.max_estimated_cost_usd, bool)
            or isinstance(self.cost_per_1k_input_usd, bool)
            or isinstance(self.cost_per_1k_output_usd, bool)
            or self.max_estimated_cost_usd < 0
            or self.cost_per_1k_input_usd < 0
            or self.cost_per_1k_output_usd < 0
        ):
            raise AIProviderPolicyError("Cost parameters must be non-negative.")
        if (
            isinstance(self.timeout_seconds, bool)
            or self.timeout_seconds < 1
            or self.timeout_seconds > 120
        ):
            raise AIProviderPolicyError("timeout_seconds must be between 1 and 120.")
        if endpoint_clean:
            _validate_endpoint_for_provider(norm, endpoint_clean)

    def resolved_endpoint(self) -> str:
        if self.provider == "none":
            return ""
        if self.endpoint_url:
            _validate_endpoint_for_provider(self.provider, self.endpoint_url)
            return self.endpoint_url
        if self.provider == "ollama":
            return DEFAULT_OLLAMA_ENDPOINT
        template = _CLOUD_ENDPOINTS[self.provider]
        return template.format(model=self.model)

    def to_safe_dict(self) -> dict[str, Any]:
        """Serialize non-secret settings only (guaranteed free of API keys)."""
        return {
            "schema_version": self.schema_version,
            "provider": self.provider,
            "model": self.model,
            "endpoint_url": self.endpoint_url,
            "max_input_tokens": self.max_input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "max_estimated_cost_usd": self.max_estimated_cost_usd,
            "cost_per_1k_input_usd": self.cost_per_1k_input_usd,
            "cost_per_1k_output_usd": self.cost_per_1k_output_usd,
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass(frozen=True)
class OutboundPayloadPreview:
    """Exact preview of what would be sent to an AI provider before approval."""

    provider: str
    model: str
    endpoint: str
    workflow: str
    will_send_network: bool
    approved_fields: tuple[str, ...]
    payload: Mapping[str, Any]
    payload_json: str
    payload_sha256: str
    estimated_input_tokens: int
    max_output_tokens: int
    estimated_cost_usd: float

    def to_display_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "endpoint": self.endpoint,
            "workflow": self.workflow,
            "will_send_network": self.will_send_network,
            "approved_fields": list(self.approved_fields),
            "payload_sha256": self.payload_sha256,
            "estimated_input_tokens": self.estimated_input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
            "exact_payload_json": self.payload_json,
        }


@dataclass(frozen=True)
class AIProviderRequest:
    """Prepared HTTP request passed to the provider transport.

    ``headers`` carries the API key, so it is excluded from the generated repr
    and the custom ``__repr__`` lists header names with credential values masked.
    """

    provider: str
    model: str
    endpoint: str
    headers: Mapping[str, str] = field(repr=False)
    body_json: str
    timeout_seconds: int

    def __repr__(self) -> str:
        masked = {
            name: ("[REDACTED]" if str(name).casefold() in _SENSITIVE_HEADER_NAMES else value)
            for name, value in self.headers.items()
        }
        return (
            f"AIProviderRequest(provider={self.provider!r}, model={self.model!r}, "
            f"endpoint={self.endpoint!r}, headers={masked!r}, "
            f"body_json=<{len(self.body_json)} chars>, timeout_seconds={self.timeout_seconds!r})"
        )


@dataclass(frozen=True)
class AIProviderResponse:
    """Structured response returned by ``invoke_ai_request``."""

    provider: str
    model: str
    text: str
    used_network: bool
    payload_sha256: str
    fallback_used: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _normalize_provider(provider: str) -> str:
    norm = str(provider or "").strip().lower()
    if norm not in VALID_PROVIDERS:
        raise AIProviderPolicyError(
            f"Unsupported AI provider {provider!r}. Allowed: {sorted(VALID_PROVIDERS)}."
        )
    return norm


def _validate_endpoint_for_provider(provider: str, endpoint: str) -> None:
    parsed = urlparse(endpoint)
    host = (parsed.hostname or "").strip().lower()
    if provider == "none":
        raise AIProviderPolicyError("Provider 'none' cannot configure an outbound endpoint.")
    if provider == "ollama":
        if parsed.scheme not in {"http", "https"} or host not in _LOOPBACK_HOSTS:
            raise AIProviderPolicyError(
                "Ollama endpoint must use a local loopback host (127.0.0.1, localhost, or ::1)."
            )
        return
    allowed_hosts = _CLOUD_ALLOWED_HOSTS[provider]
    if parsed.scheme != "https" or host not in allowed_hosts:
        raise AIProviderPolicyError(
            f"Endpoint for {provider!r} must use HTTPS on an official host ({sorted(allowed_hosts)})."
        )


def _scan_payload_value(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for raw_key, nested in value.items():
            key_str = str(raw_key).strip()
            if key_str.casefold() in FORBIDDEN_PAYLOAD_KEYS:
                raise AIProviderFirewallError(
                    f"Blocked forbidden outbound key '{path}.{key_str}': raw resumes, "
                    "private notes, contact details, and secrets are never sent."
                )
            _scan_payload_value(nested, f"{path}.{key_str}")
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _scan_payload_value(item, f"{path}[{idx}]")
        return
    if isinstance(value, str):
        for pattern in _SECRET_VALUE_PATTERNS:
            if pattern.search(value):
                raise AIProviderFirewallError(
                    f"Blocked secret-like token in outbound field '{path}'."
                )
        for pattern in _PII_CONTACT_PATTERNS:
            if pattern.search(value):
                raise AIProviderFirewallError(
                    f"Blocked personal contact detail (email/phone/street address) in outbound field '{path}'."
                )
        for pattern in _RAW_RESUME_MARKERS:
            if pattern.search(value):
                raise AIProviderFirewallError(
                    f"Blocked raw resume or private-note content in outbound field '{path}'."
                )


def _firewall_payload_fields(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the key allowlist and value firewall to every top-level field."""
    checked: dict[str, Any] = {}
    for raw_key, value in payload.items():
        key = str(raw_key).strip()
        if key.casefold() in FORBIDDEN_PAYLOAD_KEYS:
            raise AIProviderFirewallError(
                f"Blocked forbidden outbound key '{key}': raw resumes, private notes, "
                "contact details, and secrets are never sent."
            )
        if key not in ALLOWED_EVIDENCE_FIELDS:
            raise AIProviderFirewallError(
                f"Outbound field '{key}' is not in the approved structured-evidence allowlist."
            )
        _scan_payload_value(value, key)
        checked[key] = value
    return checked


def _payload_sha256(payload_json: str) -> str:
    return hashlib.sha256(payload_json.encode("utf-8")).hexdigest()


def _verify_preview_integrity(
    config: AIProviderConfig,
    preview: OutboundPayloadPreview,
    approved_payload_sha256: str,
) -> None:
    """Tie what will be sent to the exact preview the user approved.

    The request body is built from ``preview.payload_json``, so the approval
    hash is checked against a fresh SHA-256 of that text (not the preview's
    own stored hash), the payload is re-run through the firewall, and the
    endpoint must equal the one the active config resolves to.
    """
    actual_sha = _payload_sha256(str(preview.payload_json))
    if preview.payload_sha256 != actual_sha or approved_payload_sha256 != actual_sha:
        raise AIProviderApprovalError(
            "Outbound payload does not match the SHA-256 of the approved preview."
        )
    if preview.endpoint != config.resolved_endpoint():
        raise AIProviderApprovalError(
            "Outbound preview endpoint does not match the active config's endpoint."
        )
    try:
        parsed = json.loads(preview.payload_json)
    except (TypeError, ValueError):
        raise AIProviderFirewallError("Approved payload is not valid JSON.") from None
    if not isinstance(parsed, Mapping):
        raise AIProviderFirewallError("Approved payload must be a JSON object.")
    _firewall_payload_fields(parsed)

    # Limits: what is sent (config caps) must match what the user approved.
    est_in_tokens = _estimate_tokens(preview.payload_json)
    if est_in_tokens > config.max_input_tokens:
        raise AIProviderLimitError("Approved payload exceeds max_input_tokens.")
    if preview.max_output_tokens != config.max_output_tokens:
        raise AIProviderApprovalError(
            "max_output_tokens changed since the preview was approved."
        )
    est_cost = _estimate_cost_usd(config, est_in_tokens)
    if est_cost > config.max_estimated_cost_usd:
        raise AIProviderLimitError(
            f"Estimated request cost (${est_cost:.4f}) exceeds max_estimated_cost_usd "
            f"(${config.max_estimated_cost_usd:.4f})."
        )
    if est_in_tokens != preview.estimated_input_tokens or est_cost > preview.estimated_cost_usd:
        raise AIProviderApprovalError(
            "Estimated tokens or cost exceed what the approved preview showed."
        )


def _estimate_cost_usd(config: AIProviderConfig, est_in_tokens: int) -> float:
    return round(
        (est_in_tokens / 1000.0) * config.cost_per_1k_input_usd
        + (config.max_output_tokens / 1000.0) * config.cost_per_1k_output_usd,
        6,
    )


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def build_outbound_preview(
    config: AIProviderConfig,
    *,
    workflow: str,
    payload: Mapping[str, Any],
    runtime_tier: str = "desktop",
) -> OutboundPayloadPreview:
    """Validate an allowlisted payload and build an exact outbound preview.

    Performs zero network calls and zero disk writes.
    """
    tier = str(runtime_tier or "").strip().lower()
    if tier not in VALID_RUNTIME_TIERS:
        raise AIProviderPolicyError(
            f"Unsupported runtime_tier {runtime_tier!r}. Allowed: {sorted(VALID_RUNTIME_TIERS)}."
        )
    if config.provider in CLOUD_PROVIDERS and tier != "desktop":
        raise AIProviderPolicyError(
            "Cloud AI providers are restricted to the desktop app in v1 (never the web tier)."
        )
    workflow_clean = str(workflow or "").strip()
    if not workflow_clean:
        raise AIProviderFirewallError("workflow must be a non-empty string.")
    if not isinstance(payload, Mapping):
        raise AIProviderFirewallError("Outbound payload must be a mapping of approved fields.")

    sanitized: dict[str, Any] = {"workflow": workflow_clean}
    sanitized.update(_firewall_payload_fields(payload))

    payload_json = json.dumps(sanitized, sort_keys=True, indent=2, ensure_ascii=False)
    payload_sha256 = _payload_sha256(payload_json)
    est_in_tokens = _estimate_tokens(payload_json)
    if est_in_tokens > config.max_input_tokens:
        raise AIProviderLimitError(
            f"Estimated input size ({est_in_tokens} tokens) exceeds max_input_tokens "
            f"({config.max_input_tokens})."
        )

    est_cost = _estimate_cost_usd(config, est_in_tokens)
    if est_cost > config.max_estimated_cost_usd:
        raise AIProviderLimitError(
            f"Estimated request cost (${est_cost:.4f}) exceeds max_estimated_cost_usd "
            f"(${config.max_estimated_cost_usd:.4f})."
        )

    return OutboundPayloadPreview(
        provider=config.provider,
        model=config.model,
        endpoint=config.resolved_endpoint(),
        workflow=workflow_clean,
        will_send_network=config.provider != "none",
        approved_fields=tuple(sorted(sanitized.keys())),
        payload=sanitized,
        payload_json=payload_json,
        payload_sha256=payload_sha256,
        estimated_input_tokens=est_in_tokens,
        max_output_tokens=config.max_output_tokens,
        estimated_cost_usd=est_cost,
    )


def _build_provider_request(
    config: AIProviderConfig,
    preview: OutboundPayloadPreview,
    api_key: str | None,
) -> AIProviderRequest:
    endpoint = config.resolved_endpoint()
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if config.provider == "openai":
        headers["Authorization"] = f"Bearer {api_key}"
        body = {
            "model": config.model,
            "max_tokens": config.max_output_tokens,
            "messages": [{"role": "user", "content": preview.payload_json}],
        }
    elif config.provider == "anthropic":
        headers["x-api-key"] = str(api_key or "")
        headers["anthropic-version"] = "2023-06-01"
        body = {
            "model": config.model,
            "max_tokens": config.max_output_tokens,
            "messages": [{"role": "user", "content": preview.payload_json}],
        }
    elif config.provider == "gemini":
        headers["x-goog-api-key"] = str(api_key or "")
        body = {
            "contents": [{"parts": [{"text": preview.payload_json}]}],
            "generationConfig": {"maxOutputTokens": config.max_output_tokens},
        }
    elif config.provider == "ollama":
        body = {
            "model": config.model,
            "stream": False,
            "messages": [{"role": "user", "content": preview.payload_json}],
        }
    else:
        raise AIProviderPolicyError(f"Cannot build network request for provider {config.provider!r}.")

    return AIProviderRequest(
        provider=config.provider,
        model=config.model,
        endpoint=endpoint,
        headers=headers,
        body_json=json.dumps(body, sort_keys=True, ensure_ascii=False),
        timeout_seconds=config.timeout_seconds,
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AIProviderPolicyError("AI provider endpoints must not redirect outbound requests.")


def _default_http_transport(request: AIProviderRequest) -> str:
    opener = urllib.request.build_opener(_NoRedirectHandler())
    req = urllib.request.Request(
        request.endpoint,
        data=request.body_json.encode("utf-8"),
        headers=dict(request.headers),
        method="POST",
    )
    with opener.open(req, timeout=request.timeout_seconds) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _redact_failure_text(text: str, api_key: str | None, key_store: AIKeyStore | None) -> str:
    """Scrub the active key (even if it came from the keyring only) and known secret shapes."""
    msg = str(text or "")
    if api_key:
        msg = msg.replace(api_key, "[REDACTED_KEY]")
    if key_store is not None:
        msg = key_store.redact_text(msg)
    for pattern in _SECRET_VALUE_PATTERNS:
        msg = pattern.sub("[REDACTED_SECRET]", msg)
    return msg


def _safe_failure_text(
    exc: BaseException, api_key: str | None, key_store: AIKeyStore | None
) -> str:
    """Redacted text of ``exc``; never raises, so ``exc`` cannot leak via ``__context__``."""
    try:
        return _redact_failure_text(str(exc), api_key, key_store)
    except Exception:
        return "<error text unavailable>"


def invoke_ai_request(
    config: AIProviderConfig,
    preview: OutboundPayloadPreview,
    *,
    key_store: AIKeyStore | None = None,
    preview_approved: bool = False,
    approved_payload_sha256: str = "",
    transport: Callable[[AIProviderRequest], str] | None = None,
) -> AIProviderResponse:
    """Execute an approved AI request or return the offline no-network fallback.

    - When ``config.provider == "none"``: guarantees zero transport/network calls.
    - Otherwise requires ``preview_approved=True`` and an exact SHA-256 match
      between ``approved_payload_sha256`` and a fresh hash of
      ``preview.payload_json`` (the text actually sent), re-runs the payload
      firewall on it, and requires ``preview.endpoint`` to equal the config's
      resolved endpoint before invoking ``transport``.
    - Transport failures are re-raised as ``AIProviderError`` with a redacted
      message and no chained cause, so the original exception (which may carry
      request headers) never reaches a traceback.
    """
    if config.provider == "none":
        return AIProviderResponse(
            provider="none",
            model="",
            text="",
            used_network=False,
            payload_sha256=preview.payload_sha256,
            fallback_used=True,
            warnings=("AI provider is 'none'; offline rule-based path used with zero network calls.",),
        )

    if preview.provider != config.provider or preview.model != config.model:
        raise AIProviderApprovalError(
            "Outbound preview does not match the active AI provider or model."
        )
    if preview_approved is not True or approved_payload_sha256 != preview.payload_sha256:
        raise AIProviderApprovalError(
            "Explicit user approval of the exact outbound payload preview is required before sending."
        )
    _verify_preview_integrity(config, preview, approved_payload_sha256)

    api_key: str | None = None
    if config.provider in CLOUD_PROVIDERS:
        if key_store is None:
            raise AIProviderAuthError(
                f"Provider {config.provider!r} requires a key in AIKeyStore (session or OS keyring)."
            )
        api_key = key_store.get_key(config.provider)
        if not api_key:
            raise AIProviderAuthError(
                f"No API key configured in AIKeyStore for provider {config.provider!r}."
            )

    request = _build_provider_request(config, preview, api_key)
    runner = transport or _default_http_transport
    failure: str | None = None
    try:
        raw_text = runner(request)
    except Exception as exc:
        failure = f"{type(exc).__name__}: {_safe_failure_text(exc, api_key, key_store)}"
    if failure is not None:
        # Raised outside the except block and ``from None`` so neither
        # ``__cause__`` nor ``__context__`` keeps the original exception.
        raise AIProviderError(f"AI provider call failed: {failure}") from None

    return AIProviderResponse(
        provider=config.provider,
        model=config.model,
        text=str(raw_text or ""),
        used_network=True,
        payload_sha256=preview.payload_sha256,
        fallback_used=False,
    )


def _check_safe_config_path(path: Path) -> None:
    if path.is_symlink():
        raise AIProviderPolicyError(f"Refusing to read or overwrite symlink: {path}")
    if path.parent.exists() and path.parent.is_symlink():
        raise AIProviderPolicyError(f"Refusing to write beneath symlinked directory: {path.parent}")
    stem_upper = path.stem.split(".")[0].upper()
    name_upper = path.name.upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES or name_upper in _WINDOWS_RESERVED_NAMES:
        raise AIProviderPolicyError(f"Refusing to use Windows reserved filename: {path.name}")


def load_ai_provider_config(path: Path) -> AIProviderConfig:
    """Load non-secret AI provider configuration from YAML (defaults to provider='none')."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        return AIProviderConfig()
    _check_safe_config_path(cfg_path)
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if raw is None:
        return AIProviderConfig()
    if not isinstance(raw, Mapping):
        raise AIProviderPolicyError("AI provider config YAML must be a mapping.")
    _reject_config_secrets(raw, "")
    return AIProviderConfig(
        provider=str(raw.get("provider", "none")),
        model=str(raw.get("model", "")),
        endpoint_url=str(raw.get("endpoint_url", "")),
        max_input_tokens=_config_int(raw, "max_input_tokens", 4000),
        max_output_tokens=_config_int(raw, "max_output_tokens", 1200),
        max_estimated_cost_usd=_config_float(raw, "max_estimated_cost_usd", 0.25),
        cost_per_1k_input_usd=_config_float(raw, "cost_per_1k_input_usd", 0.0),
        cost_per_1k_output_usd=_config_float(raw, "cost_per_1k_output_usd", 0.0),
        timeout_seconds=_config_int(raw, "timeout_seconds", 30),
        schema_version=str(raw.get("schema_version", AI_CONFIG_SCHEMA_VERSION)),
    )


def _reject_config_secrets(value: Any, path: str) -> None:
    """Refuse secret-looking keys or secret-shaped values at any nesting depth."""
    if isinstance(value, Mapping):
        for raw_key, nested in value.items():
            key = str(raw_key).strip()
            key_fold = key.casefold()
            where = f"{path}.{key}" if path else key
            if key_fold in _CONFIG_SECRET_KEYS or _CONFIG_SECRET_KEY_RE.search(key_fold):
                raise AIProviderPolicyError(
                    f"Refusing to load secret key '{where}' from YAML; store API keys in "
                    "OS keyring or session memory only."
                )
            _reject_config_secrets(nested, where)
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _reject_config_secrets(item, f"{path}[{idx}]")
        return
    if isinstance(value, str) and any(p.search(value) for p in _SECRET_VALUE_PATTERNS):
        raise AIProviderPolicyError(
            f"Refusing to load secret-like value at '{path}' from YAML; store API keys in "
            "OS keyring or session memory only."
        )


def _config_int(raw: Mapping[str, Any], key: str, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool):
        raise AIProviderPolicyError(f"Config value '{key}' must be an integer, not a boolean.")
    if isinstance(value, float) and not value.is_integer():
        raise AIProviderPolicyError(f"Config value '{key}' must be a whole number.")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise AIProviderPolicyError(f"Config value '{key}' must be an integer.") from None


def _config_float(raw: Mapping[str, Any], key: str, default: float) -> float:
    value = raw.get(key, default)
    if isinstance(value, bool):
        raise AIProviderPolicyError(f"Config value '{key}' must be a number, not a boolean.")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise AIProviderPolicyError(f"Config value '{key}' must be a number.") from None
    if result != result or result in (float("inf"), float("-inf")):
        raise AIProviderPolicyError(f"Config value '{key}' must be a finite number.")
    return result


def save_ai_provider_config(config: AIProviderConfig, path: Path) -> Path:
    """Atomically save non-secret AI provider config to YAML (never writes keys)."""
    cfg_path = Path(path)
    _check_safe_config_path(cfg_path)
    rendered = yaml.safe_dump(
        config.to_safe_dict(),
        sort_keys=False,
        allow_unicode=False,
        default_flow_style=False,
    )
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".ai_provider_", suffix=".tmp", dir=str(cfg_path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, cfg_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return cfg_path
