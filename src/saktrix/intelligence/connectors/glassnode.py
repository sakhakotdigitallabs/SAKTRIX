from .optional_provider import optional_provider_health


def provider_health():
    return optional_provider_health("Glassnode", "GLASSNODE_API_KEY")
