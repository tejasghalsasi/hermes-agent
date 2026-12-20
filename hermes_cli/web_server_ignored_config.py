"""What the dashboard API may do while ``--ignore-user-config`` (or ``--safe-mode``) is on.

A run with the flag serves the built-in defaults (plus any managed settings) and refuses its own
config.yaml writes, so a route that changes settings would edit a view that is not the file, and
many settings routes touch another file (``.env``, ``auth.json``, provider-owned files) before the
config write is refused. The dashboard app gates every changing ``/api/`` request before its
handler runs, so every launcher (the gateway's private listener, the Webapp and any future mount)
is covered.

The exemptions below are the classified inventory of the mutating routes the clients call that
change no settings: tickets, chat uploads, voice, file operations, plugin reconciliation, UI
preferences, session/cron/git/skills content, explicit exports and read-only probes. Anything not
listed is refused (default deny), so a new settings route is covered before it is classified.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Pattern


@dataclass(frozen=True)
class RouteRule:
    method: str
    path: str
    changes_settings: bool
    why: str


def _path_regex(path: str) -> Pattern[str]:
    """Compile a FastAPI route template: ``{name}`` is one segment, ``{name:path}`` is the rest."""
    parts = []
    for chunk in re.split(r"(\{[^}]+\})", path):
        if chunk.startswith("{") and chunk.endswith("}"):
            spec = chunk[1:-1]
            parts.append(".+" if spec.endswith(":path") else "[^/]+")
        else:
            parts.append(re.escape(chunk))
    return re.compile("".join(parts))


# Routes that change settings (config.yaml, .env, auth/credentials, profiles, plugin state):
# refused with a clear 409 before the handler can write anything.
_SETTINGS_ROUTES: tuple[RouteRule, ...] = (
    RouteRule("PUT", "/api/config", True, "writes config.yaml"),
    RouteRule("PUT", "/api/config/raw", True, "writes config.yaml"),
    RouteRule("PUT", "/api/env", True, "writes .env"),
    RouteRule("DELETE", "/api/env", True, "writes .env"),
    RouteRule("POST", "/api/providers/custom-endpoints", True, "writes config.yaml and .env"),
    RouteRule("POST", "/api/providers/custom-endpoints/{endpoint_id}/activate", True, "writes config.yaml"),
    RouteRule("DELETE", "/api/providers/custom-endpoints/{endpoint_id}", True, "writes config.yaml and .env"),
    RouteRule("PUT", "/api/dashboard/theme", True, "writes config.yaml"),
    RouteRule("PUT", "/api/dashboard/font", True, "writes config.yaml"),
    RouteRule("PUT", "/api/dashboard/plugin-providers", True, "writes config.yaml"),
    RouteRule("PUT", "/api/dashboard/plugins/auto-update", True, "writes config.yaml"),
    RouteRule("POST", "/api/dashboard/plugins/{name:path}/visibility", True, "writes config.yaml"),
    RouteRule("POST", "/api/dashboard/agent-plugins/install", True, "installs and enables a plugin"),
    RouteRule("POST", "/api/dashboard/agent-plugins/update-all", True, "updates installed plugins"),
    RouteRule("POST", "/api/dashboard/agent-plugins/activate", True, "activation hook for a CLI plugin change"),
    RouteRule("POST", "/api/dashboard/agent-plugins/{name:path}/enable", True, "changes plugin enablement"),
    RouteRule("POST", "/api/dashboard/agent-plugins/{name:path}/disable", True, "changes plugin enablement"),
    RouteRule("POST", "/api/dashboard/agent-plugins/{name:path}/update", True, "updates an installed plugin"),
    RouteRule("DELETE", "/api/dashboard/agent-plugins/{name:path}", True, "removes an installed plugin"),
    RouteRule("PUT", "/api/delegation/backend", True, "writes config.yaml"),
    RouteRule("PUT", "/api/delegation/backends/model_map", True, "writes config.yaml"),
    RouteRule("PUT", "/api/delegation/backends/profile_routes", True, "writes config.yaml"),
    RouteRule("POST", "/api/local-models/quickstart", True, "installs and writes a default model"),
    RouteRule("POST", "/api/local-models/server", True, "writes config.yaml"),
    RouteRule("POST", "/api/local-models/activate", True, "writes config.yaml"),
    RouteRule("POST", "/api/mcp/servers", True, "writes config.yaml and .env"),
    RouteRule("PUT", "/api/mcp/servers", True, "writes config.yaml"),
    RouteRule("DELETE", "/api/mcp/servers/{name}", True, "writes config.yaml"),
    RouteRule("POST", "/api/mcp/servers/{name:path}/auth", True, "writes MCP OAuth config"),
    RouteRule("PUT", "/api/mcp/servers/{name}/enabled", True, "writes config.yaml"),
    RouteRule("PUT", "/api/mcp/servers/{name}/tools", True, "writes config.yaml"),
    RouteRule("POST", "/api/mcp/catalog/install", True, "writes .env and config.yaml"),
    RouteRule("POST", "/api/memory/providers/{name}/setup", True, "writes provider files and config.yaml"),
    RouteRule("PUT", "/api/memory/providers/{name}/config", True, "writes provider files and config.yaml"),
    RouteRule("PUT", "/api/memory/provider", True, "writes config.yaml"),
    RouteRule("POST", "/api/memory/providers/{provider}/oauth/start", True, "mints memory-provider credentials"),
    RouteRule("POST", "/api/messaging/whatsapp/onboarding/{pairing_id}/apply", True, "writes config.yaml and .env"),
    RouteRule("POST", "/api/messaging/telegram/onboarding/{pairing_id}/apply", True, "writes config.yaml and .env"),
    RouteRule("POST", "/api/messaging/catalog/{name}/install", True, "installs and enables a platform"),
    RouteRule("PUT", "/api/messaging/platforms/{platform_id}", True, "writes config.yaml and .env"),
    RouteRule("PUT", "/api/model/moa", True, "writes config.yaml"),
    RouteRule("POST", "/api/model/set", True, "writes config.yaml"),
    RouteRule("DELETE", "/api/providers/oauth/{provider_id}", True, "removes stored credentials"),
    RouteRule("POST", "/api/providers/oauth/{provider_id}/start", True, "starts a credential sign-in"),
    RouteRule("POST", "/api/providers/oauth/{provider_id}/submit", True, "stores credential sign-in"),
    RouteRule("DELETE", "/api/providers/oauth/sessions/{session_id}", True, "cancels a credential sign-in"),
    RouteRule("DELETE", "/api/providers/oauth/{provider_id}/accounts/{entry_id}", True, "removes a pooled account"),
    RouteRule("POST", "/api/pairing/approve", True, "changes approved users"),
    RouteRule("POST", "/api/pairing/revoke", True, "changes approved users"),
    RouteRule("POST", "/api/pairing/clear-pending", True, "changes pending pairing requests"),
    RouteRule("POST", "/api/webhooks/enable", True, "writes config.yaml"),
    RouteRule("POST", "/api/webhooks", True, "creates a webhook subscription"),
    RouteRule("DELETE", "/api/webhooks/{name}", True, "removes a webhook subscription"),
    RouteRule("PUT", "/api/webhooks/{name}/enabled", True, "changes a webhook subscription"),
    RouteRule("POST", "/api/gateway/start", True, "gateway lifecycle command refused under the flag"),
    RouteRule("POST", "/api/gateway/stop", True, "gateway lifecycle command refused under the flag"),
    RouteRule("POST", "/api/gateway/restart", True, "gateway lifecycle command refused under the flag"),
    RouteRule("POST", "/api/gateway/migrate", True, "writes config.yaml"),
    RouteRule("POST", "/api/gateway/migrate/backends/apply", True, "writes config.yaml"),
    RouteRule("POST", "/api/gateway/migrate/backends/restore", True, "writes config.yaml"),
    RouteRule("POST", "/api/gateway/drain", True, "gateway lifecycle command refused under the flag"),
    RouteRule("POST", "/api/hermes/update", True, "runs the updater refused under the flag"),
    RouteRule("POST", "/api/hermes/update/cancel", True, "cancels an update action"),
    RouteRule("POST", "/api/hermes/update/channel", True, "writes config.yaml"),
    RouteRule("POST", "/api/credentials/pool", True, "writes auth.json credential pool"),
    RouteRule("DELETE", "/api/credentials/pool/{provider}/{index}", True, "writes auth.json credential pool"),
    RouteRule("POST", "/api/ops/hooks", True, "writes config.yaml"),
    RouteRule("DELETE", "/api/ops/hooks", True, "writes config.yaml"),
    RouteRule("POST", "/api/ops/import", True, "restores config.yaml and profiles"),
    RouteRule("POST", "/api/ops/import-upload", True, "restores config.yaml and profiles"),
    RouteRule("POST", "/api/ops/config-migrate", True, "writes config.yaml"),
    RouteRule("POST", "/api/profiles", True, "creates a profile home"),
    RouteRule("POST", "/api/profiles/active", True, "writes the active-profile state"),
    RouteRule("POST", "/api/profiles/{name}/open-terminal", True, "spawns profile setup"),
    RouteRule("PATCH", "/api/profiles/{name}", True, "renames a profile home"),
    RouteRule("DELETE", "/api/profiles/{name}", True, "deletes a profile home"),
    RouteRule("PUT", "/api/profiles/{name}/soul", True, "writes SOUL.md"),
    RouteRule("PUT", "/api/profiles/{name}/description", True, "writes profile metadata"),
    RouteRule("PUT", "/api/profiles/{name}/model", True, "writes a profile's config.yaml"),
    RouteRule("POST", "/api/profiles/{name}/describe-auto", True, "writes profile metadata"),
    RouteRule("POST", "/api/profiles/import", True, "imports a profile home"),
    RouteRule("PUT", "/api/shared-metrics/consent", True, "writes config.yaml"),
    RouteRule("PUT", "/api/skills/toggle", True, "writes config.yaml"),
    RouteRule("PUT", "/api/tools/toolsets/{name}", True, "writes config.yaml"),
    RouteRule("PUT", "/api/tools/toolsets/{name}/model", True, "writes config.yaml"),
    RouteRule("PUT", "/api/tools/toolsets/{name}/provider", True, "writes config.yaml"),
    RouteRule("PUT", "/api/tools/toolsets/{name}/env", True, "writes .env"),
    RouteRule("POST", "/api/tools/toolsets/{name}/post-setup", True, "spawns a tools setup command"),
    RouteRule("PUT", "/api/tools/terminal/backend", True, "writes config.yaml"),
    RouteRule("POST", "/api/tools/computer-use/permissions/grant", True, "spawns a permissions action"),
    RouteRule("POST", "/api/ops/transfer/restore", True, "restores config.yaml and profiles"),
    RouteRule("POST", "/api/ops/transfer/profiles", True, "installs transferred profiles"),
    RouteRule("POST", "/api/ops/transfer/profiles/undo", True, "removes transferred profiles"),
    RouteRule("POST", "/api/webapp-access/start", True, "writes config.yaml"),
    RouteRule("POST", "/api/webapp-access/stop", True, "writes config.yaml"),
    RouteRule("POST", "/api/webapp-access/restart", True, "restarts onto a changed config"),
    RouteRule("POST", "/api/gateway-connections", True, "writes the saved-gateways registry"),
    RouteRule("DELETE", "/api/gateway-connections/{connection_id}", True, "writes the saved-gateways registry"),
    RouteRule("POST", "/api/gateway-connections/launch-mode", True, "changes saved-gateway state"),
    RouteRule("POST", "/api/gateway-connections/last-used", True, "changes saved-gateway state"),
    RouteRule("POST", "/api/gateway-connections/{connection_id}/primary", True, "changes saved-gateway state"),
    RouteRule("POST", "/api/gateway-connections/{connection_id}/oauth/start", True, "starts a saved-gateway sign-in"),
    RouteRule("POST", "/api/gateway-connections/{connection_id}/oauth/complete", True, "stores saved-gateway credentials"),
    RouteRule("DELETE", "/api/gateway-connections/{connection_id}/oauth", True, "removes saved-gateway credentials"),
    RouteRule("POST", "/api/gateway-connections/{connection_id}/ssh", True, "connects a saved gateway"),
    RouteRule("DELETE", "/api/gateway-connections/{connection_id}/ssh", True, "disconnects a saved gateway"),
)

# The classified inventory of mutating routes the clients call that change no settings.
_EXEMPT_ROUTES: tuple[RouteRule, ...] = (
    # Socket / window / file tickets: one-use credentials for an existing connection.
    RouteRule("POST", "/api/auth/ws-ticket", False, "mints a one-use websocket ticket"),
    RouteRule("POST", "/api/webapp/socket-ticket", False, "mints a one-use socket ticket"),
    RouteRule("POST", "/api/webapp/window-ticket", False, "mints a one-use window ticket"),
    RouteRule("POST", "/api/files/ticket", False, "mints a one-use file download ticket"),
    # Chat uploads and file operations: explicit user uploads/exports/file edits, no settings.
    RouteRule("POST", "/api/chat/file-upload", False, "stages a picked chat file"),
    RouteRule("POST", "/api/chat/image-upload", False, "stages a pasted chat image"),
    RouteRule("POST", "/api/chat/media-upload", False, "stages a picked chat media file"),
    RouteRule("POST", "/api/files/upload", False, "uploads a managed file"),
    RouteRule("POST", "/api/files/upload-stream", False, "uploads a managed file (streamed)"),
    RouteRule("POST", "/api/files/mkdir", False, "creates a managed directory"),
    RouteRule("DELETE", "/api/files", False, "deletes a managed file"),
    RouteRule("POST", "/api/fs/write-text", False, "saves a text file from the editor"),
    RouteRule("POST", "/api/fs/rename", False, "renames a workspace file"),
    RouteRule("POST", "/api/fs/export-report", False, "exports a report to a file"),
    # Voice: realtime sessions, leases, transcription and speech synthesis.
    RouteRule("POST", "/api/audio/transcribe", False, "transcribes a recording"),
    RouteRule("POST", "/api/audio/speak", False, "synthesizes speech"),
    RouteRule("POST", "/api/audio/tts-lease", False, "warms/releases the TTS engine"),
    RouteRule("POST", "/api/audio/stt-lease", False, "warms/releases the STT engine"),
    RouteRule("POST", "/api/audio/voice-live/session", False, "opens a live voice session"),
    RouteRule("POST", "/api/audio/voice-live/release", False, "releases a live voice session"),
    # Plugin reconciliation and the plugin-owned API namespace.
    RouteRule("POST", "/api/desktop-plugins/reconcile", False, "reconciles desktop plugin halves"),
    RouteRule("POST", "/api/desktop-plugins/adopt", False, "adopts a desktop plugin half"),
    RouteRule("POST", "/api/plugins/{name}/{path:path}", False, "plugin-owned API route"),
    RouteRule("DELETE", "/api/plugins/{name}/{path:path}", False, "plugin-owned API route"),
    RouteRule("PATCH", "/api/plugins/{name}/{path:path}", False, "plugin-owned API route"),
    RouteRule("PUT", "/api/plugins/{name}/{path:path}", False, "plugin-owned API route"),
    # UI preferences live in their own machine store, not config.yaml.
    RouteRule("PATCH", "/api/ui-preferences", False, "writes the UI-preferences store"),
    # Webapp experiment evaluation and peer/relay proxies.
    RouteRule("POST", "/api/webapp/experiments/evaluate", False, "evaluates experiment variants"),
    RouteRule("POST", "/api/relay/{connection_id}/{path:path}", False, "proxies to a saved gateway"),
    RouteRule("DELETE", "/api/relay/{connection_id}/{path:path}", False, "proxies to a saved gateway"),
    RouteRule("PATCH", "/api/relay/{connection_id}/{path:path}", False, "proxies to a saved gateway"),
    RouteRule("PUT", "/api/relay/{connection_id}/{path:path}", False, "proxies to a saved gateway"),
    RouteRule("POST", "/api/peer/{path:path}", False, "proxies to a peer gateway"),
    RouteRule("DELETE", "/api/peer/{path:path}", False, "proxies to a peer gateway"),
    RouteRule("PATCH", "/api/peer/{path:path}", False, "proxies to a peer gateway"),
    # Session/cron/git/skill/cloud data: real stores not affected by an ignored config.yaml.
    RouteRule("POST", "/api/sessions/bulk-delete", False, "deletes sessions"),
    RouteRule("DELETE", "/api/sessions/empty", False, "deletes empty sessions"),
    RouteRule("POST", "/api/sessions/import", False, "imports sessions"),
    RouteRule("POST", "/api/sessions/owner-backfill", False, "backfills session owners"),
    RouteRule("POST", "/api/sessions/prune", False, "prunes sessions"),
    RouteRule("DELETE", "/api/sessions/{session_id}", False, "deletes a session"),
    RouteRule("PATCH", "/api/sessions/{session_id}", False, "renames a session"),
    RouteRule("POST", "/api/cron/jobs", False, "creates a cron job"),
    RouteRule("POST", "/api/cron/jobs/paused/{draft_id}", False, "creates a paused cron job"),
    RouteRule("PUT", "/api/cron/jobs/{job_id}", False, "updates a cron job"),
    RouteRule("POST", "/api/cron/jobs/{job_id}/pause", False, "pauses a cron job"),
    RouteRule("POST", "/api/cron/jobs/{job_id}/resume", False, "resumes a cron job"),
    RouteRule("POST", "/api/cron/jobs/{job_id}/trigger", False, "triggers a cron job"),
    RouteRule("POST", "/api/cron/jobs/{job_id}/cancel", False, "cancels a cron job"),
    RouteRule("DELETE", "/api/cron/jobs/{job_id}", False, "deletes a cron job"),
    RouteRule("POST", "/api/cron/fire", False, "managed-cron fire webhook"),
    RouteRule("POST", "/api/cron/blueprints/instantiate", False, "creates a cron job from a blueprint"),
    RouteRule("POST", "/api/git/review/pr-list", False, "lists pull requests"),
    RouteRule("POST", "/api/git/review/stage", False, "stages git changes"),
    RouteRule("POST", "/api/git/review/unstage", False, "unstages git changes"),
    RouteRule("POST", "/api/git/review/revert", False, "reverts git changes"),
    RouteRule("POST", "/api/git/review/commit", False, "commits git changes"),
    RouteRule("POST", "/api/git/review/push", False, "pushes git changes"),
    RouteRule("POST", "/api/git/review/create-pr", False, "creates a pull request"),
    RouteRule("POST", "/api/git/worktree/add", False, "adds a git worktree"),
    RouteRule("POST", "/api/git/worktree/remove", False, "removes a git worktree"),
    RouteRule("POST", "/api/git/branch/switch", False, "switches git branch"),
    RouteRule("PUT", "/api/skills/lock", False, "writes the skill lock sidecar"),
    RouteRule("POST", "/api/skills", False, "creates a skill"),
    RouteRule("PUT", "/api/skills/content", False, "edits a skill"),
    RouteRule("POST", "/api/skills/hub/install", False, "installs a skill"),
    RouteRule("POST", "/api/skills/hub/uninstall", False, "uninstalls a skill"),
    RouteRule("POST", "/api/skills/hub/update", False, "updates skills"),
    RouteRule("POST", "/api/cloud/machines/refresh", False, "refreshes cloud machines"),
    RouteRule("POST", "/api/cloud/agents/{agent_id}/start", False, "starts a cloud agent"),
    RouteRule("POST", "/api/cloud/agents/{agent_id}/connect", False, "connects a cloud agent"),
    RouteRule("POST", "/api/cloud/agents/{agent_id}/token", False, "mints a cloud agent token"),
    # Profiles: explicit exports are still allowed; pull-request lookup is read-only.
    RouteRule("POST", "/api/profiles/sessions/pull-requests", False, "reads session pull-request links"),
    RouteRule("POST", "/api/profiles/{name}/export", False, "exports a profile"),
    RouteRule("POST", "/api/profiles/{name}/export/download", False, "exports a profile for download"),
    # Local-model artifacts (a config write is the activate/quickstart/server routes above).
    RouteRule("POST", "/api/local-models/runtime/install", False, "installs a local runtime"),
    RouteRule("POST", "/api/local-models/download", False, "downloads a model"),
    RouteRule("POST", "/api/local-models/download/pause", False, "pauses a model download"),
    RouteRule("POST", "/api/local-models/download/resume", False, "resumes a model download"),
    RouteRule("DELETE", "/api/local-models/models/{model_id}", False, "deletes a downloaded model"),
    RouteRule("POST", "/api/local-models/eject", False, "unloads a model"),
    RouteRule("POST", "/api/local-models/download-browsed", False, "downloads a browsed model"),
    RouteRule("POST", "/api/local-models/sideload", False, "registers a local model file"),
    # Transient flows, probes and diagnostics (no persistent settings write).
    RouteRule("POST", "/api/env/reveal", False, "reveals one env value (token-protected read)"),
    RouteRule("POST", "/api/providers/validate", False, "probes a provider credential"),
    RouteRule("POST", "/api/providers/custom-endpoints/validate", False, "probes a custom endpoint"),
    RouteRule("POST", "/api/mcp/servers/{name}/test", False, "probes an MCP server"),
    RouteRule("DELETE", "/api/mcp/oauth/flows/{flow_id}", False, "cancels an MCP OAuth flow"),
    RouteRule("POST", "/api/messaging/platforms/{platform_id}/test", False, "probes a messaging platform"),
    RouteRule("POST", "/api/messaging/telegram/onboarding/start", False, "starts a transient onboarding"),
    RouteRule("DELETE", "/api/messaging/telegram/onboarding/{pairing_id}", False, "cancels a transient onboarding"),
    RouteRule("POST", "/api/messaging/whatsapp/onboarding/start", False, "starts a transient onboarding"),
    RouteRule("DELETE", "/api/messaging/whatsapp/onboarding/{pairing_id}", False, "cancels a transient onboarding"),
    RouteRule("POST", "/api/messaging/relay/{platform}/link", False, "requests a relay account link"),
    RouteRule("DELETE", "/api/messaging/relay/{platform}/accounts/{platform_user_id}", False, "unlinks a relay account"),
    RouteRule("POST", "/api/gateway-connections/{connection_id}/test", False, "probes a saved gateway"),
    RouteRule("POST", "/api/ops/doctor", False, "runs diagnostics"),
    RouteRule("POST", "/api/ops/security-audit", False, "runs a read-only security audit"),
    RouteRule("POST", "/api/ops/backup", False, "writes a backup archive"),
    RouteRule("POST", "/api/ops/checkpoints/prune", False, "prunes checkpoint data"),
    RouteRule("POST", "/api/ops/prompt-size", False, "measures prompt size"),
    RouteRule("POST", "/api/ops/dump", False, "exports a diagnostic dump"),
    RouteRule("POST", "/api/ops/debug-share", False, "uploads a debug report"),
    RouteRule("POST", "/api/ops/transfer/chunk", False, "receives an upload chunk"),
    RouteRule("POST", "/api/ops/transfer/pack", False, "packs profiles into an export"),
    RouteRule("POST", "/api/ops/transfer/pack/discard", False, "discards an export pack"),
    RouteRule("POST", "/api/health/retirement", False, "backend retirement fence"),
    RouteRule("PUT", "/api/curator/paused", False, "writes curator state"),
    RouteRule("POST", "/api/curator/run", False, "runs the curator"),
    RouteRule("DELETE", "/api/learning/node", False, "deletes a learned node"),
    RouteRule("PUT", "/api/learning/node", False, "edits a learned node"),
    RouteRule("POST", "/api/memory/reset", False, "resets memory data"),
)

ROUTE_INVENTORY: tuple[RouteRule, ...] = _SETTINGS_ROUTES + _EXEMPT_ROUTES

_COMPILED: tuple[tuple[str, Pattern[str], bool], ...] = tuple(
    (rule.method, _path_regex(rule.path), rule.changes_settings) for rule in ROUTE_INVENTORY
)


def route_is_exempt(method: str, path: str) -> bool:
    """True when *method* *path* is a classified route that changes no settings."""
    upper = method.upper()
    for rule_method, pattern, changes_settings in _COMPILED:
        if rule_method == upper and pattern.fullmatch(path):
            return not changes_settings
    return False


def refusal_detail() -> str:
    """The client-facing refusal for a settings route while config.yaml is ignored."""
    from hermes_cli.config_backend import ConfigIgnoredError

    return str(ConfigIgnoredError())
