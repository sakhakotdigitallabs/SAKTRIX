from __future__ import annotations

from ..models import ProviderHealth


def optional_provider_health(
    provider: str,
    credential_name: str,
    *,
    adapter_implemented: bool = False,
    credential_available: bool = False,
) -> ProviderHealth:
    if not adapter_implemented:
        return ProviderHealth(
            provider,
            False,
            "Connector adapter is not implemented; no requests are sent. "
            "Credentials are not read from environment variables.",
        )
    if not credential_available:
        return ProviderHealth(
            provider,
            False,
            f"Unavailable: {credential_name} is not present in secure credential storage.",
        )
    return ProviderHealth(provider, True, "Configured")
