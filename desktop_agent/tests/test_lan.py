"""LAN-direct transfer roundtrip tests: real TLS server + real push client
over loopback, verifying byte-identical delivery, token enforcement and
collision naming."""

from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from networking.lan import LanServer, push_file  # noqa: E402


@pytest.fixture()
def downloads(tmp_path, monkeypatch):
    """Redirect the receiver's Downloads folder into the test tmp dir."""
    target = tmp_path / "downloads"
    target.mkdir()
    monkeypatch.setattr("networking.lan.downloads_dir", lambda: target)
    return target


@asynccontextmanager
async def running_server(tmp_path):
    data = tmp_path / "agent-data"
    data.mkdir(exist_ok=True)
    srv = LanServer(data)
    port = await srv.start(ports=(0,))   # ephemeral — never collides
    assert port
    try:
        yield srv
    finally:
        await srv.close()


def _big_file(tmp_path: Path, size: int = 3 * 1024 * 1024 + 777) -> Path:
    """3MB+ of deterministic bytes — spans many chunks."""
    src = tmp_path / "payload.bin"
    rng = bytes((i * 37 + 11) % 256 for i in range(4096))
    with src.open("wb") as f:
        written = 0
        while written < size:
            n = min(4096, size - written)
            f.write(rng[:n])
            written += n
    return src


def test_roundtrip_delivers_identical_bytes(tmp_path, downloads):
    src = _big_file(tmp_path)

    async def main():
        async with running_server(tmp_path) as srv:
            token = "deadbeef" * 8
            srv.expect("t-1", token)
            result = await push_file(["127.0.0.1"], srv.port, token, "t-1", src)
            return result, srv

    result, srv = asyncio.run(main())
    delivered = downloads / "payload.bin"
    assert delivered.exists()
    assert delivered.read_bytes() == src.read_bytes()
    assert result["sent"] == src.stat().st_size
    assert len(result["sha256"]) == 64
    # single-use: the token is consumed by the first transfer
    assert srv._pending == {}


def test_empty_file_roundtrips(tmp_path, downloads):
    """A 0-byte file must not deadlock the receiver's read loop."""
    src = tmp_path / "empty.txt"
    src.write_bytes(b"")

    async def main():
        async with running_server(tmp_path) as srv:
            srv.expect("t-empty", "tok")
            return await asyncio.wait_for(
                push_file(["127.0.0.1"], srv.port, "tok", "t-empty", src), timeout=15)

    result = asyncio.run(main())
    assert result["sent"] == 0
    assert (downloads / "empty.txt").exists()
    assert (downloads / "empty.txt").read_bytes() == b""


def test_collision_renames_instead_of_overwriting(tmp_path, downloads):
    src = _big_file(tmp_path, size=10_000)
    (downloads / "payload.bin").write_bytes(b"pre-existing")

    async def main():
        async with running_server(tmp_path) as srv:
            srv.expect("t-2", "abc")
            await push_file(["127.0.0.1"], srv.port, "abc", "t-2", src)

    asyncio.run(main())
    assert (downloads / "payload.bin").read_bytes() == b"pre-existing"
    assert (downloads / "payload (1).bin").read_bytes() == src.read_bytes()


def test_unknown_token_rejected(tmp_path, downloads):
    src = _big_file(tmp_path, size=10_000)

    async def main():
        async with running_server(tmp_path) as srv:
            srv.expect("t-3", "right-token")
            await push_file(["127.0.0.1"], srv.port, "wrong-token", "t-3", src)

    with pytest.raises(Exception, match="rejected|unknown|expired"):
        asyncio.run(main())
    assert list(downloads.iterdir()) == []


def test_falls_through_to_reachable_host(tmp_path, downloads):
    src = _big_file(tmp_path, size=1000)

    async def main():
        async with running_server(tmp_path) as srv:
            srv.expect("t-4", "tok")
            # nothing listens at the first address; the second one works
            return await push_file(
                ["192.0.2.1", "127.0.0.1"], srv.port, "tok", "t-4", src)

    # 192.0.2.1 is TEST-NET-1, unroutable — must fail fast and fall through
    result = asyncio.run(main())
    assert result["sent"] == 1000
    assert (downloads / "payload.bin").exists()


def test_push_failure_reports_last_error(tmp_path, downloads):
    src = _big_file(tmp_path, size=1000)

    async def main():
        async with running_server(tmp_path) as srv:
            await push_file(["192.0.2.1"], srv.port, "tok", "t-5", src)

    with pytest.raises(Exception, match="no reachable route"):
        asyncio.run(main())
