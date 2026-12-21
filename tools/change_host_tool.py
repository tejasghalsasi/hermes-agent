#!/usr/bin/env python3
"""change_host — model-facing execution-host switch.

The host list and persisted state live in :mod:`tools.user_device.hosts`; this module only
registers the tool. Switching changes which host later ``terminal``/``read_file``/``write_file``/
``patch``/``search_files`` calls act on when they omit ``device`` (``tools.user_device.dispatch``).
"""

from __future__ import annotations

import json

from tools.registry import registry, tool_error
from tools.user_device.hosts import HostError, change_host


def change_host_tool(host=None, *, session_id=None, task_id=None) -> str:
    """Report the current/available hosts, or switch this session to *host*."""
    try:
        payload = change_host(host, session_id=session_id, task_id=task_id)
    except HostError as exc:
        return tool_error(str(exc))
    return json.dumps(payload, ensure_ascii=False)


registry.register(
    name="change_host",
    toolset="hosts",
    schema={
        "name": "change_host",
        "description": (
            "Switch the host for later tool calls that omit `device`. Hosts are this machine "
            "(`agent`, the default), the user's computer through Hermes Desktop (`user`), or a "
            "saved SSH machine enabled for the agent (its machine id). Switching keeps the same "
            "tool names and parameters — after it, `terminal`, `read_file`, `write_file`, `patch` "
            "and `search_files` calls without a `device` argument run on the chosen host until it "
            "is changed again or the session ends. Explicit `device` arguments still win. Omit "
            "`host` to see the current host and the available hosts."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "host": {
                    "type": "string",
                    "description": (
                        "Host id to switch to: `agent` for this machine, `user` for the user's "
                        "computer, or a saved machine id. Omit to report the current host and "
                        "available hosts without changing anything."
                    ),
                },
            },
            "required": [],
        },
    },
    handler=lambda args, **kw: change_host_tool(
        args.get("host"), session_id=kw.get("session_id"), task_id=kw.get("task_id")),
    emoji="🖥️",
)
