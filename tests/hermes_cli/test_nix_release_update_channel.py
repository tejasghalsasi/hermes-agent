"""#174808: a Nix install pinned to a release compares against stable, not advancing main."""
import json

def _nix_stamp(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "install-stamp.json").write_text(json.dumps({
        "schemaVersion": 2,
        "payload": "bootstrap",
        "distribution": "nix",
        "updateMechanism": "external",
        "tag": None,
        "source": "nix",
        "baseVersion": "1.0.8",
        "displayVersion": "1.0.8",
    }), encoding="utf-8")


def test_nix_install_defaults_to_stable_notification_channel(tmp_path):
    from hermes_cli.update_channel import CHANNEL_STABLE, default_channel, resolve_update_channel

    _nix_stamp(tmp_path)
    assert default_channel(tmp_path) == CHANNEL_STABLE
    assert resolve_update_channel({}, tmp_path) == CHANNEL_STABLE
