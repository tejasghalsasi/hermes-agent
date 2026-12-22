"""A model provider this build ships as a bundled plugin is present.

The left-core migration checks the profile's ``plugins/`` dir for a row's plugin. A build
that installs the plugin under the bundled plugins root (``$HERMES_BUNDLED_PLUGINS/
model-providers/google``, as Nix/packaged installs do) already has it, so the migration must
not warn "not installed" or fetch a second copy for the profile (#174687).
"""

from __future__ import annotations

import hermes_cli.left_core_migration as lcm
from hermes_cli.left_core_migration import migrate as lcm_migrate


def _bundled_provider(tmp_path, name: str):
    bundled = tmp_path / "bundled" / "model-providers" / name
    bundled.mkdir(parents=True)
    (bundled / "__init__.py").write_text("", encoding="utf-8")
    return tmp_path / "bundled"


def _home(tmp_path, config: str):
    home = tmp_path / "home"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(config, encoding="utf-8")
    return home


def test_bundled_google_provider_is_not_reported_missing_or_installed(tmp_path, monkeypatch):
    import hermes_cli.memory_provider_migration as mpm
    from hermes_cli import plugins

    monkeypatch.setattr(lcm_migrate, "_attempted", set())
    monkeypatch.setattr(mpm, "catalog_source", lambda name: name)
    bundled = _bundled_provider(tmp_path, "google")
    monkeypatch.setattr(plugins, "get_bundled_plugins_dir", lambda: bundled)
    home = _home(tmp_path, "model:\n  provider: google-ai-ultra\n")
    calls, said = [], []

    def install(name):
        calls.append(name)
        return {"ok": True}

    assert lcm.migrate_home(home, install=install, say=said.append) == []
    assert calls == []
    assert said == []


def test_without_the_bundled_copy_the_row_is_still_installed(tmp_path, monkeypatch):
    """A build that dropped the bundled provider keeps the normal migration."""
    import hermes_cli.memory_provider_migration as mpm
    from hermes_cli import plugins

    monkeypatch.setattr(lcm_migrate, "_attempted", set())
    monkeypatch.setattr(mpm, "catalog_source", lambda name: name)
    monkeypatch.setattr(plugins, "get_bundled_plugins_dir", lambda: tmp_path / "bundled")
    home = _home(tmp_path, "model:\n  provider: google-ai-ultra\n")
    calls, said = [], []

    def install(name):
        calls.append(name)
        (home / "plugins" / name).mkdir(parents=True)
        return {"ok": True}

    assert lcm.migrate_home(home, install=install, say=said.append) == ["google"]
    assert calls == ["google"]
