"""Re-registering a plugin's own tool releases the superseded registration handle."""
from __future__ import annotations

import gc
import weakref

from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
from registration_lifecycle import replacement_coordinator
from tools.registry import registry


def _manifest() -> PluginManifest:
    return PluginManifest(name="reregister_probe", key="reregister_probe")


def _register(ctx: PluginContext, name: str, marker: str):
    return ctx.register_tool(
        name=name,
        toolset="reregister_probe_toolset",
        schema={"name": name, "parameters": {"type": "object", "properties": {}}},
        handler=lambda args, **kwargs: marker,
    )


def test_repeated_register_tool_disposes_superseded_handles_and_keeps_live_lease():
    manager = PluginManager()
    manifest = _manifest()
    ctx = PluginContext(manifest, manager)
    name = "reregister_probe_tool"
    scope = manager.scope_key
    previous = registry.snapshot_registration(name, scope=scope)
    current = None
    try:
        first = _register(ctx, name, "first")
        assert first is not None and first.active
        first_ref = weakref.ref(first)
        first_lease_ref = weakref.ref(first.release.__self__)

        second = _register(ctx, name, "second")
        current = second
        assert second is not None and second.active
        assert not first.active
        assert first not in manager._ownership_ledger.get(ctx.plugin_id, [])
        assert first not in manager._registration_order
        assert registry.get_entry(name, scope=scope).handler({}) == "second"

        leases = replacement_coordinator._active.get(("tool", scope, name), [])
        assert leases == [second_lease := second.release.__self__]
        assert second_lease.predecessor is None
        del first
        gc.collect()
        assert first_ref() is None
        assert first_lease_ref() is None

        # A refresh loop keeps one live registration, not one generation per refresh.
        for index in range(3):
            third = _register(ctx, name, f"next-{index}")
            assert third is not None and third.active
            assert second.active is False
            second = third
            current = second
            del third
        gc.collect()
        held = [
            r for r in manager._ownership_ledger.get(ctx.plugin_id, [])
            if r.kind == "tool" and r.key == name
        ]
        assert held == [second]
        assert len(replacement_coordinator._active.get(("tool", scope, name), [])) == 1
        assert len(manager._registration_order) == 1
        assert registry.get_entry(name, scope=scope).handler({}) == "next-2"
    finally:
        if current is not None:
            current.dispose()
        latest = registry.snapshot_registration(name, scope=scope)
        if latest is not None:
            registry.restore_registration(name, latest, previous, scope=scope)


def test_repeated_register_tool_unload_restores_base_and_reload_works():
    manager = PluginManager()
    manifest = _manifest()
    name = "reregister_probe_reload_tool"
    scope = manager.scope_key
    previous = registry.snapshot_registration(name, scope=scope)
    try:
        ctx = PluginContext(manifest, manager)
        first = _register(ctx, name, "first")
        assert first is not None
        second = _register(ctx, name, "second")
        assert second is not None and second.active
        assert first.active is False
        assert registry.get_entry(name, scope=scope).handler({}) == "second"

        assert manager.unload("reregister_probe") is True
        assert registry.snapshot_registration(name, scope=scope) is previous
        assert manager._ownership_ledger == {}
        assert manager._registration_order == []
        assert not second.active

        reloaded = PluginContext(manifest, manager)
        third = _register(reloaded, name, "reloaded")
        assert third is not None and third.active
        assert registry.get_entry(name, scope=scope).handler({}) == "reloaded"
        assert manager.unload("reregister_probe") is True
        assert registry.snapshot_registration(name, scope=scope) is previous
    finally:
        latest = registry.snapshot_registration(name, scope=scope)
        if latest is not None:
            registry.restore_registration(name, latest, previous, scope=scope)
