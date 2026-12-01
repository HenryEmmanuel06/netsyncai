"""LAN-direct transfer transport — agent-to-agent over the local network.

When two agents sit behind the same public IP (same office / hotspot), the
cloud coordinates a handshake and the file bytes flow directly between the
two PCs instead of hairpinning through the relay — no internet data used,
and typically 10-50x faster on office Wi-Fi.

Transport: TLS TCP (self-signed, opportunistic encryption against passive
sniffing on the LAN segment). Transfers are authenticated with a single-use
random token the cloud issues to BOTH agents over their existing encrypted
WSS sessions — a random LAN peer cannot push files because it never knows
a valid token, and tokens expire within minutes.

Wire format (sender → receiver):
    {"token","transfer_id","name","size"}\n   — one JSON line, then
    <size raw bytes>                          — no base64, no chunking
Receiver replies one JSON line: {"status","sha256","written"}.
Integrity: both sides hash while streaming; the sender compares its digest
against the receiver's reply — end-to-end verification without a pre-pass.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import ssl
import time
from pathlib import Path

log = logging.getLogger("netsync.lan")

CHUNK = 256 * 1024
HEADER_MAX = 8192
EXPECT_TTL = 180.0          # seconds a registered receive stays valid
CONNECT_TIMEOUT = 4.0       # per-host dial budget before trying the next
PROGRESS_EVERY = 0.4        # seconds between lan.progress reports
LAN_PORT_CANDIDATES = (7891, 7892, 7893, 7894)


class LanError(Exception):
    pass


def primary_ipv4() -> str | None:
    """The LAN IP this machine uses to reach the internet — no traffic is
    actually sent (UDP connect only sets the route lookup)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))   # TEST-NET-1, never answers
            ip = s.getsockname()[0]
        return ip if not ip.startswith("127.") else None
    except OSError:
        return None


def _tls_material(data_dir: Path) -> tuple[Path, Path]:
    """Load or create the agent's self-signed LAN certificate."""
    cert, key = data_dir / "lan-cert.pem", data_dir / "lan-key.pem"
    if cert.exists() and key.exists():
        return cert, key
    try:
        import datetime

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as exc:
        raise LanError("cryptography package unavailable") from exc

    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "netsync-agent-lan")])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(k.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(k, hashes.SHA256())
    )
    key.write_bytes(k.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    try:
        key.chmod(0o600)
    except OSError:
        pass
    log.info("generated self-signed LAN certificate in %s", data_dir)
    return cert, key


def server_ssl_context(data_dir: Path) -> ssl.SSLContext:
    cert, key = _tls_material(data_dir)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    return ctx


def client_ssl_context() -> ssl.SSLContext:
    # opportunistic encryption: we don't verify the peer certificate (it is
    # self-signed and per-machine) — the single-use token inside the stream
    # is what authenticates the transfer. This still defeats passive sniffing
    # on the LAN, which is the realistic threat on office/hotspot Wi-Fi.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def downloads_dir() -> Path:
    d = Path.home() / "Downloads"
    return d if d.is_dir() else Path.home()


class LanServer:
    """Always-on TLS listener that receives pushed files into Downloads."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.port: int | None = None
        self._server: asyncio.AbstractServer | None = None
        # token -> expectation; single-use, expires quickly
        self._pending: dict[str, dict] = {}

    async def start(self, ports: tuple[int, ...] = LAN_PORT_CANDIDATES) -> int | None:
        ctx = server_ssl_context(self.data_dir)
        for port in ports:
            try:
                # explicit IPv4-any: agents dial the listener's IPv4 LAN
                # address, and host="" can bind IPv6-only on some systems —
                # connections to the v4 address would then be refused
                self._server = await asyncio.start_server(
                    self._handle, host="0.0.0.0", port=port, ssl=ctx,
                )
                # port 0 → the OS picks; read back what we actually got
                self.port = self._server.sockets[0].getsockname()[1]
                log.info("LAN transfer listener on port %d", self.port)
                return self.port
            except OSError:
                continue
        log.warning("could not start LAN listener — direct transfers unavailable")
        return None

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        self._server = None

    def expect(self, transfer_id: str, token: str, send=None) -> None:
        """Register a single-use receive token (cloud-issued). `send` is the
        agent's WSS send callable, captured for progress reporting."""
        self.expire()
        self._pending[token] = {"transfer_id": transfer_id, "at": time.time(), "send": send}

    def expire(self) -> None:
        now = time.time()
        for tok in [t for t, e in self._pending.items() if now - e["at"] > EXPECT_TTL]:
            self._pending.pop(tok, None)

    # ── inbound connection ──

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        transfer_id = ""
        state: dict | None = None
        send = None
        tmp: Path | None = None
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=30)
            if len(raw) > HEADER_MAX:
                raise LanError("header too large")
            header = json.loads(raw.decode())
            token = header.get("token", "")
            self.expire()
            state = self._pending.pop(token, None)   # single-use
            if state is None:
                raise LanError("unknown or expired token")
            transfer_id = str(header.get("transfer_id") or state["transfer_id"])
            if transfer_id != state["transfer_id"]:
                raise LanError("transfer id mismatch")
            send = state.get("send")
            name = Path(str(header.get("name") or "download")).name or "download"
            size = int(header.get("size") or 0)

            stage = self.data_dir / "incoming"
            stage.mkdir(exist_ok=True)
            tmp = stage / f"{transfer_id}.part"
            h = hashlib.sha256()
            received = 0
            last_report = 0.0
            with tmp.open("wb") as f:
                # the sender always knows the exact size — for a 0-byte file
                # this loop simply never runs (anything else would deadlock)
                while received < size:
                    chunk = await asyncio.wait_for(reader.read(CHUNK), timeout=120)
                    if not chunk:
                        break
                    h.update(chunk)
                    f.write(chunk)
                    received += len(chunk)
                    now = time.time()
                    if send is not None and now - last_report >= PROGRESS_EVERY:
                        last_report = now
                        await self._progress(send, transfer_id, received, size, name)
            if size and received != size:
                raise LanError(f"truncated: {received}/{size} bytes")
            digest = h.hexdigest()

            # collision-safe final name in the user's Downloads folder
            dest = downloads_dir() / name
            n = 1
            while dest.exists():
                dest = downloads_dir() / f"{Path(name).stem} ({n}){Path(name).suffix}"
                n += 1
            tmp.replace(dest)
            tmp = None
            writer.write((json.dumps({
                "status": "ok", "sha256": digest, "written": str(dest),
            }) + "\n").encode())
            await writer.drain()
            if send is not None:
                await self._progress(send, transfer_id, received, size, name, done=True)
            log.info("lan receive complete: %s (%d bytes) -> %s", name, received, dest)
        except Exception as exc:
            log.warning("lan receive from %s failed: %s", peer, exc)
            if tmp is not None:
                tmp.unlink(missing_ok=True)
            if send is not None and transfer_id:
                await self._progress(send, transfer_id, 0, 0, "", error=str(exc))
            try:
                writer.write((json.dumps({"status": "error", "error": str(exc)}) + "\n").encode())
                await writer.drain()
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _progress(self, send, transfer_id: str, received: int, size: int,
                        name: str, done: bool = False, error: str | None = None) -> None:
        """Best-effort progress report over the agent's WSS — the cloud
        relays it to the dashboard. Never let reporting break a transfer."""
        try:
            from protocol import Envelope, MessageType
            payload = {"transfer_id": transfer_id, "received": received,
                       "size": size, "name": name}
            if done:
                payload["done"] = True
            if error:
                payload["error"] = error
            await send(Envelope(type=MessageType.LAN_PROGRESS, payload=payload).model_dump_json())
        except Exception:
            pass


async def push_file(hosts: list[str], port: int, token: str, transfer_id: str,
                    src: Path, send=None) -> dict:
    """Sender side: stream `src` to the receiver listening on host:port.
    Tries each host in turn — a machine can have several interfaces and only
    one may be reachable from the sender's subnet."""
    size = src.stat().st_size
    last_error: Exception | None = None
    for host in hosts:
        try:
            return await _push_one(host, port, token, transfer_id, src, size, send)
        except (OSError, asyncio.TimeoutError, LanError) as exc:
            last_error = exc
            log.info("lan push to %s:%d failed (%s) — trying next", host, port, exc)
    raise LanError(f"no reachable route to receiver: {last_error}")


async def _push_one(host: str, port: int, token: str, transfer_id: str,
                    src: Path, size: int, send) -> dict:
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=client_ssl_context()),
        timeout=CONNECT_TIMEOUT,
    )
    h = hashlib.sha256()
    try:
        header = json.dumps({
            "token": token, "transfer_id": transfer_id,
            "name": src.name, "size": size,
        }) + "\n"
        writer.write(header.encode())
        sent = 0
        last_report = 0.0
        with src.open("rb") as f:
            while chunk := f.read(CHUNK):
                writer.write(chunk)
                h.update(chunk)
                sent += len(chunk)
                now = time.time()
                if send is not None and now - last_report >= PROGRESS_EVERY:
                    last_report = now
                    try:
                        await send(transfer_id, sent, size)
                    except Exception:
                        pass
                # flush+pace: drain raises if the peer vanished mid-stream
                await asyncio.wait_for(writer.drain(), timeout=120)
        # receiver answers once it has verified size + written the file
        raw = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=120)
        reply = json.loads(raw.decode())
        if reply.get("status") != "ok":
            raise LanError(reply.get("error", "receiver rejected the file"))
        if reply.get("sha256") != h.hexdigest():
            raise LanError("sha256 mismatch — LAN transfer corrupted")
        return {"sent": sent, "sha256": h.hexdigest(), "written": reply.get("written", "")}
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
