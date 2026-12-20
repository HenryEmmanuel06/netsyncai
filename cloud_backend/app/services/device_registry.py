"""Device registry — storage-agnostic service layer.

Two backends:
- InMemoryDeviceStore: dev/tests, no external services.
- SupabaseDeviceStore (services/supabase_store.py): PostgREST, production.

Swap via the `device_store` setting.
"""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Protocol

from app.schemas.devices import DeviceRegisterRequest, DeviceResponse


class DeviceNotFound(Exception):
    pass


class GrantError(Exception):
    """Sharing/access-request violation — maps to 409/403 at the API layer."""


class PairingError(Exception):
    """Invalid, expired, or already-consumed pairing code."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_pairing_code() -> str:
    """8 chars from an unambiguous alphabet (no 0/O, 1/I/L)."""
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def new_device_credential() -> str:
    return secrets.token_urlsafe(32)


class DeviceStore(Protocol):
    # ── registry (owner-scoped) ──
    async def list_devices(self, owner_id: str) -> list[DeviceResponse]: ...
    async def get_device(self, owner_id: str, device_id: str) -> DeviceResponse: ...
    async def register(self, owner_id: str, req: DeviceRegisterRequest) -> DeviceResponse: ...
    async def set_status(self, owner_id: str, device_id: str, status: str) -> DeviceResponse: ...
    async def revoke(self, owner_id: str, device_id: str) -> DeviceResponse: ...

    # ── internal (not owner-scoped; used by pairing + agent WS) ──
    async def get_device_by_id(self, device_id: str) -> DeviceResponse: ...
    async def create_pairing(
        self, owner_id: str, device_name: str, ttl_seconds: int
    ) -> tuple[str, datetime]: ...
    async def redeem_pairing(
        self, code: str, agent_version: str | None,
        machine_id: str | None = None,
    ) -> tuple[DeviceResponse, str, str | None]: ...
    async def verify_device_credential(self, device_id: str, credential: str) -> bool: ...
    async def agent_connected(
        self, device_id: str, status: str, agent_version: str | None,
        lan_address: str | None, lan_port: int | None,
        machine_id: str | None = None,
    ) -> None: ...
    async def agent_disconnected(self, device_id: str) -> None: ...
    async def reset_presence(self) -> int:
        """Mark every device offline — called once at startup: this process
        owns every socket, so a boot proves all previous connections died
        (a hard restart would otherwise leave devices stuck "online")."""
        ...

    # ── sync sessions ──
    async def create_sync(
        self, owner_id: str, a_device_id: str, a_path: str,
        b_device_id: str | None, b_path: str | None, mode: str,
        state: str = "active", pending_user_id: str | None = None,
    ) -> dict: ...
    async def list_sync(self, owner_id: str) -> list[dict]: ...
    async def set_sync_state(self, owner_id: str, session_id: str, state: str) -> dict: ...
    async def add_sync_participant(
        self, session_id: str, device_id: str, root_path: str
    ) -> dict:
        """Join the accepting user's side to a pending request session."""
        ...
    async def get_sync_participants(self, session_id: str) -> list[dict]: ...
    async def get_active_syncs_for_device(self, device_id: str) -> list[dict]: ...

    # ── sharing & permissions ──
    async def create_shared_folder(
        self, owner_id: str, device_id: str, label: str, root_path: str
    ) -> dict: ...
    async def list_shares_owned(self, owner_id: str) -> list[dict]: ...
    async def list_shares_granted(self, user_id: str) -> list[dict]: ...
    async def add_grant(
        self, folder_id: str, subject_user_id: str, permissions: int, granted_by: str
    ) -> dict: ...
    async def revoke_grant(self, folder_id: str, grant_id: str, owner_id: str) -> None: ...
    async def list_grants(self, folder_id: str) -> list[dict]: ...
    async def delete_share(self, owner_id: str, folder_id: str) -> None: ...
    async def delete_shares_for_root(
        self, owner_id: str, device_id: str, root_path: str
    ) -> int:
        """Delete every share record on device+path (grants go with them) —
        called when the owner removes the folder on the agent. Returns the
        number of shares removed."""
        ...
    async def effective_permissions(
        self, user_id: str, device_id: str, path: str
    ) -> int:
        """Bitmask of all grant permissions for user on shared folders of
        device_id whose root_path prefixes `path`. 0 = no access."""
        ...
    async def granted_roots(self, user_id: str, device_id: str) -> list[dict]:
        """[{root_path, permissions}] a non-owner user holds on this device."""
        ...
    async def get_share(self, folder_id: str) -> dict | None: ...
    async def resolve_user(self, subject: str) -> str | None:
        """email/handle/uuid -> user_id (supabase impl resolves; memory
        impl accepts uuid strings)."""
        ...

    # ── pairing preview + activity ──
    async def preview_pairing(self, code: str) -> dict:
        """{device_name, owner_email, expires_at} without consuming the
        code. Raises PairingError when invalid/used/expired."""
        ...
    async def record_activity(
        self, actor_id: str | None, action: str, *, device_id: str | None = None,
        target: str | None = None, metadata: dict | None = None,
    ) -> None: ...
    async def list_activity(self, actor_id: str, limit: int = 50) -> list[dict]: ...

    # ── file tags + profile preferences ──
    async def add_tag(
        self, user_id: str, device_id: str, path: str, tag: str
    ) -> dict: ...
    async def remove_tag(
        self, user_id: str, device_id: str, path: str, tag: str
    ) -> None: ...
    async def list_tags(self, user_id: str, device_id: str) -> dict[str, list[str]]:
        """{path: [tag, ...]} — the caller maps them onto browsed entries."""
        ...
    async def get_preferences(self, user_id: str) -> dict: ...
    async def set_preferences(self, user_id: str, prefs: dict) -> dict: ...
    async def ensure_profile(self, user_id: str, email: str) -> None: ...

    # ── shared clipboard (history list per user) ────────────────────────
    async def list_clipboard(self, user_id: str) -> list[dict]: ...
    async def create_clipboard_item(self, user_id: str, content: str) -> dict: ...
    async def update_clipboard_item(
        self, user_id: str, item_id: str, fields: dict) -> dict | None: ...
    async def delete_clipboard_item(self, user_id: str, item_id: str) -> bool: ...

    # ── clipboard sharing (viewer / editor grants) ──────────────────────
    async def get_clipboard_share(
        self, owner_id: str, subject_id: str) -> dict | None: ...
    async def list_clipboard_shares_to(self, user_id: str) -> list[dict]:
        """Clipboards shared WITH this user — owner info attached."""
        ...
    async def list_clipboard_shares_for(self, owner_id: str) -> list[dict]:
        """Grants this user has made — subject email attached."""
        ...
    async def upsert_clipboard_share(
        self, owner_id: str, subject_id: str, access: str) -> dict: ...
    async def update_clipboard_share(
        self, owner_id: str, share_id: str, access: str) -> dict | None: ...
    async def delete_clipboard_share(
        self, owner_id: str, share_id: str) -> bool: ...

    # ── AI assistant conversation history ───────────────────────────────
    async def list_ai_chats(self, user_id: str) -> list[dict]: ...
    async def put_ai_chats(self, user_id: str, convs: list[dict]) -> int:
        """Replace the user's saved conversations wholesale — returns
        the count stored. Chats not in `convs` are deleted."""
        ...

    # ── admin ───────────────────────────────────────────────────────────
    async def is_admin(self, email: str) -> bool: ...
    async def admin_overview(self) -> dict:
        """Site-wide counters + recent activity for the admin dashboard."""
        ...
    async def admin_users(self) -> list[dict]:
        """Every profile with device counts."""
        ...
    async def admin_devices(self) -> list[dict]:
        """Every device with owner email attached."""
        ...
    async def admin_activity(self, limit: int = 100) -> list[dict]:
        """Recent platform activity with actor email attached."""
        ...

    # ── offline send queue ──────────────────────────────────────────────
    async def queue_pending_send(
        self, owner_id: str, src_device_id: str, dst_device_id: str,
        src_path: str, name: str, dst_path: str | None = None
    ) -> dict: ...
    async def list_pending_sends(self, owner_id: str) -> list[dict]: ...
    async def pending_sends_touching(self, device_id: str) -> list[dict]:
        """Queued rows where this device is the source or the receiver —
        called when an agent connects so the queue can drain."""
        ...
    async def set_pending_send_transfer(self, send_id: str, transfer_id: str) -> None: ...
    async def finish_pending_send(
        self, send_id: str, ok: bool, error: str | None = None
    ) -> None: ...
    async def delete_pending_send(self, owner_id: str, send_id: str) -> bool: ...

    # ── public share links ──────────────────────────────────────────────
    async def create_share_link(
        self, owner_id: str, device_id: str, path: str,
        expires_at, password_hash: str | None, one_time: bool = False
    ) -> dict: ...
    async def get_share_link(self, link_id: str) -> dict | None: ...
    async def list_share_links(self, owner_id: str) -> list[dict]: ...
    async def bump_share_link_downloads(self, link_id: str) -> None: ...
    async def delete_share_link(self, owner_id: str, link_id: str) -> bool: ...

    # ── scheduled AI automations ────────────────────────────────────────
    async def create_schedule(
        self, owner_id: str, prompt: str, plan: list[dict],
        interval_minutes: int, next_run_at
    ) -> dict: ...
    async def list_schedules(self, owner_id: str) -> list[dict]: ...
    async def due_schedules(self) -> list[dict]:
        """Enabled rows past their next_run_at — spans ALL users (the
        background scheduler runs them)."""
        ...
    async def update_schedule_after_run(
        self, schedule_id: str, next_run_at, last_result: str
    ) -> None: ...
    async def set_schedule_enabled(
        self, owner_id: str, schedule_id: str, enabled: bool) -> bool: ...
    async def delete_schedule(self, owner_id: str, schedule_id: str) -> bool: ...

    # ── transfer history (persistent record of every orchestrated move) ──
    async def record_transfer(
        self, transfer_id: str, owner_id: str, name: str, *,
        src_device_id: str | None = None, dst_device_id: str | None = None,
        dst_name: str | None = None, mode: str = "relay", status: str = "active",
        dst_owner_id: str | None = None, src_name: str | None = None
    ) -> dict: ...
    async def update_transfer(
        self, transfer_id: str, *, status: str | None = None,
        received: int | None = None, size: int | None = None,
        error: str | None = None
    ) -> None: ...
    async def list_transfer_history(
        self, owner_id: str, limit: int = 100) -> list[dict]: ...
    async def fail_stale_transfers(
        self, older_than_s: float, exclude: set[str]) -> int:
        """Transfers whose live session died (backend restart, dropped
        relay) sit in 'starting' forever — mark them failed. Skips ids
        still live in the in-memory tracker."""
        ...
    async def clear_transfer_history(self, owner_id: str) -> int: ...

    # ── screen-share consent sessions ────────────────────────────────────
    async def request_screen_session(
        self, viewer_id: str, viewer_email: str | None,
        owner_id: str, device_id: str, device_name: str,
        kind: str = "request") -> dict: ...
    async def get_screen_session(self, session_id: str) -> dict | None: ...
    async def list_screen_sessions(self, user_id: str) -> list[dict]: ...
    async def respond_screen_session(
        self, user_id: str, session_id: str, approve: bool,
        ttl_s: float) -> bool: ...
    async def end_screen_session(
        self, session_id: str, by_owner: bool) -> bool: ...
    async def request_control(
        self, viewer_id: str, session_id: str) -> dict | None:
        """Viewer asks for remote control — marks control pending."""
        ...
    async def respond_control(
        self, owner_id: str, session_id: str, approve: bool) -> dict | None:
        """Owner answers the control ask — granted or denied."""
        ...
    async def active_screen_session(
        self, viewer_id: str, device_id: str,
        session_id: str | None = None) -> dict | None: ...
    async def expire_screen_sessions(self, pending_ttl: float = 300) -> int: ...

    # ── access requests + user blocking ───────────────────────────────────
    async def request_access(self, requester_id: str, folder_id: str, role: str) -> dict: ...
    async def list_access_requests(self, user_id: str, direction: str) -> list[dict]: ...
    async def resolve_access_request(
        self, owner_id: str, request_id: str, approve: bool, permissions: int
    ) -> dict: ...
    async def block_user(self, blocker_id: str, subject_id: str) -> None: ...
    async def unblock_user(self, blocker_id: str, subject_id: str) -> None: ...
    async def list_blocked(self, blocker_id: str) -> list[dict]: ...


def _sched_due(next_run_at, now: float) -> bool:
    """ISO string / datetime / epoch — did the schedule come due?"""
    if isinstance(next_run_at, str):
        try:
            next_run_at = datetime.fromisoformat(next_run_at)
        except ValueError:
            return False
    if isinstance(next_run_at, datetime):
        if next_run_at.tzinfo is None:
            next_run_at = next_run_at.replace(tzinfo=timezone.utc)
        return next_run_at.timestamp() <= now
    if isinstance(next_run_at, (int, float)):
        return next_run_at <= now
    return False


class InMemoryDeviceStore:
    """Deterministic store for unit tests and local dev."""

    def __init__(self) -> None:
        self._devices: dict[str, dict] = {}
        self._pairing: dict[str, dict] = {}   # code_hash -> record
        self._sessions: dict[str, dict] = {}  # device_id -> session
        self._emails: dict[str, str] = {}     # user_id -> email (display)

    # ── registry ──

    async def list_devices(self, owner_id: str) -> list[DeviceResponse]:
        return [
            DeviceResponse(**d)
            for d in self._devices.values()
            if d["owner_id"] == owner_id
        ]

    async def get_device(self, owner_id: str, device_id: str) -> DeviceResponse:
        d = self._devices.get(device_id)
        if not d or d["owner_id"] != owner_id:
            raise DeviceNotFound(device_id)
        return DeviceResponse(**d)

    async def get_device_by_id(self, device_id: str) -> DeviceResponse:
        d = self._devices.get(device_id)
        if not d:
            raise DeviceNotFound(device_id)
        return DeviceResponse(**d)

    async def register(self, owner_id: str, req: DeviceRegisterRequest) -> DeviceResponse:
        device_id = str(uuid.uuid4())
        self._devices[device_id] = {
            "id": device_id,
            "owner_id": owner_id,
            "name": req.name,
            "platform": req.platform,
            "agent_version": req.agent_version,
            "status": "offline",
            "last_seen_at": None,
            "revoked_at": None,
            "created_at": _now(),
            "credential_hash": None,
        }
        return DeviceResponse(**self._devices[device_id])

    async def set_status(self, owner_id: str, device_id: str, status: str) -> DeviceResponse:
        await self.get_device(owner_id, device_id)
        d = self._devices[device_id]
        d["status"] = status
        if status != "offline":
            d["last_seen_at"] = _now()
        return DeviceResponse(**d)

    async def revoke(self, owner_id: str, device_id: str) -> DeviceResponse:
        await self.get_device(owner_id, device_id)
        d = self._devices[device_id]
        d["revoked_at"] = _now()
        d["status"] = "offline"
        # a removed device takes its shares with it — collaborators must not
        # keep seeing folders they can never reach again
        for fid in [s["id"] for s in getattr(self, "_shares", {}).values()
                    if s["device_id"] == device_id]:
            del self._shares[fid]
            for gid in [g["id"] for g in self._grants.values()
                        if g["folder_id"] == fid]:
                del self._grants[gid]
            for rid in [r["id"] for r in getattr(self, "_access_requests", {}).values()
                        if r["folder_id"] == fid]:
                del self._access_requests[rid]
        return DeviceResponse(**d)

    # ── pairing ──

    async def create_pairing(
        self, owner_id: str, device_name: str, ttl_seconds: int,
        owner_email: str | None = None,
    ) -> tuple[str, datetime]:
        code = new_pairing_code()
        expires = _now() + timedelta(seconds=ttl_seconds)
        self._pairing[_hash_secret(code)] = {
            "owner_id": owner_id,
            "owner_email": owner_email,
            "device_name": device_name,
            "expires_at": expires,
            "used": False,
        }
        return code, expires

    def _valid_pairing(self, code: str) -> dict:
        record = self._pairing.get(_hash_secret(code.strip().upper()))
        if not record:
            raise PairingError("invalid pairing code")
        if record["used"]:
            raise PairingError("pairing code already used")
        if record["expires_at"] <= _now():
            raise PairingError("pairing code expired")
        return record

    async def preview_pairing(self, code: str) -> dict:
        r = self._valid_pairing(code)
        return {"device_name": r["device_name"], "owner_email": r.get("owner_email"),
                "expires_at": r["expires_at"]}

    async def record_activity(
        self, actor_id: str | None, action: str, *, device_id: str | None = None,
        target: str | None = None, metadata: dict | None = None,
    ) -> None:
        if not hasattr(self, "_activity"):
            self._activity = []
        self._activity.append({
            "id": len(self._activity) + 1, "actor_id": actor_id,
            "device_id": device_id, "action": action, "target": target,
            "metadata": metadata or {}, "created_at": _now(),
        })
        del self._activity[:-1000]  # bounded in dev

    async def list_activity(self, actor_id: str, limit: int = 50) -> list[dict]:
        rows = [a for a in getattr(self, "_activity", []) if a["actor_id"] == actor_id]
        return list(reversed(rows))[:limit]

    # ── web devices + staged sends (phone↔phone, no agent) ──
    async def register_web_device(
        self, owner_id: str, client_id: str, name: str, platform: str
    ) -> DeviceResponse: ...
    async def create_web_send(
        self, from_user: str, to_user: str, to_device_id: str | None,
        name: str, size: int, sha256: str, expires_at,
    ) -> dict: ...
    async def list_web_sends(self, user_id: str) -> list[dict]: ...
    async def get_web_send(self, send_id: str) -> dict | None: ...
    async def update_web_send(self, send_id: str, **fields) -> dict | None: ...
    async def delete_web_send(self, send_id: str) -> bool: ...
    async def expire_web_sends(self) -> list[str]:
        """Mark waiting sends past expires_at as 'expired' — returns their
        ids so the caller can drop the staged files."""
        ...
    async def web_contacts(self, user_id: str) -> list[dict]:
        """Share-counterpart users — [{user_id, email, devices:[…web…]}]."""
        ...
    async def get_email(self, user_id: str) -> str | None: ...

    # ── file tags + preferences ──

    async def add_tag(
        self, user_id: str, device_id: str, path: str, tag: str
    ) -> dict:
        if not hasattr(self, "_tags"):
            self._tags = {}
        self._tags.setdefault((user_id, device_id, path), set()).add(tag)
        return {"path": path, "tag": tag}

    async def remove_tag(
        self, user_id: str, device_id: str, path: str, tag: str
    ) -> None:
        tags = getattr(self, "_tags", {}).get((user_id, device_id, path))
        if tags:
            tags.discard(tag)

    async def list_tags(self, user_id: str, device_id: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for (uid, did, path), tags in getattr(self, "_tags", {}).items():
            if uid == user_id and did == device_id and tags:
                out[path] = sorted(tags)
        return out

    _DEFAULT_PREFS = {"display_name": "", "discoverable": True,
                      "hide_presence": False, "theme": "dark",
                      "files_view": "list", "files_sort": "name-asc"}

    async def get_preferences(self, user_id: str) -> dict:
        if not hasattr(self, "_prefs"):
            self._prefs = {}
        return self._prefs.get(user_id, self._DEFAULT_PREFS)

    async def set_preferences(self, user_id: str, prefs: dict) -> dict:
        if not hasattr(self, "_prefs"):
            self._prefs = {}
        cur = self._prefs.get(user_id, dict(self._DEFAULT_PREFS))
        cur.update({k: v for k, v in prefs.items() if k in self._DEFAULT_PREFS})
        self._prefs[user_id] = cur
        return cur

    async def ensure_profile(self, user_id: str, email: str) -> None:
        self._emails[user_id] = email

    def _clip(self) -> dict:
        if not hasattr(self, "_clipboard"):
            self._clipboard = {}
        return self._clipboard

    async def list_clipboard(self, user_id: str) -> list[dict]:
        items = [dict(x) for x in self._clip().values()
                 if x["user_id"] == user_id]
        # pinned first, then newest-edit first
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        items.sort(key=lambda x: not x["pinned"])
        return items

    async def create_clipboard_item(self, user_id: str, content: str) -> dict:
        row = {"id": str(uuid.uuid4()), "user_id": user_id,
               "content": content, "pinned": False,
               "created_at": _now(), "updated_at": _now()}
        self._clip()[row["id"]] = row
        return dict(row)

    async def update_clipboard_item(
        self, user_id: str, item_id: str, fields: dict) -> dict | None:
        row = self._clip().get(item_id)
        if not row or row["user_id"] != user_id:
            return None
        for k in ("content", "pinned"):
            if k in fields:
                row[k] = fields[k]
        row["updated_at"] = _now()
        return dict(row)

    async def delete_clipboard_item(self, user_id: str, item_id: str) -> bool:
        row = self._clip().get(item_id)
        if not row or row["user_id"] != user_id:
            return False
        del self._clip()[item_id]
        return True

    def _clipshares(self) -> dict:
        if not hasattr(self, "_clipshare_rows"):
            self._clipshare_rows = {}
        return self._clipshare_rows

    async def get_clipboard_share(
        self, owner_id: str, subject_id: str) -> dict | None:
        return self._clipshares().get((owner_id, subject_id))

    async def list_clipboard_shares_to(self, user_id: str) -> list[dict]:
        return [
            {**s, "email": self._emails.get(s["owner_id"])}
            for s in self._clipshares().values()
            if s["subject_user_id"] == user_id
        ]

    async def list_clipboard_shares_for(self, owner_id: str) -> list[dict]:
        return [
            {**s, "email": self._emails.get(s["subject_user_id"])}
            for s in self._clipshares().values()
            if s["owner_id"] == owner_id
        ]

    async def upsert_clipboard_share(
        self, owner_id: str, subject_id: str, access: str) -> dict:
        row = self._clipshares().get((owner_id, subject_id))
        if row:
            row["access"] = access
        else:
            row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
                   "subject_user_id": subject_id, "access": access,
                   "created_at": _now()}
            self._clipshares()[(owner_id, subject_id)] = row
        return dict(row)

    async def update_clipboard_share(
        self, owner_id: str, share_id: str, access: str) -> dict | None:
        for k, row in self._clipshares().items():
            if row["id"] == share_id and row["owner_id"] == owner_id:
                row["access"] = access
                return dict(row)
        return None

    async def delete_clipboard_share(
        self, owner_id: str, share_id: str) -> bool:
        for k, row in list(self._clipshares().items()):
            if row["id"] == share_id and row["owner_id"] == owner_id:
                del self._clipshares()[k]
                return True
        return False

    async def list_ai_chats(self, user_id: str) -> list[dict]:
        return [dict(c) for c in
                getattr(self, "_ai_chats", {}).get(user_id, [])]

    async def put_ai_chats(self, user_id: str, convs: list[dict]) -> int:
        if not hasattr(self, "_ai_chats"):
            self._ai_chats = {}
        self._ai_chats[user_id] = [dict(c) for c in convs]
        return len(convs)

    async def is_admin(self, email: str) -> bool:
        return email in getattr(self, "_admins", set())

    async def admin_overview(self) -> dict:
        devs = list(self._devices.values())
        online = [d for d in devs
                  if (d.get("status") or "").lower() in ("online", "connected")]
        return {
            "users": len(self._emails),
            "devices": len(devs),
            "devices_online": len(online),
            "users_online": len({d.get("owner_id") for d in online}),
            "shared_folders": len(getattr(self, "_shares", {})),
            "access_grants": len(getattr(self, "_grants", {})),
            "sync_sessions": len(getattr(self, "_sync", {})),
            "clipboard_items": len(getattr(self, "_clipboard", {})),
            "ai_chats": sum(len(v) for v in
                            getattr(self, "_ai_chats", {}).values()),
            "activity": getattr(self, "_activity", [])[:30],
        }

    async def admin_users(self) -> list[dict]:
        out = []
        for uid, email in self._emails.items():
            devs = [d for d in self._devices.values()
                    if d.get("owner_id") == uid]
            out.append({
                "id": uid, "email": email,
                "display_name": (getattr(self, "_prefs", {}).get(uid) or {})
                                .get("display_name", ""),
                "devices": len(devs),
                "devices_online": sum(
                    1 for d in devs
                    if (d.get("status") or "").lower() in
                       ("online", "connected")),
            })
        return out

    async def admin_devices(self) -> list[dict]:
        return [{**d, "owner_email": self._emails.get(d.get("owner_id"))}
                for d in self._devices.values()]

    async def admin_activity(self, limit: int = 100) -> list[dict]:
        return [{**a, "actor_email": self._emails.get(a.get("actor_id"))}
                for a in getattr(self, "_activity", [])[:limit]]

    async def redeem_pairing(
        self, code: str, agent_version: str | None,
        machine_id: str | None = None,
    ) -> tuple[DeviceResponse, str, str | None]:
        record = self._valid_pairing(code)
        record["used"] = True

        credential = new_device_credential()
        owner_email = record.get("owner_email")
        if machine_id:
            # same physical PC re-pairing — resume its device record: rotate
            # the credential, apply the (possibly renamed) device name, and
            # keep the device_id so shares/sessions pick up where they left
            for d in self._devices.values():
                if (d.get("machine_id") == machine_id
                        and d["owner_id"] == record["owner_id"]
                        and not d.get("revoked_at")):
                    d["credential_hash"] = _hash_secret(credential)
                    d["name"] = record["device_name"]
                    d["agent_version"] = agent_version
                    return DeviceResponse(**d), credential, owner_email
        else:
            # no fingerprint (older agent): a same-name re-pair is almost
            # certainly the same PC reconnecting — resume its record rather
            # than minting a duplicate
            for d in self._devices.values():
                if (d["name"] == record["device_name"]
                        and d["owner_id"] == record["owner_id"]
                        and not d.get("revoked_at")):
                    d["credential_hash"] = _hash_secret(credential)
                    d["agent_version"] = agent_version
                    return DeviceResponse(**d), credential, owner_email

        # devices.name is unique per owner — a genuinely different PC that
        # picked a taken name gets a suffix instead of a 500
        name = record["device_name"]
        taken = {d["name"] for d in self._devices.values()
                 if d["owner_id"] == record["owner_id"] and not d.get("revoked_at")}
        i = 2
        while name in taken:
            name = f"{record['device_name']} ({i})"
            i += 1
        device_id = str(uuid.uuid4())
        self._devices[device_id] = {
            "id": device_id,
            "owner_id": record["owner_id"],
            "name": name,
            "platform": "windows",
            "agent_version": agent_version,
            "machine_id": machine_id,
            "status": "offline",
            "last_seen_at": None,
            "revoked_at": None,
            "created_at": _now(),
            "credential_hash": _hash_secret(credential),
        }
        return DeviceResponse(**self._devices[device_id]), credential, owner_email

    async def verify_device_credential(self, device_id: str, credential: str) -> bool:
        d = self._devices.get(device_id)
        if not d or not d.get("credential_hash"):
            return False
        return secrets.compare_digest(d["credential_hash"], _hash_secret(credential))

    # ── agent sessions ──

    async def agent_connected(
        self, device_id: str, status: str, agent_version: str | None,
        lan_address: str | None, lan_port: int | None,
        machine_id: str | None = None,
    ) -> None:
        d = self._devices[device_id]
        d["status"] = status
        d["last_seen_at"] = _now()
        if agent_version:
            d["agent_version"] = agent_version
        if machine_id and not d.get("machine_id"):
            d["machine_id"] = machine_id  # backfill for pre-fingerprint devices
        self._sessions[device_id] = {
            "connected_at": _now(),
            "last_heartbeat_at": _now(),
            "agent_version": agent_version,
            "lan_address": lan_address,
            "lan_port": lan_port,
        }

    async def agent_disconnected(self, device_id: str) -> None:
        self._sessions.pop(device_id, None)
        if device_id in self._devices:
            self._devices[device_id]["status"] = "offline"

    async def reset_presence(self) -> int:
        n = 0
        for d in self._devices.values():
            # web devices have no agent socket — a restart can't drop them
            if d.get("platform") == "web":
                continue
            if d["status"] != "offline":
                d["status"] = "offline"
                n += 1
        return n

    # ── sync sessions ──

    async def create_sync(
        self, owner_id: str, a_device_id: str, a_path: str,
        b_device_id: str | None, b_path: str | None, mode: str,
        state: str = "active", pending_user_id: str | None = None,
    ) -> dict:
        session_id = str(uuid.uuid4())
        participants = [{"device_id": a_device_id, "root": a_path}]
        if b_device_id is not None:
            participants.append({"device_id": b_device_id, "root": b_path})
        session = {
            "id": session_id,
            "name": " ↔ ".join(p["root"] for p in participants),
            "mode": mode,
            "state": state,
            "created_by": owner_id,
            "created_at": _now(),
            "pending_user_id": pending_user_id,
            "participants": participants,
        }
        if not hasattr(self, "_sync"):
            self._sync = {}
        self._sync[session_id] = session
        return {k: v for k, v in session.items()}

    def _name_participants(self, s: dict) -> dict:
        for p in s["participants"]:
            p["device_name"] = self._devices.get(p["device_id"], {}).get("name", "")
        return s

    async def get_sync(self, session_id: str) -> dict:
        s = getattr(self, "_sync", {}).get(session_id)
        if not s:
            raise DeviceNotFound(session_id)
        return self._name_participants(s)

    async def list_sync(self, owner_id: str) -> list[dict]:
        # sessions I created, that involve one of my devices, or that were
        # addressed to me and are waiting for my acceptance
        mine = {d["id"] for d in self._devices.values() if d["owner_id"] == owner_id}
        return [
            self._name_participants(s)
            for s in getattr(self, "_sync", {}).values()
            if s["created_by"] == owner_id
            or s.get("pending_user_id") == owner_id
            or any(p["device_id"] in mine for p in s["participants"])
        ]

    async def set_sync_state(self, actor_id: str, session_id: str, state: str) -> dict:
        s = getattr(self, "_sync", {}).get(session_id)
        if not s:
            raise DeviceNotFound(session_id)
        if s["created_by"] != actor_id and s.get("pending_user_id") != actor_id and not any(
            self._devices.get(p["device_id"], {}).get("owner_id") == actor_id
            for p in s["participants"]
        ):
            raise DeviceNotFound(session_id)  # can't even see the session
        s["state"] = state
        return s

    async def add_sync_participant(
        self, session_id: str, device_id: str, root_path: str
    ) -> dict:
        s = getattr(self, "_sync", {}).get(session_id)
        if not s:
            raise DeviceNotFound(session_id)
        if all(p["device_id"] != device_id for p in s["participants"]):
            s["participants"].append({"device_id": device_id, "root": root_path})
        s["pending_user_id"] = None
        s["name"] = " ↔ ".join(p["root"] for p in s["participants"])
        return s

    async def get_sync_participants(self, session_id: str) -> list[dict]:
        s = getattr(self, "_sync", {}).get(session_id)
        return s["participants"] if s else []

    async def get_active_syncs_for_device(self, device_id: str) -> list[dict]:
        """Active sessions this device participates in — used to re-issue
        start_sync after an agent reconnects."""
        out = []
        for s in getattr(self, "_sync", {}).values():
            if s["state"] != "active":
                continue
            for p in s["participants"]:
                if p["device_id"] == device_id:
                    peer = next(
                        q["device_id"] for q in s["participants"]
                        if q["device_id"] != device_id
                    )
                    out.append({
                        "session_id": s["id"], "root": p["root"],
                        "peer_device_id": peer, "mode": s["mode"],
                    })
        return out

    # ── sharing & permissions ──

    async def create_shared_folder(
        self, owner_id: str, device_id: str, label: str, root_path: str
    ) -> dict:
        if not hasattr(self, "_shares"):
            self._shares = {}
            self._grants = {}
        share = {
            "id": str(uuid.uuid4()),
            "owner_id": owner_id,
            "device_id": device_id,
            "device_name": self._devices.get(device_id, {}).get("name", ""),
            "label": label or root_path,
            "root_path": root_path,
            "created_at": _now(),
        }
        self._shares[share["id"]] = share
        return share

    async def list_shares_owned(self, owner_id: str) -> list[dict]:
        return [
            s for s in getattr(self, "_shares", {}).values()
            if s["owner_id"] == owner_id
            # revoked/missing devices take their shares with them
            and not getattr(self, "_devices", {}).get(s["device_id"], {}).get("revoked_at")
            and s["device_id"] in getattr(self, "_devices", {})
        ]

    async def list_shares_granted(self, user_id: str) -> list[dict]:
        out = []
        for g in getattr(self, "_grants", {}).values():
            if g["subject_user_id"] != user_id:
                continue
            share = getattr(self, "_shares", {}).get(g["folder_id"])
            dev = self._devices.get(share["device_id"], {}) if share else {}
            if (share and not dev.get("revoked_at")
                    and not self._is_blocked(share["owner_id"], user_id)):
                out.append({**share, "permissions": g["permissions_granted"],
                            "grant_id": g["id"]})
        return out

    async def add_grant(
        self, folder_id: str, subject_user_id: str, permissions: int, granted_by: str
    ) -> dict:
        share = getattr(self, "_shares", {}).get(folder_id)
        if not share:
            raise DeviceNotFound(folder_id)
        grant = {
            "id": str(uuid.uuid4()),
            "folder_id": folder_id,
            "subject_user_id": subject_user_id,
            "permissions_granted": permissions,
            "granted_by": granted_by,
            "created_at": _now(),
        }
        self._grants[grant["id"]] = grant
        return grant

    async def revoke_grant(self, folder_id: str, grant_id: str, owner_id: str) -> None:
        grant = getattr(self, "_grants", {}).get(grant_id)
        share = getattr(self, "_shares", {}).get(folder_id)
        if not grant or not share or share["owner_id"] != owner_id:
            raise DeviceNotFound(grant_id)
        del self._grants[grant_id]

    async def list_grants(self, folder_id: str) -> list[dict]:
        return [
            {**g, "subject_email": getattr(self, "_emails", {}).get(g["subject_user_id"])}
            for g in getattr(self, "_grants", {}).values()
            if g["folder_id"] == folder_id
        ]

    async def delete_share(self, owner_id: str, folder_id: str) -> None:
        share = getattr(self, "_shares", {}).get(folder_id)
        if not share or share["owner_id"] != owner_id:
            raise DeviceNotFound(folder_id)
        del self._shares[folder_id]
        for gid in [g["id"] for g in self._grants.values() if g["folder_id"] == folder_id]:
            del self._grants[gid]

    async def delete_shares_for_root(
        self, owner_id: str, device_id: str, root_path: str
    ) -> int:
        norm = root_path.replace("/", "\\").lower().rstrip("\\")
        doomed = [
            s["id"] for s in getattr(self, "_shares", {}).values()
            if s["owner_id"] == owner_id and s["device_id"] == device_id
            and s["root_path"].replace("/", "\\").lower().rstrip("\\") == norm
        ]
        for folder_id in doomed:
            await self.delete_share(owner_id, folder_id)
            for rid in [r["id"] for r in getattr(self, "_access_requests", {}).values()
                        if r["folder_id"] == folder_id]:
                del self._access_requests[rid]
        return len(doomed)

    async def effective_permissions(
        self, user_id: str, device_id: str, path: str
    ) -> int:
        bits = 0
        norm = path.replace("/", "\\").lower().rstrip("\\")
        for g in getattr(self, "_grants", {}).values():
            if g["subject_user_id"] != user_id:
                continue
            share = getattr(self, "_shares", {}).get(g["folder_id"])
            if not share or share["device_id"] != device_id:
                continue
            root = share["root_path"].replace("/", "\\").lower().rstrip("\\")
            if norm == root or norm.startswith(root + "\\"):
                bits |= g["permissions_granted"]
            if self._is_blocked(share["owner_id"], user_id):
                bits = 0
        return bits

    def _is_blocked(self, owner_id: str, user_id: str) -> bool:
        return user_id in getattr(self, "_blocked", {}).get(owner_id, set())

    async def granted_roots(self, user_id: str, device_id: str) -> list[dict]:
        """[{root_path, permissions}] the user has on this device."""
        out = []
        for g in getattr(self, "_grants", {}).values():
            if g["subject_user_id"] != user_id:
                continue
            share = getattr(self, "_shares", {}).get(g["folder_id"])
            if (share and share["device_id"] == device_id
                    and not self._is_blocked(share["owner_id"], user_id)):
                out.append({"root_path": share["root_path"],
                            "permissions": g["permissions_granted"]})
        return out

    async def get_share(self, folder_id: str) -> dict | None:
        return getattr(self, "_shares", {}).get(folder_id)

    async def resolve_user(self, subject: str) -> str | None:
        try:
            return str(uuid.UUID(subject))
        except ValueError:
            pass
        for uid, email in self._emails.items():
            if email.lower() == subject.lower():
                return uid
        return None

    # ── access requests + blocking ────────────────────────────────────────

    async def request_access(self, requester_id: str, folder_id: str, role: str) -> dict:
        share = getattr(self, "_shares", {}).get(folder_id)
        if not share:
            raise DeviceNotFound(folder_id)
        if share["owner_id"] == requester_id:
            raise GrantError("you own this folder")
        if role not in ("viewer", "editor", "manager"):
            raise GrantError("invalid role")
        if not hasattr(self, "_access_requests"):
            self._access_requests = {}
        for r in self._access_requests.values():
            if (r["folder_id"] == folder_id and r["requester_id"] == requester_id
                    and r["status"] == "pending"):
                raise GrantError("request already pending")
        req = {
            "id": str(uuid.uuid4()), "requester_id": requester_id,
            "folder_id": folder_id, "role": role, "status": "pending",
            "created_at": _now(), "resolved_at": None,
        }
        self._access_requests[req["id"]] = req
        return req

    async def list_access_requests(self, user_id: str, direction: str) -> list[dict]:
        out = []
        for r in getattr(self, "_access_requests", {}).values():
            share = getattr(self, "_shares", {}).get(r["folder_id"])
            if not share:
                continue
            if direction == "incoming" and share["owner_id"] != user_id:
                continue
            if direction == "outgoing" and r["requester_id"] != user_id:
                continue
            out.append({**r, "folder_label": share["label"],
                        "device_name": share["device_name"],
                        "owner_id": share["owner_id"],
                        "requester_email": None})
        return sorted(out, key=lambda r: r["created_at"], reverse=True)

    async def resolve_access_request(
        self, owner_id: str, request_id: str, approve: bool, permissions: int
    ) -> dict:
        req = getattr(self, "_access_requests", {}).get(request_id)
        if not req:
            raise DeviceNotFound(request_id)
        share = getattr(self, "_shares", {}).get(req["folder_id"])
        if not share or share["owner_id"] != owner_id:
            raise GrantError("only the folder owner can resolve requests")
        if req["status"] != "pending":
            raise GrantError("request already resolved")
        req["status"] = "approved" if approve else "denied"
        req["resolved_at"] = _now()
        if approve:
            await self.add_grant(req["folder_id"], req["requester_id"],
                                 permissions, owner_id)
        return req

    async def block_user(self, blocker_id: str, subject_id: str) -> None:
        if subject_id == blocker_id:
            raise GrantError("cannot block yourself")
        if not hasattr(self, "_blocked"):
            self._blocked = {}
        self._blocked.setdefault(blocker_id, set()).add(subject_id)

    async def unblock_user(self, blocker_id: str, subject_id: str) -> None:
        getattr(self, "_blocked", {}).get(blocker_id, set()).discard(subject_id)

    async def list_blocked(self, blocker_id: str) -> list[dict]:
        return [{"user_id": uid, "email": None}
                for uid in sorted(getattr(self, "_blocked", {}).get(blocker_id, set()))]

    # ── offline send queue ──────────────────────────────────────────────
    async def queue_pending_send(
        self, owner_id: str, src_device_id: str, dst_device_id: str,
        src_path: str, name: str, dst_path: str | None = None
    ) -> dict:
        if not hasattr(self, "_pending_sends"):
            self._pending_sends = {}
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "dst_path": dst_path,
               "src_device_id": src_device_id, "dst_device_id": dst_device_id,
               "src_path": src_path, "name": name, "transfer_id": None,
               "status": "queued", "error": None,
               "created_at": time.time(), "delivered_at": None}
        self._pending_sends[row["id"]] = row
        return row

    async def list_pending_sends(self, owner_id: str) -> list[dict]:
        return [r for r in getattr(self, "_pending_sends", {}).values()
                if r["owner_id"] == owner_id]

    async def pending_sends_touching(self, device_id: str) -> list[dict]:
        return [r for r in getattr(self, "_pending_sends", {}).values()
                if r["status"] == "queued"
                and device_id in (r["src_device_id"], r["dst_device_id"])]

    async def set_pending_send_transfer(self, send_id: str, transfer_id: str) -> None:
        row = getattr(self, "_pending_sends", {}).get(send_id)
        if row:
            row["transfer_id"] = transfer_id
            row["status"] = "delivering"

    async def finish_pending_send(
        self, send_id: str, ok: bool, error: str | None = None
    ) -> None:
        row = getattr(self, "_pending_sends", {}).get(send_id)
        if row:
            row["status"] = "done" if ok else "failed"
            row["error"] = error
            row["delivered_at"] = time.time() if ok else None

    async def delete_pending_send(self, owner_id: str, send_id: str) -> bool:
        row = getattr(self, "_pending_sends", {}).get(send_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._pending_sends[send_id]
        return True

    # ── public share links ──────────────────────────────────────────────
    async def create_share_link(
        self, owner_id: str, device_id: str, path: str,
        expires_at, password_hash: str | None, one_time: bool = False
    ) -> dict:
        if not hasattr(self, "_share_links"):
            self._share_links = {}
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "device_id": device_id, "path": path,
               "password_hash": password_hash, "expires_at": expires_at,
               "one_time": one_time,
               "downloads": 0, "created_at": time.time()}
        self._share_links[row["id"]] = row
        return row

    async def get_share_link(self, link_id: str) -> dict | None:
        return getattr(self, "_share_links", {}).get(link_id)

    async def list_share_links(self, owner_id: str) -> list[dict]:
        return [r for r in getattr(self, "_share_links", {}).values()
                if r["owner_id"] == owner_id]

    async def bump_share_link_downloads(self, link_id: str) -> None:
        row = getattr(self, "_share_links", {}).get(link_id)
        if row is not None:
            row["downloads"] += 1

    async def delete_share_link(self, owner_id: str, link_id: str) -> bool:
        row = getattr(self, "_share_links", {}).get(link_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._share_links[link_id]
        return True

    # ── scheduled AI automations ────────────────────────────────────────
    async def create_schedule(
        self, owner_id: str, prompt: str, plan: list[dict],
        interval_minutes: int, next_run_at
    ) -> dict:
        if not hasattr(self, "_schedules"):
            self._schedules = {}
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "prompt": prompt, "plan": plan,
               "interval_minutes": interval_minutes, "enabled": True,
               "next_run_at": next_run_at, "last_run_at": None,
               "last_result": None, "created_at": time.time()}
        self._schedules[row["id"]] = row
        return row

    async def list_schedules(self, owner_id: str) -> list[dict]:
        return [r for r in getattr(self, "_schedules", {}).values()
                if r["owner_id"] == owner_id]

    async def due_schedules(self) -> list[dict]:
        now = time.time()
        return [r for r in getattr(self, "_schedules", {}).values()
                if r["enabled"] and _sched_due(r["next_run_at"], now)]

    async def update_schedule_after_run(
        self, schedule_id: str, next_run_at, last_result: str
    ) -> None:
        row = getattr(self, "_schedules", {}).get(schedule_id)
        if row is not None:
            row.update({"last_run_at": time.time(),
                        "next_run_at": next_run_at,
                        "last_result": last_result})

    async def set_schedule_enabled(
        self, owner_id: str, schedule_id: str, enabled: bool) -> bool:
        row = getattr(self, "_schedules", {}).get(schedule_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        row["enabled"] = enabled
        return True

    async def delete_schedule(self, owner_id: str, schedule_id: str) -> bool:
        row = getattr(self, "_schedules", {}).get(schedule_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._schedules[schedule_id]
        return True

    # ── transfer history ────────────────────────────────────────────────
    async def record_transfer(
        self, transfer_id: str, owner_id: str, name: str, *,
        src_device_id: str | None = None, dst_device_id: str | None = None,
        dst_name: str | None = None, mode: str = "relay", status: str = "active",
        dst_owner_id: str | None = None, src_name: str | None = None
    ) -> dict:
        if not hasattr(self, "_xfer_hist"):
            self._xfer_hist = {}
        row = {"id": transfer_id, "owner_id": owner_id, "name": name,
               "src_device_id": src_device_id, "dst_device_id": dst_device_id,
               "dst_name": dst_name, "dst_owner_id": dst_owner_id,
               "src_name": src_name, "mode": mode, "status": status,
               "size": 0, "received": 0, "error": None,
               "created_at": time.time(), "updated_at": time.time()}
        self._xfer_hist[transfer_id] = row
        return row

    async def update_transfer(
        self, transfer_id: str, *, status: str | None = None,
        received: int | None = None, size: int | None = None,
        error: str | None = None
    ) -> None:
        row = getattr(self, "_xfer_hist", {}).get(transfer_id)
        if row is None:
            return
        for k, v in (("status", status), ("received", received),
                     ("size", size), ("error", error)):
            if v is not None:
                row[k] = v
        row["updated_at"] = time.time()

    async def list_transfer_history(
        self, owner_id: str, limit: int = 100) -> list[dict]:
        # sender's rows AND rows where this user received the file
        rows = [r for r in getattr(self, "_xfer_hist", {}).values()
                if r["owner_id"] == owner_id or r.get("dst_owner_id") == owner_id]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows[:limit]

    async def fail_stale_transfers(
        self, older_than_s: float, exclude: set[str]) -> int:
        n, now = 0, time.time()
        for r in getattr(self, "_xfer_hist", {}).values():
            if (r["status"] in ("starting", "active")
                    and r["id"] not in exclude
                    and now - r["created_at"] > older_than_s):
                r["status"], r["error"], r["updated_at"] = (
                    "failed", "interrupted — connection lost", now)
                n += 1
        return n

    # ── screen-share consent sessions ────────────────────────────────────

    def _scr(self) -> dict:
        if not hasattr(self, "_screen_sessions"):
            self._screen_sessions = {}
        return self._screen_sessions

    async def request_screen_session(
        self, viewer_id: str, viewer_email: str | None,
        owner_id: str, device_id: str, device_name: str,
        kind: str = "request") -> dict:
        # a live session for this pair+device is reusable — the viewer
        # rejoins instead of re-asking; a pending one just gets re-polled
        for s in self._scr().values():
            if (s["viewer_id"] == viewer_id and s["device_id"] == device_id
                    and s["status"] == "active"
                    and (s["expires_at"] is None
                         or s["expires_at"] > time.time())):
                return s
        for s in self._scr().values():
            if (s["viewer_id"] == viewer_id and s["device_id"] == device_id
                    and s["status"] == "pending" and s["kind"] == kind):
                return s
        row = {"id": str(uuid.uuid4()), "viewer_id": viewer_id,
               "viewer_email": viewer_email, "owner_id": owner_id,
               "device_id": device_id, "device_name": device_name,
               "kind": kind,
               "status": "pending", "created_at": time.time(),
               "responded_at": None, "expires_at": None, "ended_at": None}
        row["control"] = "none"
        self._scr()[row["id"]] = row
        return row

    async def request_control(
        self, viewer_id: str, session_id: str) -> dict | None:
        s = self._scr().get(session_id)
        if (not s or s["viewer_id"] != viewer_id
                or s["status"] != "active"):
            return None
        if s["control"] == "granted":
            return s
        s["control"] = "pending"
        return s

    async def respond_control(
        self, owner_id: str, session_id: str, approve: bool) -> dict | None:
        s = self._scr().get(session_id)
        if (not s or s["owner_id"] != owner_id
                or s["control"] != "pending"):
            return None
        s["control"] = "granted" if approve else "denied"
        return s

    async def get_screen_session(self, session_id: str) -> dict | None:
        return self._scr().get(session_id)

    async def list_screen_sessions(self, user_id: str) -> list[dict]:
        return [s for s in self._scr().values()
                if (s["viewer_id"] == user_id or s["owner_id"] == user_id)
                and s["status"] in ("pending", "active")]

    async def respond_screen_session(
        self, user_id: str, session_id: str, approve: bool,
        ttl_s: float) -> bool:
        s = self._scr().get(session_id)
        if not s or s["status"] != "pending":
            return False
        # consent comes from the side that did NOT initiate: requests get
        # answered by the owner, offers by the intended viewer
        consenter = s["owner_id"] if s.get("kind") != "offer" else s["viewer_id"]
        if consenter != user_id:
            return False
        s["responded_at"] = time.time()
        if approve:
            s["status"] = "active"
            s["expires_at"] = time.time() + ttl_s
        else:
            s["status"] = "denied"
        return True

    async def end_screen_session(self, session_id: str, by_owner: bool) -> bool:
        s = self._scr().get(session_id)
        if not s or s["status"] not in ("pending", "active"):
            return False
        s["status"] = "revoked" if by_owner else "ended"
        s["ended_at"] = time.time()
        return True

    async def active_screen_session(
        self, viewer_id: str, device_id: str,
        session_id: str | None = None) -> dict | None:
        now = time.time()
        for s in self._scr().values():
            if (s["viewer_id"] == viewer_id and s["device_id"] == device_id
                    and s["status"] == "active"
                    and (session_id is None or s["id"] == session_id)
                    and (s["expires_at"] is None or s["expires_at"] > now)):
                return s
        return None

    async def expire_screen_sessions(self, pending_ttl: float = 300) -> int:
        n, now = 0, time.time()
        for s in self._scr().values():
            if s["status"] == "pending" and now - s["created_at"] > pending_ttl:
                s["status"], s["ended_at"] = "expired", now
                n += 1
            elif (s["status"] == "active" and s["expires_at"]
                  and s["expires_at"] <= now):
                s["status"], s["ended_at"] = "expired", now
                n += 1
        return n

    async def clear_transfer_history(self, owner_id: str) -> int:
        doomed = [k for k, r in getattr(self, "_xfer_hist", {}).items()
                  if r["owner_id"] == owner_id]
        for k in doomed:
            del self._xfer_hist[k]
        return len(doomed)

    # ── web devices + staged sends ──

    async def register_web_device(
        self, owner_id: str, client_id: str, name: str, platform: str
    ) -> DeviceResponse:
        for d in self._devices.values():
            if (d.get('web_client_id') == client_id
                    and d['owner_id'] == owner_id
                    and not d.get('revoked_at')):
                d['name'] = name
                d['status'] = 'online'
                d['last_seen_at'] = _now()
                return DeviceResponse(**d)
        device_id = str(uuid.uuid4())
        self._devices[device_id] = {
            'id': device_id,
            'owner_id': owner_id,
            'name': name,
            'platform': platform,
            'agent_version': 'web',
            'web_client_id': client_id,
            'status': 'online',
            'last_seen_at': _now(),
            'revoked_at': None,
            'created_at': _now(),
        }
        return DeviceResponse(**self._devices[device_id])

    def _sends(self) -> dict:
        if not hasattr(self, '_web_sends'):
            self._web_sends = {}
        return self._web_sends

    async def create_web_send(
        self, from_user: str, to_user: str, to_device_id: str | None,
        name: str, size: int, sha256: str, expires_at,
    ) -> dict:
        row = {'id': str(uuid.uuid4()), 'from_user': from_user,
               'to_user': to_user, 'to_device_id': to_device_id,
               'name': name, 'size': size, 'sha256': sha256,
               'status': 'waiting', 'created_at': _now(),
               'delivered_at': None, 'expires_at': expires_at}
        self._sends()[row['id']] = row
        return self._send_row(row)

    def _send_row(self, r: dict) -> dict:
        return {**r,
                'from_email': self._emails.get(r['from_user']),
                'to_email': self._emails.get(r['to_user'])}

    async def list_web_sends(self, user_id: str) -> list[dict]:
        return [self._send_row(r) for r in self._sends().values()
                if r['from_user'] == user_id or r['to_user'] == user_id]

    async def get_web_send(self, send_id: str) -> dict | None:
        r = self._sends().get(send_id)
        return self._send_row(r) if r else None

    async def update_web_send(self, send_id: str, **fields) -> dict | None:
        r = self._sends().get(send_id)
        if not r:
            return None
        r.update(fields)
        return self._send_row(r)

    async def delete_web_send(self, send_id: str) -> bool:
        return self._sends().pop(send_id, None) is not None

    async def expire_web_sends(self) -> list[str]:
        now = _now()
        out = []
        for r in self._sends().values():
            if (r["status"] == "waiting" and r.get("expires_at")
                    and r["expires_at"] <= now):
                r["status"] = "expired"
                out.append(r["id"])
        return out

    async def web_contacts(self, user_id: str) -> list[dict]:
        ids: set[str] = set()
        # owners of shares granted to me
        for s in getattr(self, '_shares', {}).values():
            for g in getattr(self, '_grants', {}).values():
                if g['folder_id'] == s['id'] and g['subject_user_id'] == user_id:
                    ids.add(s['owner_id'])
        # grantees of my shares
        for s in getattr(self, '_shares', {}).values():
            if s['owner_id'] != user_id:
                continue
            for g in getattr(self, '_grants', {}).values():
                if g['folder_id'] == s['id']:
                    ids.add(g['subject_user_id'])
        ids.discard(user_id)
        out = []
        for uid in sorted(ids):
            devs = [{'id': d['id'], 'name': d['name'], 'platform': d.get('platform')}
                    for d in self._devices.values()
                    if d['owner_id'] == uid and not d.get('revoked_at')
                    and d.get('platform') == 'web']
            out.append({'user_id': uid, 'email': self._emails.get(uid),
                        'devices': devs})
        return out

    async def get_email(self, user_id: str) -> str | None:
        return self._emails.get(user_id)
