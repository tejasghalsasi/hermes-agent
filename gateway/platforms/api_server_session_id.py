"""Stable chat session id derivation for the shared api_server listener.

Lifted verbatim from ``gateway/platforms/api_server.py`` to keep the facade
under its frozen line cap (root AGENTS.md god-file guidance: move code into a
topical sibling). ``api_server.py`` re-exports ``_derive_chat_session_id`` and
``_names_launch_profile`` so existing importers are unaffected.
"""

import hashlib
from typing import Optional


def _names_launch_profile(profile: str) -> bool:
    """True when a /p/<profile>/ prefix names the profile this process was LAUNCHED as: its
    un-prefixed and prefixed requests are one profile and must key one session."""
    try:
        from hermes_cli.profiles import profile_matches_home
        from hermes_constants import get_routing_process_hermes_home
        return profile_matches_home(profile, home=get_routing_process_hermes_home())
    except Exception:
        return False


def _derive_chat_session_id(system_prompt: Optional[str], first_user_message: str,
                            profile: Optional[str] = None, session_key: Optional[str] = None) -> str:
    """Stable session id from the system prompt + first user message (constant across all
    turns of an Open WebUI-style conversation), so one Hermes session/sandbox is reused.
    A routed ``/p/<profile>/`` prefix namespaces the seed: the id keys process-wide state
    (session store, per-session sandbox), so two profiles opening with identical text must not
    collide (#123989). Default/standalone ids without a key are unchanged so live chats survive, and
    the launch profile addressed through its own ``/p/<launch>/`` prefix keeps the un-prefixed id."""
    seed = f"{system_prompt or ''}\n{first_user_message}"
    if profile and profile != "default" and not _names_launch_profile(profile):
        seed = f"{profile}\0{seed}"
    prefix = f"key\0{session_key}\0".encode("utf-8", "surrogateescape") if session_key else b""  # raw header bytes
    return f"api-{hashlib.sha256(prefix + seed.encode('utf-8')).hexdigest()[:16]}"
