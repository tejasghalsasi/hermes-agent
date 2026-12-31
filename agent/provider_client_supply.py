"""Provider-supplied client seam and route header helpers for the main agent.

``create_openai_client`` asks the registered ``ProviderProfile`` for a custom client before its
built-in ladder, and re-adds route-required headers to a rebuilt snapshot. Kept in a topic
module beside ``agent_runtime_helpers`` so that module stays under its file line cap.
"""

from __future__ import annotations

import logging
from typing import Any

run_agent_logger = logging.getLogger("run_agent")  # records keep the origin module's logger name


def _provider_supplied_client(agent, client_kwargs: dict) -> Any | None:
    """Ask the registered ProviderProfile for a custom client: by provider name, then by ``base_url``
    prefix (``acp://…``). A raising HTTP profile is skipped; a process profile's error propagates (#139807)."""
    try:
        from providers import get_provider_profile
    except Exception:
        return None
    profile = None
    provider_name = (getattr(agent, "provider", "") or "").strip()
    if provider_name:
        try:
            profile = get_provider_profile(provider_name)
        except Exception:
            profile = None
    if profile is None:
        base_url = str(client_kwargs.get("base_url", "") or "").strip()
        if base_url:
            profile = _profile_for_base_url(base_url)
    if profile is None:
        return None
    try:
        return profile.create_client(**client_kwargs)
    except Exception:
        if getattr(profile, "auth_type", "") == "external_process" or getattr(profile, "strict_client", False):
            raise
        run_agent_logger.warning(
            "Provider profile %r failed to create a client; falling back to the standard client path",
            getattr(profile, "name", provider_name) or "?", exc_info=True,
        )
        return None


def _profile_for_base_url(base_url: str) -> Any | None:
    """Registered profile whose own base_url is a prefix of ``base_url`` (provider name did not
    resolve). Prefix, not equality: an ACP profile's ``acp://<vendor>`` root must also resolve a
    path or user override under the same root."""
    try:
        from providers import list_providers
        candidates = list_providers()
    except Exception:
        return None
    target = base_url.rstrip("/").lower()
    for candidate in candidates or []:
        if getattr(candidate, "hidden", False):
            continue
        own = str(getattr(candidate, "base_url", "") or "").rstrip("/").lower()
        if own and (target == own or target.startswith(own + "/")):
            return candidate
    return None


def _ensure_route_client_headers(client_kwargs: dict, provider: str) -> None:
    """Defense-in-depth: recovery/restore rebuild from a snapshot without re-running header
    wiring, and a route whose provider requires its client headers (integration ids) 400s
    without them. Only ADD missing keys, never override."""
    from agent.provider_route_hooks import route_answer
    required = route_answer("client_headers", provider=provider, base_url=str(client_kwargs.get("base_url", "")),
                            api_key=str(client_kwargs.get("api_key", "") or ""))
    if not required:
        return
    existing = dict(client_kwargs.get("default_headers") or {})
    existing_lower = {k.lower() for k in existing}
    for hk, hv in required.items():
        if hk.lower() not in existing_lower:
            existing[hk] = hv
    client_kwargs["default_headers"] = existing
