"""Admit ACP prompt attachment blocks that omit a schema-required field (#181008).

``agent-client-protocol`` marks ``ResourceLink.name`` required, so its router rejects the whole
``session/prompt`` request as ``Invalid params`` when a client sends a ``resource_link`` block
without ``name``. Hermes can render such a link from its URI alone
(``content._resource_display_name`` falls back to the URI basename), so the block is admitted with
``name=None`` instead of failing a turn the user cannot retry.

``PromptRequest`` validation runs in the library router before ``GatewayACPAgent.prompt`` is
called, so the field is relaxed on the pinned schema models once at server start.
"""

from __future__ import annotations

from typing import Optional

_installed = False


def install_lenient_prompt_blocks() -> None:
    """Make ``ResourceLink.name`` optional on the pinned ACP schema models (idempotent)."""
    global _installed
    if _installed:
        return

    from acp import schema

    for model_name in ("ResourceLink", "ResourceContentBlock"):
        model = getattr(schema, model_name)
        field = model.model_fields.get("name")
        if field is not None and field.is_required():
            field.annotation = Optional[str]
            field.default = None
        model.model_rebuild(force=True)
    schema.PromptRequest.model_rebuild(force=True)
    _installed = True
