"""LAN-direct transfer orchestration: eligibility detection, token-issuing
sequencing, progress tracking, relay fallback."""

import asyncio

import pytest

from app.networking.connections import manager
from app.orchestration import dispatcher
from app.services import lan_transfers

pytestmark = pytest.mark.asyncio


async def _register(client, headers, name="PC"):
    r = await client.post("/api/v1/devices", json={"name": name}, headers=headers)
    return r.json()


def _connect(device_id, public_ip="203.0.113.7", lan_address="192.168.1.5", lan_port=7891):
    """Fake a live agent socket with LAN metadata."""
    manager.register(device_id, object(), meta={
        "public_ip": public_ip, "lan_address": lan_address, "lan_port": lan_port,
    })


@pytest.fixture(autouse=True)
def _clean_lan():
    yield
    for d in manager.connected_devices:
        manager.unregister(d)
    lan_transfers._sessions.clear()


@pytest.fixture
def dispatches(monkeypatch):
    """Capture dispatcher.dispatch calls instead of touching real agents."""
    calls = []

    async def fake_dispatch(device_id, tool, args, timeout=30.0):
        calls.append({"device_id": device_id, "tool": tool, "args": args})
        if tool == "lan_receive":
            return {"port": 7891, "ok": True}
        if tool == "lan_push":
            return {"sent": 123, "sha256": "x" * 64}
        return {}

    monkeypatch.setattr(dispatcher, "dispatch", fake_dispatch)
    return calls


async def test_relay_when_target_has_no_lan(client, auth_headers, dispatches):
    dev = await _register(client, auth_headers)
    manager.register(dev["id"], object(), meta={"public_ip": "203.0.113.7"})
    r = await client.post(
        f"/api/v1/devices/{dev['id']}/lan-download",
        json={"path": "C:\\docs\\a.zip"}, headers=auth_headers)
    assert r.json()["mode"] == "relay"


async def test_relay_when_no_receiver_device(client, auth_headers, dispatches):
    dev = await _register(client, auth_headers)
    _connect(dev["id"])
    r = await client.post(
        f"/api/v1/devices/{dev['id']}/lan-download",
        json={"path": "C:\\docs\\a.zip"}, headers=auth_headers)
    assert r.json()["mode"] == "relay"


async def test_relay_when_different_public_ip(client, auth_headers, dispatches):
    target = await _register(client, auth_headers, "Target")
    mine = await _register(client, auth_headers, "Mine")
    _connect(target["id"], public_ip="203.0.113.7")
    _connect(mine["id"], public_ip="198.51.100.9")   # different site
    r = await client.post(
        f"/api/v1/devices/{target['id']}/lan-download",
        json={"path": "C:\\docs\\a.zip"}, headers=auth_headers)
    assert r.json()["mode"] == "relay"


async def test_lan_mode_when_eligible(client, auth_headers, dispatches):
    target = await _register(client, auth_headers, "Target")
    mine = await _register(client, auth_headers, "Mine")
    _connect(target["id"], lan_address="192.168.1.10")
    _connect(mine["id"], lan_address="192.168.1.20")

    r = await client.post(
        f"/api/v1/devices/{target['id']}/lan-download",
        json={"path": "C:\\docs\\report.zip"}, headers=auth_headers)
    body = r.json()
    assert body["mode"] == "lan"
    assert body["name"] == "report.zip"
    assert body["receiver_device"] == "Mine"

    # the push is dispatched in a background task — let it run first
    await asyncio.sleep(0.05)

    # receiver was primed BEFORE the sender was told to push, same token
    kinds = [(c["device_id"], c["tool"]) for c in dispatches]
    assert (mine["id"], "lan_receive") in kinds
    assert (target["id"], "lan_push") in kinds
    assert kinds.index((mine["id"], "lan_receive")) < kinds.index((target["id"], "lan_push"))
    recv = next(c for c in dispatches if c["tool"] == "lan_receive")
    push = next(c for c in dispatches if c["tool"] == "lan_push")
    assert recv["args"]["token"] == push["args"]["token"]
    assert recv["args"]["transfer_id"] == push["args"]["transfer_id"] == body["transfer_id"]
    assert push["args"]["hosts"] == ["192.168.1.20"]
    assert push["args"]["port"] == 7891
    assert push["args"]["path"] == "C:\\docs\\report.zip"

    s = await client.get(f"/api/v1/lan-transfers/{body['transfer_id']}", headers=auth_headers)
    assert s.status_code == 200
    assert s.json()["status"] == "done"


async def test_relay_when_receiver_agent_is_old(client, auth_headers, monkeypatch):
    target = await _register(client, auth_headers, "Target")
    mine = await _register(client, auth_headers, "Mine")
    _connect(target["id"])
    _connect(mine["id"], lan_address="192.168.1.20")

    from app.orchestration.dispatcher import CommandFailed

    async def failing(device_id, tool, args, timeout=30.0):
        if tool == "lan_receive":
            raise CommandFailed("unknown tool: lan_receive")
        return {}

    monkeypatch.setattr(dispatcher, "dispatch", failing)
    r = await client.post(
        f"/api/v1/devices/{target['id']}/lan-download",
        json={"path": "C:\\docs\\a.zip"}, headers=auth_headers)
    assert r.json()["mode"] == "relay"


async def test_progress_updates_visible_in_status(client, auth_headers, monkeypatch):
    target = await _register(client, auth_headers, "Target")
    mine = await _register(client, auth_headers, "Mine")
    _connect(target["id"])
    _connect(mine["id"], lan_address="192.168.1.20")

    # the push hangs mid-transfer so the session stays in flight
    never = asyncio.Event()

    async def hanging(device_id, tool, args, timeout=30.0):
        if tool == "lan_receive":
            return {"ok": True}
        if tool == "lan_push":
            await never.wait()
        return {}

    monkeypatch.setattr(dispatcher, "dispatch", hanging)
    r = await client.post(
        f"/api/v1/devices/{target['id']}/lan-download",
        json={"path": "C:\\docs\\big.iso"}, headers=auth_headers)
    tid = r.json()["transfer_id"]

    lan_transfers.progress({"transfer_id": tid, "received": 500, "size": 1000})
    s = await client.get(f"/api/v1/lan-transfers/{tid}", headers=auth_headers)
    assert s.json()["received"] == 500
    assert s.json()["size"] == 1000
    assert s.json()["status"] == "active"


async def test_status_hidden_from_other_users(client, auth_headers, other_auth_headers, dispatches):
    target = await _register(client, auth_headers, "Target")
    mine = await _register(client, auth_headers, "Mine")
    _connect(target["id"])
    _connect(mine["id"], lan_address="192.168.1.20")
    r = await client.post(
        f"/api/v1/devices/{target['id']}/lan-download",
        json={"path": "C:\\docs\\a.zip"}, headers=auth_headers)
    tid = r.json()["transfer_id"]
    s = await client.get(f"/api/v1/lan-transfers/{tid}", headers=other_auth_headers)
    assert s.status_code == 404


async def test_failed_push_marks_session_failed(client, auth_headers, monkeypatch):
    target = await _register(client, auth_headers, "Target")
    mine = await _register(client, auth_headers, "Mine")
    _connect(target["id"])
    _connect(mine["id"], lan_address="192.168.1.20")

    from app.orchestration.dispatcher import CommandFailed

    async def failing(device_id, tool, args, timeout=30.0):
        if tool == "lan_receive":
            return {"ok": True}
        if tool == "lan_push":
            raise CommandFailed("no reachable route to receiver")
        return {}

    monkeypatch.setattr(dispatcher, "dispatch", failing)
    r = await client.post(
        f"/api/v1/devices/{target['id']}/lan-download",
        json={"path": "C:\\docs\\a.zip"}, headers=auth_headers)
    tid = r.json()["transfer_id"]
    assert r.json()["mode"] == "lan"
    await asyncio.sleep(0.05)
    s = await client.get(f"/api/v1/lan-transfers/{tid}", headers=auth_headers)
    assert s.json()["status"] == "failed"
    assert "no reachable route" in s.json()["error"]
    assert s.json()["received"] == 0   # zero bytes → the client falls back to relay
