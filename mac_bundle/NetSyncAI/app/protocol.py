"""NetSync wire protocol â€” shared message schemas.

Vendored by cloud_backend and desktop_agent so both sides serialize
identically. Wire format is versioned via `Envelope.v`.

Phase 1 scope: envelope + presence + command dispatch/result only.
Transfer/sync message types land with their phases.
"""

from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

PROTOCOL_VERSION = 1


class MessageType(str, Enum):
    # agent -> cloud
    AGENT_HELLO = "agent.hello"
    PRESENCE_UPDATE = "presence.update"
    COMMAND_RESULT = "command.result"
    # cloud -> agent
    COMMAND_DISPATCH = "command.dispatch"
    # file transfer (either direction)
    TRANSFER_BEGIN = "transfer.begin"
    TRANSFER_CHUNK = "transfer.chunk"
    TRANSFER_END = "transfer.end"
    TRANSFER_ABORT = "transfer.abort"
    # sync (agent -> cloud -> peer agent)
    SYNC_EVENT = "sync.event"
    SYNC_REQUEST = "sync.request"
    # screen-share consent: backendâ†’agent popup, agentâ†’backend answer
    SCREEN_NOTIFY = "screen.notify"
    SCREEN_RESPOND = "screen.respond"
    # LAN-direct transfer progress (agent -> cloud)
    LAN_PROGRESS = "lan.progress"
    # bidirectional
    ERROR = "error"
    PING = "ping"
    PONG = "pong"


class Envelope(BaseModel):
    v: int = PROTOCOL_VERSION
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: MessageType
    ts: float = Field(default_factory=time.time)
    payload: dict[str, Any] = Field(default_factory=dict)


class DeviceStatus(str, Enum):
    ONLINE = "online"
    BUSY = "busy"
    INVISIBLE = "invisible"
    OFFLINE = "offline"


class AgentHello(BaseModel):
    """First message an agent sends after the WS upgrade."""
    device_id: str
    device_credential: str  # scoped credential issued at pairing time
    agent_version: str
    status: DeviceStatus = DeviceStatus.ONLINE
    lan_address: str | None = None
    lan_port: int | None = None
    machine_id: str | None = None  # stable PC fingerprint â€” reconnects land
                                   # on the same cloud device


class PresenceUpdate(BaseModel):
    device_id: str
    status: DeviceStatus


class CommandDispatch(BaseModel):
    """Coordinator -> agent. `tool` must be one of the fixed tool names."""
    task_id: str
    step_id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class CommandResult(BaseModel):
    """Agent -> coordinator."""
    task_id: str
    step_id: str
    ok: bool
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class ErrorPayload(BaseModel):
    code: str
    message: str
    retryable: bool = False


# â”€â”€ file transfer â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# Chunks flow over the established WSS (relay transport). A later phase adds
# direct LAN P2P behind the same TRANSFER_* contract â€” payload is identical.

class TransferBegin(BaseModel):
    transfer_id: str
    direction: Literal["push", "pull"]   # push = senderâ†’receiver, pull = agentâ†’cloud relay
    name: str
    size: int
    sha256: str
    meta: dict[str, Any] = Field(default_factory=dict)


class TransferChunk(BaseModel):
    transfer_id: str
    seq: int
    data: str   # base64


class TransferEnd(BaseModel):
    transfer_id: str
    seq: int          # total chunks sent
    sha256: str


class TransferAbort(BaseModel):
    transfer_id: str
    reason: str


# â”€â”€ synchronization â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# File content rides the TRANSFER_* envelopes; meta.dest_device tells the
# coordinator to forward chunks to a specific agent instead of a REST queue.

class SyncOpType(str, Enum):
    SNAPSHOT = "snapshot"     # full listing (initial sync)
    CREATE = "create"
    MODIFY = "modify"
    DELETE = "delete"
    RENAME = "rename"
    DIR = "dir"             # ensure a directory exists on the peer
    RMDIR = "rmdir"         # drop a directory only if it is empty


class SyncEvent(BaseModel):
    """Agent -> coordinator -> peer agent."""
    session_id: str
    op_id: str                      # uuid â€” dedupe + loop prevention
    op: SyncOpType
    rel_path: str                   # relative to the sync root
    sha256: str | None = None
    size: int = 0
    mtime: float = 0.0
    from_device: str
    # op-specific extras
    entries: list[dict[str, Any]] = Field(default_factory=list)  # SNAPSHOT
    dirs: list[str] = Field(default_factory=list)                # SNAPSHOT folders
    old_rel_path: str | None = None                              # RENAME


class SyncRequest(BaseModel):
    """Peer asks the origin device to stream a file for an op.

    Routed by the coordinator to `origin_device` (which streams chunks
    back with meta.dest_device = `to_device` = the requester)."""
    session_id: str
    op_id: str
    rel_path: str
    transfer_id: str
    origin_device: str              # holds the file; receives this request
    to_device: str                  # requester; receives the chunks


# permission bits â€” mirrors supabase migration comment
PERM_BROWSE = 1
PERM_DOWNLOAD = 2
PERM_UPLOAD = 4
PERM_RENAME = 8
PERM_EDIT = 16
PERM_MOVE = 32
PERM_DELETE = 64
PERM_CREATE_FOLDER = 128
PERM_START_SYNC = 256
PERM_MANAGE_SYNC = 512
PERM_MANAGE_SHARING = 1024


# Predefined AI/manual tool names â€” the ONLY operations the task engine may
# emit. Agents must reject anything not in this set.
TOOL_NAMES: frozenset[str] = frozenset({
    "search_files", "browse_folder", "download_file", "send_file",
    "rename_file", "move_file", "copy_file", "delete_file", "create_folder",
    "convert_document", "compress_image", "open_file",
    "start_sync", "pause_sync", "resume_sync",
    "stop_sync", "get_device_status", "get_transfer_status",
    "screenshot", "screen_input",  # live view + remote control — consent-gated at the REST layer
    "lan_push", "lan_receive",
    # device-owner folder management (never exposed to the AI planner)
    "list_local_dirs", "list_folders", "add_folder", "remove_folder",
    "set_folder_access", "reindex_folder",
})

OWNER_ONLY_TOOLS: frozenset[str] = frozenset({
    "list_local_dirs", "list_folders", "add_folder", "remove_folder",
    "set_folder_access", "reindex_folder",
})

ToolName = Literal[
    "search_files", "browse_folder", "download_file", "send_file",
    "rename_file", "move_file", "copy_file", "delete_file", "create_folder",
    "convert_document", "start_sync", "pause_sync", "resume_sync",
    "stop_sync", "get_device_status", "get_transfer_status",
    "lan_push", "lan_receive", "list_local_dirs", "list_folders", "add_folder", "remove_folder",
    "set_folder_access", "reindex_folder",
]
