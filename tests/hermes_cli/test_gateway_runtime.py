"""Runtime discovery must distinguish absence from an unsafe/live owner."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest


@asynccontextmanager
async def control_peer(home: Path, payload: dict):
    from gateway.control_socket import GatewayControlServer

    home.mkdir(mode=0o700)
    server = GatewayControlServer(home, verb_handlers={"identify": lambda: payload})
    assert await server.start()
    pointer = home / "gateway.sock.path"
    if pointer.exists():
        pointer.chmod(0o600)
    try:
        yield server
    finally:
        await server.stop()


@pytest.mark.platforms("linux")
def test_live_discovery_does_not_treat_an_unusable_owner_as_absent(tmp_path):
    from hermes_cli.gateway_runtime import discover_gateway_endpoint

    async def probe():
        home = tmp_path / "profile"
        identity = str(home.resolve())
        payload = {
            "protocol": 1,
            "runtime_protocol": 1,
            "instance_id": "fixture-instance",
            "authority_epoch": 1,
            "hermes_home": identity,
            "state": "ready",
            "api_origin": "http://127.0.0.1:41817",
            "supervisor": "none",
            "served_profiles": [{"profile_id": identity, "home": identity}],
            "capabilities": ["session-authority-v1"],
        }
        absent = await asyncio.to_thread(discover_gateway_endpoint, home, timeout=1)
        assert absent.state == "absent"
        async with control_peer(home, payload):
            ready = await asyncio.to_thread(discover_gateway_endpoint, home, timeout=1)
            assert ready.state == "ready"
            assert ready.endpoint.profile_id == identity
            assert ready.endpoint.instance_id == "fixture-instance"
            assert ready.endpoint.api_origin == "http://127.0.0.1:41817"
            for key, value, expected in [
                ("runtime_protocol", 99, "incompatible"),
                ("runtime_protocol", True, "incompatible"),
                ("served_profiles", [], "inaccessible"),
                ("state", "draining", "draining"),
                ("api_origin", "http://secret:credential@127.0.0.1:41817", "inaccessible"),
                ("api_origin", "http://example.com:41817", "inaccessible"),
                ("authority_epoch", True, "inaccessible"),
                ("capabilities", [], "incompatible"),
            ]:
                old = payload[key]
                payload[key] = value
                observed = await asyncio.to_thread(discover_gateway_endpoint, home, timeout=1)
                assert observed.state == expected, (key, observed)
                assert "credential" not in repr(observed)
                payload[key] = old
        # A forged pointer is not permission to connect somewhere else or spawn.
        (home / "gateway.sock.path").write_text(str(tmp_path / "foreign.sock"))
        (home / "gateway.sock.path").chmod(0o666)
        refused = await asyncio.to_thread(discover_gateway_endpoint, home, timeout=1)
        assert refused.state == "inaccessible"

    asyncio.run(probe())


@pytest.mark.platforms("linux")
def test_fifo_control_pointer_is_rejected_without_a_writer(tmp_path):
    import os
    import subprocess
    import sys

    home = tmp_path / 'fifo-profile'
    home.mkdir(mode=0o700)
    os.mkfifo(home / 'gateway.sock.path', 0o600)
    code = (
        'import sys; from pathlib import Path; '
        'from hermes_cli.gateway_runtime import discover_gateway_endpoint; '
        'r = discover_gateway_endpoint(Path(sys.argv[1]), timeout=0.1); '
        'print(r.state, r.reason_code)'
    )
    try:
        result = subprocess.run(
            [sys.executable, '-c', code, str(home)],
            cwd=Path(__file__).resolve().parents[2], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=3, check=False
        )
    except subprocess.TimeoutExpired:
        pytest.fail('discovery blocked on a FIFO instead of rejecting its file type')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'inaccessible unsafe_control_pointer'


@asynccontextmanager
async def control_peer_for_existing(home: Path, payload: dict):
    """A control server on *home* that already exists (``control_peer`` makes the dir itself)."""
    from gateway.control_socket import GatewayControlServer

    server = GatewayControlServer(home, verb_handlers={"identify": lambda: payload})
    assert await server.start()
    pointer = home / "gateway.sock.path"
    if pointer.exists():
        pointer.chmod(0o600)
    try:
        yield server
    finally:
        await server.stop()


@pytest.mark.platforms("linux")
def test_a_manually_parked_profile_is_a_terminal_verdict_not_a_silent_deadline(tmp_path):
    """`hermes -p X gateway stop` writes gateway.parked and drops X from served_profiles, but the
    multiplexer publishes only its own parks under parked_profiles. X's client must still get the
    terminal profile_parked verdict naming the way back instead of waiting out the whole ensure
    deadline for a roster entry that will never appear."""
    from hermes_cli import gateway_runtime as runtime

    async def probe():
        root = tmp_path / "hermes"
        home = root / "profiles" / "alpha"
        sibling = root / "profiles" / "beta"
        for profile in (home, sibling):
            profile.mkdir(parents=True, mode=0o700, exist_ok=True)
        (root / "config.yaml").write_text("{}\n", encoding="utf-8")
        (home / "gateway.parked").write_text("", encoding="utf-8")
        identity = str(root.resolve())
        payload = {
            "protocol": 1,
            "runtime_protocol": 1,
            "instance_id": "mux-instance",
            "authority_epoch": 1,
            "hermes_home": identity,
            "state": "ready",
            "api_origin": "http://127.0.0.1:41817",
            "supervisor": "none",
            "served_profiles": [{"profile_id": identity, "home": identity}],
            "parked_profiles": {},
            "capabilities": ["session-authority-v1"],
        }
        async with control_peer_for_existing(root, payload):
            observed = await asyncio.to_thread(runtime.discover_gateway_endpoint, home, timeout=1)
            assert (observed.state, observed.reason_code) == ("inaccessible", "profile_parked")
            assert "gateway start" in (observed.detail or "")
            # A sibling with no marker is still simply absent: nothing to claim as parked.
            other = await asyncio.to_thread(runtime.discover_gateway_endpoint, sibling, timeout=1)
            assert (other.state, other.reason_code) == ("absent", None)
            ensured = await asyncio.to_thread(runtime.ensure_gateway_runtime, home, timeout=1)
            assert (ensured.state, ensured.reason_code) == ("inaccessible", "profile_parked")

    asyncio.run(probe())
