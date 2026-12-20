"""PostgREST-backed device store for production.

Uses the Supabase REST API with the service-role key so the coordinator can
operate on devices regardless of RLS (the coordinator still scopes every
query by owner_id; agents never see this key).

Pairing codes and device credentials are stored only as SHA-256 hashes.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from app.core.config import settings
from app.schemas.devices import DeviceRegisterRequest, DeviceResponse
from app.services.device_registry import DeviceNotFound, GrantError, PairingError


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


log = logging.getLogger("netsync.store")


def _new_code() -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


class SupabaseDeviceStore:
    def __init__(self) -> None:
        if not settings.supabase_url or not settings.supabase_service_role_key:
            raise RuntimeError(
                "SupabaseDeviceStore requires SUPABASE_URL and "
                "SUPABASE_SERVICE_ROLE_KEY"
            )
        self._ensured: set[str] = set()
        self._client = httpx.AsyncClient(
            base_url=f"{settings.supabase_url.rstrip('/')}/rest/v1",
            headers={
                "apikey": settings.supabase_service_role_key,
                "Authorization": f"Bearer {settings.supabase_service_role_key}",
                "Content-Type": "application/json",
                "Prefer": "return=representation",
            },
            timeout=10.0,
        )

    async def ensure_profile(self, user_id: str, email: str) -> None:
        """Upsert the profiles row once per user — accounts created before
        the auth trigger existed would otherwise 409 on every FK'd write."""
        if user_id in self._ensured:
            return
        r = await self._client.post(
            "/profiles",
            headers={"Prefer": "return=minimal,resolution=merge-duplicates"},
            json={"id": user_id, "email": email},
        )
        r.raise_for_status()
        self._ensured.add(user_id)

    # ── registry ──

    async def list_devices(self, owner_id: str) -> list[DeviceResponse]:
        r = await self._client.get("/devices", params={"owner_id": f"eq.{owner_id}"})
        r.raise_for_status()
        return [DeviceResponse(**row) for row in r.json()]

    async def get_device(self, owner_id: str, device_id: str) -> DeviceResponse:
        return await self._fetch_device(device_id, owner_id)

    async def get_device_by_id(self, device_id: str) -> DeviceResponse:
        return await self._fetch_device(device_id)

    async def _fetch_device(self, device_id: str, owner_id: str | None = None) -> DeviceResponse:
        params = {"id": f"eq.{device_id}"}
        if owner_id:
            params["owner_id"] = f"eq.{owner_id}"
        r = await self._client.get("/devices", params=params)
        r.raise_for_status()
        rows = r.json()
        if not rows:
            raise DeviceNotFound(device_id)
        return DeviceResponse(**rows[0])

    async def register(self, owner_id: str, req: DeviceRegisterRequest) -> DeviceResponse:
        r = await self._client.post(
            "/devices",
            json={
                "owner_id": owner_id,
                "name": req.name,
                "platform": req.platform,
                "agent_version": req.agent_version,
            },
        )
        r.raise_for_status()
        return DeviceResponse(**r.json()[0])

    async def set_status(self, owner_id: str, device_id: str, status: str) -> DeviceResponse:
        await self.get_device(owner_id, device_id)
        body: dict = {"status": status}
        if status != "offline":
            body["last_seen_at"] = _now().isoformat()
        r = await self._client.patch(
            "/devices", params={"id": f"eq.{device_id}"}, json=body,
        )
        r.raise_for_status()
        return DeviceResponse(**r.json()[0])

    async def revoke(self, owner_id: str, device_id: str) -> DeviceResponse:
        await self.get_device(owner_id, device_id)
        r = await self._client.patch(
            "/devices",
            params={"id": f"eq.{device_id}"},
            json={"revoked_at": _now().isoformat(), "status": "offline"},
        )
        r.raise_for_status()
        # a removed device takes its shares with it — collaborators must not
        # keep seeing folders they can never reach again. shared_folders
        # cascades to folder_permissions + access_requests
        await self._client.delete(
            "/shared_folders", params={"device_id": f"eq.{device_id}"})
        await self._client.delete(
            "/agent_sessions",
            params={"device_id": f"eq.{device_id}", "disconnected_at": "is.null"})
        return DeviceResponse(**r.json()[0])

    # ── pairing ──

    async def create_pairing(
        self, owner_id: str, device_name: str, ttl_seconds: int,
        owner_email: str | None = None,
    ) -> tuple[str, datetime]:
        code = _new_code()
        expires = _now() + timedelta(seconds=ttl_seconds)
        r = await self._client.post(
            "/device_pairing_requests",
            json={
                "owner_id": owner_id,
                "device_name": device_name,
                "code_hash": _hash(code),
                "expires_at": expires.isoformat(),
            },
        )
        r.raise_for_status()
        return code, expires

    async def redeem_pairing(
        self, code: str, agent_version: str | None,
        machine_id: str | None = None,
    ) -> tuple[DeviceResponse, str, str | None]:
        r = await self._client.get(
            "/device_pairing_requests",
            params={"code_hash": f"eq.{_hash(code.strip().upper())}",
                    "select": "*,profiles(email)"},
        )
        r.raise_for_status()
        rows = r.json()
        if not rows:
            raise PairingError("invalid pairing code")
        rec = rows[0]
        if rec["used_at"]:
            raise PairingError("pairing code already used")
        if datetime.fromisoformat(rec["expires_at"]) <= _now():
            raise PairingError("pairing code expired")

        # claim it first so a concurrent redeem loses the race
        r = await self._client.patch(
            "/device_pairing_requests",
            params={"id": f"eq.{rec['id']}", "used_at": "is.null"},
            json={"used_at": _now().isoformat()},
        )
        r.raise_for_status()
        if not r.json():
            raise PairingError("pairing code already used")

        credential = secrets.token_urlsafe(32)
        owner_email = (rec.get("profiles") or {}).get("email")
        if machine_id:
            # same physical PC re-pairing — resume its device record: rotate
            # the credential and apply the (possibly renamed) device name,
            # keeping the device_id so shares/sessions survive the reinstall
            r = await self._client.get(
                "/devices",
                params={"owner_id": f"eq.{rec['owner_id']}",
                        "machine_id": f"eq.{machine_id}",
                        "revoked_at": "is.null"},
            )
            # 400 = the machine_id migration isn't applied yet — pairing must
            # still work, just without device resume
            if r.status_code != 400:
                r.raise_for_status()
                for dev in r.json():
                    dev = await self._resume_device(
                        dev["id"], rec["device_name"], agent_version, credential)
                    return dev, credential, owner_email
        else:
            # no fingerprint (older agent): a same-name re-pair is almost
            # certainly the same PC reconnecting — resume its record rather
            # than minting a duplicate the user must clean up
            r = await self._client.get(
                "/devices",
                params={"owner_id": f"eq.{rec['owner_id']}",
                        "name": f"eq.{rec['device_name']}",
                        "revoked_at": "is.null"},
            )
            r.raise_for_status()
            for dev in r.json():
                dev = await self._resume_device(
                    dev["id"], rec["device_name"], agent_version, credential)
                return dev, credential, owner_email

        body = {
            "owner_id": rec["owner_id"],
            "name": rec["device_name"],
            "platform": "windows",
            "agent_version": agent_version,
            "machine_id": machine_id,
            "credential_hash": _hash(credential),
        }
        r = await self._client.post("/devices", json=body)
        if r.status_code == 400 and machine_id:
            body.pop("machine_id")  # migration not applied — pair anyway
            r = await self._client.post("/devices", json=body)
        # a genuinely different PC that picked a name already in use gets an
        # automatic suffix — devices.name is unique per owner, so a second
        # "mezie" becomes "mezie (2)" instead of failing the pairing
        for i in range(2, 30):
            if r.status_code != 409:
                break
            body["name"] = f"{rec['device_name']} ({i})"
            r = await self._client.post("/devices", json=body)
        r.raise_for_status()
        return DeviceResponse(**r.json()[0]), credential, owner_email

    async def _resume_device(
        self, device_id: str, name: str, agent_version: str | None,
        credential: str,
    ) -> DeviceResponse:
        """Rotate a device's credential + apply the new pairing name.
        If the name is now taken by another device, keep the old one —
        resuming must never fail over cosmetics."""
        body: dict = {"credential_hash": _hash(credential),
                      "name": name, "agent_version": agent_version}
        r = await self._client.patch(
            "/devices", params={"id": f"eq.{device_id}"}, json=body)
        if r.status_code == 409:
            body.pop("name")
            r = await self._client.patch(
                "/devices", params={"id": f"eq.{device_id}"}, json=body)
        r.raise_for_status()
        return DeviceResponse(**r.json()[0])

    async def preview_pairing(self, code: str) -> dict:
        r = await self._client.get(
            "/device_pairing_requests",
            params={"code_hash": f"eq.{_hash(code.strip().upper())}",
                    "select": "device_name,expires_at,used_at,profiles(email)"},
        )
        r.raise_for_status()
        rows = r.json()
        if not rows:
            raise PairingError("invalid pairing code")
        rec = rows[0]
        if rec["used_at"]:
            raise PairingError("pairing code already used")
        if datetime.fromisoformat(rec["expires_at"]) <= _now():
            raise PairingError("pairing code expired")
        return {"device_name": rec["device_name"],
                "owner_email": (rec.get("profiles") or {}).get("email"),
                "expires_at": rec["expires_at"]}

    async def record_activity(
        self, actor_id: str | None, action: str, *, device_id: str | None = None,
        target: str | None = None, metadata: dict | None = None,
    ) -> None:
        r = await self._client.post(
            "/activity_logs",
            headers={"Prefer": "return=minimal"},
            json={"actor_id": actor_id, "device_id": device_id, "action": action,
                  "target": target, "metadata": metadata or {}},
        )
        r.raise_for_status()

    async def list_activity(self, actor_id: str, limit: int = 50) -> list[dict]:
        r = await self._client.get(
            "/activity_logs",
            params={"actor_id": f"eq.{actor_id}", "order": "created_at.desc",
                    "limit": limit},
        )
        r.raise_for_status()
        return r.json()

    # ── file tags + profile preferences ──

    async def add_tag(
        self, user_id: str, device_id: str, path: str, tag: str
    ) -> dict:
        r = await self._client.post(
            "/file_tags",
            headers={"Prefer": "return=representation,resolution=merge-duplicates"},
            json={"user_id": user_id, "device_id": device_id,
                  "path": path, "tag": tag},
        )
        r.raise_for_status()
        return {"path": path, "tag": tag}

    async def remove_tag(
        self, user_id: str, device_id: str, path: str, tag: str
    ) -> None:
        r = await self._client.delete(
            "/file_tags",
            params={"user_id": f"eq.{user_id}", "device_id": f"eq.{device_id}",
                    "path": f"eq.{path}", "tag": f"eq.{tag}"},
        )
        r.raise_for_status()

    async def list_tags(self, user_id: str, device_id: str) -> dict[str, list[str]]:
        r = await self._client.get(
            "/file_tags",
            params={"user_id": f"eq.{user_id}", "device_id": f"eq.{device_id}"},
        )
        r.raise_for_status()
        out: dict[str, list[str]] = {}
        for row in r.json():
            out.setdefault(row["path"], []).append(row["tag"])
        return {p: sorted(t) for p, t in out.items()}

    _PREFS_COLS = ("display_name", "discoverable", "hide_presence",
                   "theme", "files_view", "files_sort")

    async def get_preferences(self, user_id: str) -> dict:
        r = await self._client.get(
            "/profiles", params={"id": f"eq.{user_id}",
                                 "select": ",".join(self._PREFS_COLS)},
        )
        r.raise_for_status()
        rows = r.json()
        if not rows:
            return {"display_name": "", "discoverable": True}
        return {k: rows[0].get(k) for k in self._PREFS_COLS
                if rows[0].get(k) is not None} | {
            "display_name": rows[0]["display_name"],
            "discoverable": rows[0]["discoverable"]}

    async def set_preferences(self, user_id: str, prefs: dict) -> dict:
        allowed = {k: v for k, v in prefs.items() if k in self._PREFS_COLS}
        if allowed:
            r = await self._client.patch(
                "/profiles", params={"id": f"eq.{user_id}"}, json=allowed,
            )
            r.raise_for_status()
        return await self.get_preferences(user_id)

    async def list_clipboard(self, user_id: str) -> list[dict]:
        r = await self._client.get(
            "/shared_clipboard",
            params={"user_id": f"eq.{user_id}",
                    "select": "id,content,pinned,created_at,updated_at",
                    "order": "pinned.desc,updated_at.desc", "limit": "200"},
        )
        r.raise_for_status()
        return r.json()

    async def create_clipboard_item(self, user_id: str, content: str) -> dict:
        r = await self._client.post(
            "/shared_clipboard",
            json={"user_id": user_id, "content": content},
            headers={"Prefer": "return=representation"},
        )
        r.raise_for_status()
        body = r.json()
        return body[0] if isinstance(body, list) else body

    async def update_clipboard_item(
        self, user_id: str, item_id: str, fields: dict) -> dict | None:
        allowed = {k: v for k, v in fields.items()
                   if k in ("content", "pinned")}
        if not allowed:
            return await self._clip_item(user_id, item_id)
        r = await self._client.patch(
            "/shared_clipboard",
            params={"id": f"eq.{item_id}", "user_id": f"eq.{user_id}"},
            json=allowed, headers={"Prefer": "return=representation"})
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def _clip_item(self, user_id: str, item_id: str) -> dict | None:
        r = await self._client.get(
            "/shared_clipboard",
            params={"id": f"eq.{item_id}", "user_id": f"eq.{user_id}",
                    "select": "id,content,pinned,created_at,updated_at"})
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def delete_clipboard_item(self, user_id: str, item_id: str) -> bool:
        r = await self._client.delete(
            "/shared_clipboard",
            params={"id": f"eq.{item_id}", "user_id": f"eq.{user_id}"})
        r.raise_for_status()
        return True

    # ── clipboard sharing ───────────────────────────────────────────────

    async def _emails_of(self, ids: list[str]) -> dict[str, str]:
        if not ids:
            return {}
        r = await self._client.get(
            "/profiles", params={"id": f"in.({','.join(ids)})",
                                 "select": "id,email"})
        r.raise_for_status()
        return {x["id"]: x.get("email") for x in r.json()}

    async def get_clipboard_share(
        self, owner_id: str, subject_id: str) -> dict | None:
        r = await self._client.get(
            "/clipboard_shares",
            params={"owner_id": f"eq.{owner_id}",
                    "subject_user_id": f"eq.{subject_id}",
                    "select": "id,owner_id,subject_user_id,access"})
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def list_clipboard_shares_to(self, user_id: str) -> list[dict]:
        r = await self._client.get(
            "/clipboard_shares",
            params={"subject_user_id": f"eq.{user_id}",
                    "select": "id,owner_id,subject_user_id,access,created_at"})
        r.raise_for_status()
        rows = r.json()
        emails = await self._emails_of([x["owner_id"] for x in rows])
        return [{**x, "email": emails.get(x["owner_id"])} for x in rows]

    async def list_clipboard_shares_for(self, owner_id: str) -> list[dict]:
        r = await self._client.get(
            "/clipboard_shares",
            params={"owner_id": f"eq.{owner_id}",
                    "select": "id,owner_id,subject_user_id,access,created_at"})
        r.raise_for_status()
        rows = r.json()
        emails = await self._emails_of(
            [x["subject_user_id"] for x in rows])
        return [{**x, "email": emails.get(x["subject_user_id"])}
                for x in rows]

    async def upsert_clipboard_share(
        self, owner_id: str, subject_id: str, access: str) -> dict:
        r = await self._client.post(
            "/clipboard_shares",
            json={"owner_id": owner_id, "subject_user_id": subject_id,
                  "access": access},
            headers={"Prefer":
                     "resolution=merge-duplicates,return=representation"})
        r.raise_for_status()
        body = r.json()
        return body[0] if isinstance(body, list) else body

    async def update_clipboard_share(
        self, owner_id: str, share_id: str, access: str) -> dict | None:
        r = await self._client.patch(
            "/clipboard_shares",
            params={"id": f"eq.{share_id}", "owner_id": f"eq.{owner_id}"},
            json={"access": access},
            headers={"Prefer": "return=representation"})
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def delete_clipboard_share(
        self, owner_id: str, share_id: str) -> bool:
        r = await self._client.delete(
            "/clipboard_shares",
            params={"id": f"eq.{share_id}", "owner_id": f"eq.{owner_id}"})
        r.raise_for_status()
        return True

    # ── AI assistant conversation history ───────────────────────────────

    async def list_ai_chats(self, user_id: str) -> list[dict]:
        r = await self._client.get(
            "/ai_chats",
            params={"user_id": f"eq.{user_id}",
                    "select": "id,title,at,messages,html,chips,updated_at",
                    "order": "at.desc", "limit": "50"})
        r.raise_for_status()
        return r.json()

    async def put_ai_chats(self, user_id: str, convs: list[dict]) -> int:
        keep: list[str] = []
        rows = []
        for c in convs:
            keep.append(str(c["id"]))
            rows.append({
                "user_id": user_id, "id": str(c["id"]),
                "title": c.get("title", ""),
                "at": c.get("at"),
                "messages": c.get("messages", []),
                "html": c.get("html", ""),
                "chips": c.get("chips", {}),
            })
        if rows:
            r = await self._client.post(
                "/ai_chats", json=rows,
                headers={"Prefer": "resolution=merge-duplicates"})
            r.raise_for_status()
        # anything not in the submitted list was deleted on the client
        params = {"user_id": f"eq.{user_id}"}
        if keep:
            params["id"] = f"not.in.({','.join(keep)})"
        r = await self._client.delete("/ai_chats", params=params)
        r.raise_for_status()
        return len(rows)

    # ── admin ───────────────────────────────────────────────────────────

    async def is_admin(self, email: str) -> bool:
        r = await self._client.get(
            "/admin_users",
            params={"email": f"eq.{email}", "select": "email"})
        r.raise_for_status()
        return len(r.json()) == 1

    @staticmethod
    async def _count(client, table: str) -> int:
        r = await client.get(f"/{table}", params={"select": "id"})
        r.raise_for_status()
        return len(r.json())

    async def admin_overview(self) -> dict:
        devs_r, users, folders, grants, syncs, clips, chats, activity = (
            await asyncio.gather(
                self._client.get(
                    "/devices",
                    params={"select": "id,owner_id,status"}),
                self._count(self._client, "profiles"),
                self._count(self._client, "shared_folders"),
                self._count(self._client, "folder_permissions"),
                self._count(self._client, "sync_sessions"),
                self._count(self._client, "shared_clipboard"),
                self._count(self._client, "ai_chats"),
                self._client.get(
                    "/activity_logs",
                    params={"order": "created_at.desc", "limit": "30"}),
            ))
        devs_r.raise_for_status()
        activity.raise_for_status()
        devs = devs_r.json()
        online = [d for d in devs
                  if (d.get("status") or "").lower() in
                     ("online", "connected")]
        return {
            "users": users,
            "devices": len(devs),
            "devices_online": len(online),
            "users_online": len({d.get("owner_id") for d in online}),
            "shared_folders": folders,
            "access_grants": grants,
            "sync_sessions": syncs,
            "clipboard_items": clips,
            "ai_chats": chats,
            "activity": activity.json(),
        }

    async def admin_users(self) -> list[dict]:
        profs_r, devs_r = await asyncio.gather(
            self._client.get(
                "/profiles",
                params={"select": "id,email,display_name,created_at"}),
            self._client.get(
                "/devices",
                params={"select": "id,owner_id,status"}))
        profs_r.raise_for_status()
        devs_r.raise_for_status()
        devs = devs_r.json()
        by_owner: dict[str, list[dict]] = {}
        for d in devs:
            by_owner.setdefault(d.get("owner_id"), []).append(d)
        out = []
        for p in profs_r.json():
            mine = by_owner.get(p["id"], [])
            out.append({**p,
                "devices": len(mine),
                "devices_online": sum(
                    1 for d in mine
                    if (d.get("status") or "").lower() in
                       ("online", "connected"))})
        return out

    async def admin_devices(self) -> list[dict]:
        devs_r, profs_r = await asyncio.gather(
            self._client.get(
                "/devices",
                params={"select": "id,owner_id,name,platform,agent_version,"
                                  "status,last_seen_at,created_at",
                        "order": "last_seen_at.desc.nullslast"}),
            self._client.get("/profiles", params={"select": "id,email"}))
        devs_r.raise_for_status()
        profs_r.raise_for_status()
        emails = {p["id"]: p.get("email") for p in profs_r.json()}
        return [{**d, "owner_email": emails.get(d.get("owner_id"))}
                for d in devs_r.json()]

    async def admin_activity(self, limit: int = 100) -> list[dict]:
        logs_r, profs_r = await asyncio.gather(
            self._client.get(
                "/activity_logs",
                params={"select": "id,actor_id,device_id,action,target,"
                                  "metadata,created_at",
                        "order": "created_at.desc", "limit": str(limit)}),
            self._client.get("/profiles", params={"select": "id,email"}))
        logs_r.raise_for_status()
        profs_r.raise_for_status()
        emails = {p["id"]: p.get("email") for p in profs_r.json()}
        return [{**a, "actor_email": emails.get(a.get("actor_id"))}
                for a in logs_r.json()]

    async def verify_device_credential(self, device_id: str, credential: str) -> bool:
        r = await self._client.get(
            "/devices",
            params={
                "id": f"eq.{device_id}",
                "credential_hash": f"eq.{_hash(credential)}",
                "select": "id",
            },
        )
        r.raise_for_status()
        return len(r.json()) == 1

    # ── agent sessions ──

    async def agent_connected(
        self, device_id: str, status: str, agent_version: str | None,
        lan_address: str | None, lan_port: int | None,
        machine_id: str | None = None,
    ) -> None:
        # status first — presence on the dashboard must not depend on the
        # session-history write succeeding
        body: dict = {"status": status, "last_seen_at": _now().isoformat()}
        if agent_version:
            body["agent_version"] = agent_version
        r = await self._client.patch(
            "/devices", params={"id": f"eq.{device_id}"}, json=body,
        )
        r.raise_for_status()
        try:
            await self._client.post(
                "/device_sessions",
                json={
                    "device_id": device_id,
                    "agent_version": agent_version,
                    "lan_address": lan_address,
                    "lan_port": lan_port,
                    "last_heartbeat_at": _now().isoformat(),
                },
            )
        except Exception:
            log.warning("session row write failed for %s", device_id)
        if machine_id:
            # backfill only when unset — a valid credential must not let one
            # machine steal another device's fingerprint (a 400 here just
            # means the migration isn't applied — harmless)
            await self._client.patch(
                "/devices",
                params={"id": f"eq.{device_id}", "machine_id": "is.null"},
                json={"machine_id": machine_id},
            )

    async def agent_disconnected(self, device_id: str) -> None:
        # close the most recent open session
        r = await self._client.get(
            "/device_sessions",
            params={
                "device_id": f"eq.{device_id}",
                "disconnected_at": "is.null",
                "order": "connected_at.desc",
                "limit": 1,
            },
        )
        r.raise_for_status()
        for row in r.json():
            await self._client.patch(
                "/device_sessions",
                params={"id": f"eq.{row['id']}"},
                json={"disconnected_at": _now().isoformat()},
            )
        r = await self._client.patch(
            "/devices", params={"id": f"eq.{device_id}"}, json={"status": "offline"},
        )
        r.raise_for_status()

    async def reset_presence(self) -> int:
        """Every socket died with the previous process — clear whatever
        presence it left behind so agents re-announce on reconnect."""
        # web devices have no socket to resurrect — their "presence" is
        # just a send target, so a restart must never mark them offline
        r = await self._client.patch(
            "/devices", params={"status": "neq.offline",
                                "platform": "neq.web"},
            json={"status": "offline"})
        r.raise_for_status()
        n = len(r.json())
        # open session rows from the dead process are closed too — they
        # never got their disconnected_at stamp
        await self._client.patch(
            "/device_sessions", params={"disconnected_at": "is.null"},
            json={"disconnected_at": _now().isoformat()})
        return n

    # ── sync sessions ──

    async def create_sync(
        self, owner_id: str, a_device_id: str, a_path: str,
        b_device_id: str | None, b_path: str | None, mode: str,
        state: str = "active", pending_user_id: str | None = None,
    ) -> dict:
        name = " ↔ ".join(p for p in (a_path, b_path) if p)
        r = await self._client.post(
            "/sync_sessions",
            json={
                "name": name,
                "mode": mode, "state": state, "created_by": owner_id,
                "pending_user_id": pending_user_id,
            },
        )
        r.raise_for_status()
        session = r.json()[0]
        rows = [{"session_id": session["id"], "device_id": a_device_id,
                 "root_path": a_path}]
        if b_device_id is not None:
            rows.append({"session_id": session["id"], "device_id": b_device_id,
                         "root_path": b_path})
        await self._client.post("/sync_participants", json=rows)
        session["participants"] = [
            {"device_id": row["device_id"], "root": row["root_path"]}
            for row in rows
        ]
        return session

    def _sync_row(self, s: dict, participants: list[dict]) -> dict:
        return {
            **{k: v for k, v in s.items() if k != "sync_participants"},
            "participants": [
                {"device_id": p["device_id"], "root": p.get("root_path", ""),
                 "device_name": (p.get("devices") or {}).get("name", "")}
                for p in participants
            ],
        }

    async def get_sync(self, session_id: str) -> dict:
        r = await self._client.get(
            "/sync_sessions",
            params={"id": f"eq.{session_id}", "select": "*,sync_participants(*,devices(name))"},
        )
        r.raise_for_status()
        rows = r.json()
        if not rows:
            raise DeviceNotFound(session_id)
        return self._sync_row(rows[0], rows[0].get("sync_participants", []))

    async def list_sync(self, owner_id: str) -> list[dict]:
        # sessions I created + sessions involving a device I own
        r = await self._client.get(
            "/sync_sessions",
            params={"created_by": f"eq.{owner_id}", "select": "*,sync_participants(*,devices(name))"},
        )
        r.raise_for_status()
        sessions = {s["id"]: self._sync_row(s, s.get("sync_participants", []))
                    for s in r.json()}

        my_devices = await self.list_devices(owner_id)
        my_ids = ",".join(d.id for d in my_devices) or "00000000-0000-0000-0000-000000000000"
        r = await self._client.get(
            "/sync_participants",
            params={"device_id": f"in.({my_ids})",
                    "select": "device_id,root_path,sync_sessions(*,sync_participants(*,devices(name)))"},
        )
        r.raise_for_status()
        for row in r.json():
            s = row.get("sync_sessions")
            if s:
                sessions.setdefault(
                    s["id"], self._sync_row(s, s.get("sync_participants", []))
                )

        # requests addressed to me that haven't picked my side yet
        r = await self._client.get(
            "/sync_sessions",
            params={"pending_user_id": f"eq.{owner_id}",
                    "select": "*,sync_participants(*,devices(name))"},
        )
        r.raise_for_status()
        for s in r.json():
            sessions.setdefault(
                s["id"], self._sync_row(s, s.get("sync_participants", []))
            )
        return list(sessions.values())

    async def _can_control_sync(self, actor_id: str, session: dict) -> bool:
        if session["created_by"] == actor_id:
            return True
        if session.get("pending_user_id") == actor_id:
            return True
        my_devices = {d.id for d in await self.list_devices(actor_id)}
        return any(p["device_id"] in my_devices for p in session["participants"])

    async def add_sync_participant(
        self, session_id: str, device_id: str, root_path: str
    ) -> dict:
        r = await self._client.post(
            "/sync_participants",
            json={"session_id": session_id, "device_id": device_id,
                  "root_path": root_path},
        )
        r.raise_for_status()
        session = await self.get_sync(session_id)
        await self._client.patch(
            "/sync_sessions",
            params={"id": f"eq.{session_id}"},
            json={
                "pending_user_id": None,
                "name": " ↔ ".join(p["root"] for p in session["participants"]),
                "updated_at": _now().isoformat(),
            },
        )
        return await self.get_sync(session_id)

    async def set_sync_state(self, actor_id: str, session_id: str, state: str) -> dict:
        session = await self.get_sync(session_id)
        if not await self._can_control_sync(actor_id, session):
            raise DeviceNotFound(session_id)
        r = await self._client.patch(
            "/sync_sessions",
            params={"id": f"eq.{session_id}"},
            json={"state": state, "updated_at": _now().isoformat()},
        )
        r.raise_for_status()
        session["state"] = state
        return session

    async def get_sync_participants(self, session_id: str) -> list[dict]:
        r = await self._client.get(
            "/sync_participants",
            params={"session_id": f"eq.{session_id}"},
        )
        r.raise_for_status()
        return [
            {"device_id": p["device_id"], "root": p.get("root_path", "")}
            for p in r.json()
        ]

    async def get_active_syncs_for_device(self, device_id: str) -> list[dict]:
        r = await self._client.get(
            "/sync_participants",
            params={
                "device_id": f"eq.{device_id}",
                "select": "root_path,session_id,sync_sessions(id,state,mode,sync_participants(device_id))",
            },
        )
        r.raise_for_status()
        out = []
        for row in r.json():
            s = row.get("sync_sessions") or {}
            if s.get("state") != "active":
                continue
            peer = next(
                (p["device_id"] for p in s.get("sync_participants", [])
                 if p["device_id"] != device_id), None,
            )
            if peer:
                out.append({
                    "session_id": row["session_id"], "root": row["root_path"],
                    "peer_device_id": peer, "mode": s["mode"],
                })
        return out

    # ── sharing & permissions ──

    async def create_shared_folder(
        self, owner_id: str, device_id: str, label: str, root_path: str
    ) -> dict:
        r = await self._client.post(
            "/shared_folders",
            json={"owner_id": owner_id, "device_id": device_id,
                  "label": label or root_path, "path_hint": root_path},
        )
        r.raise_for_status()
        row = r.json()[0]
        return self._share_row(row)

    def _share_row(self, row: dict) -> dict:
        return {
            "id": row["id"], "owner_id": row["owner_id"],
            "device_id": row["device_id"], "device_name": "",
            "label": row["label"], "root_path": row["path_hint"],
            "created_at": row["created_at"],
        }

    async def list_shares_owned(self, owner_id: str) -> list[dict]:
        r = await self._client.get(
            "/shared_folders",
            params={"owner_id": f"eq.{owner_id}",
                    "select": "*,devices(name,revoked_at)"},
        )
        r.raise_for_status()
        return [
            {**self._share_row(s), "device_name": (s.get("devices") or {}).get("name", "")}
            for s in r.json()
            if not (s.get("devices") or {}).get("revoked_at")
        ]

    async def _blockers_of(self, user_id: str) -> set[str]:
        """Owners who blocked this user — their grants are invisible."""
        r = await self._client.get(
            "/blocked_users",
            params={"blocked_id": f"eq.{user_id}", "select": "blocker_id"},
        )
        r.raise_for_status()
        return {row["blocker_id"] for row in r.json()}

    async def list_shares_granted(self, user_id: str) -> list[dict]:
        r = await self._client.get(
            "/folder_permissions",
            params={
                "subject_user_id": f"eq.{user_id}",
                "select": "id,permissions_granted,folder_id,shared_folders(*,devices(name,revoked_at),profiles(email))",
            },
        )
        r.raise_for_status()
        blockers = await self._blockers_of(user_id)
        out = []
        for g in r.json():
            s = g.get("shared_folders")
            if (not s or s.get("owner_id") in blockers
                    or (s.get("devices") or {}).get("revoked_at")):
                continue  # dead devices show nothing
            out.append({
                **self._share_row(s),
                "device_name": (s.get("devices") or {}).get("name", ""),
                "owner_email": (s.get("profiles") or {}).get("email"),
                "permissions": g["permissions_granted"],
                "grant_id": g["id"],
            })
        return out

    async def add_grant(
        self, folder_id: str, subject_user_id: str, permissions: int, granted_by: str
    ) -> dict:
        role = "editor" if permissions > 3 else "viewer"
        r = await self._client.post(
            "/folder_permissions",
            json={
                "folder_id": folder_id, "subject_user_id": subject_user_id,
                "role": role, "permissions_granted": permissions,
                "granted_by": granted_by,
            },
        )
        r.raise_for_status()
        return r.json()[0]

    async def revoke_grant(self, folder_id: str, grant_id: str, owner_id: str) -> None:
        share = await self.get_share(folder_id)
        if not share or share["owner_id"] != owner_id:
            raise DeviceNotFound(grant_id)
        r = await self._client.delete(
            "/folder_permissions", params={"id": f"eq.{grant_id}"},
        )
        r.raise_for_status()

    async def list_grants(self, folder_id: str) -> list[dict]:
        r = await self._client.get(
            "/folder_permissions",
            params={"folder_id": f"eq.{folder_id}"},
        )
        r.raise_for_status()
        grants = r.json()
        if not grants:
            return grants
        # batch-resolve emails so the UI shows who each grant is for
        # instead of raw user ids
        ids = ",".join({g["subject_user_id"] for g in grants})
        r = await self._client.get(
            "/profiles", params={"id": f"in.({ids})", "select": "id,email"})
        r.raise_for_status()
        emails = {p["id"]: p["email"] for p in r.json()}
        return [{**g, "subject_email": emails.get(g["subject_user_id"])}
                for g in grants]

    async def delete_share(self, owner_id: str, folder_id: str) -> None:
        r = await self._client.delete(
            "/shared_folders",
            params={"id": f"eq.{folder_id}", "owner_id": f"eq.{owner_id}"},
        )
        r.raise_for_status()

    async def delete_shares_for_root(
        self, owner_id: str, device_id: str, root_path: str
    ) -> int:
        norm = root_path.replace("/", "\\").lower().rstrip("\\")
        r = await self._client.get(
            "/shared_folders",
            params={"owner_id": f"eq.{owner_id}", "device_id": f"eq.{device_id}",
                    "select": "id,path_hint"},
        )
        r.raise_for_status()
        doomed = [
            s["id"] for s in r.json()
            if (s.get("path_hint") or "").replace("/", "\\").lower().rstrip("\\") == norm
        ]
        for folder_id in doomed:
            # folder_permissions + access_requests cascade on delete
            await self._client.delete(
                "/shared_folders", params={"id": f"eq.{folder_id}"},
            )
        return len(doomed)

    async def effective_permissions(
        self, user_id: str, device_id: str, path: str
    ) -> int:
        bits = 0
        norm = path.replace("/", "\\").lower().rstrip("\\")
        for g in await self.granted_roots(user_id, device_id):
            root = g["root_path"].replace("/", "\\").lower().rstrip("\\")
            if norm == root or norm.startswith(root + "\\"):
                bits |= g["permissions"]
        return bits

    async def granted_roots(self, user_id: str, device_id: str) -> list[dict]:
        # join grants to shares on this device
        r = await self._client.get(
            "/folder_permissions",
            params={
                "subject_user_id": f"eq.{user_id}",
                "select": "permissions_granted,shared_folders(device_id,path_hint,owner_id)",
            },
        )
        r.raise_for_status()
        blockers = await self._blockers_of(user_id)
        return [
            {"root_path": g["shared_folders"]["path_hint"],
             "permissions": g["permissions_granted"]}
            for g in r.json()
            if g.get("shared_folders")
            and g["shared_folders"]["device_id"] == device_id
            and g["shared_folders"].get("owner_id") not in blockers
        ]

    async def get_share(self, folder_id: str) -> dict | None:
        r = await self._client.get(
            "/shared_folders", params={"id": f"eq.{folder_id}"},
        )
        r.raise_for_status()
        rows = r.json()
        return self._share_row(rows[0]) if rows else None

    async def resolve_user(self, subject: str) -> str | None:
        # uuid → direct; else email or handle via profiles
        try:
            return str(uuid.UUID(subject))
        except ValueError:
            pass
        if "@" in subject and not subject.startswith("@"):
            # exact email: knowing it is consent enough (like Google Docs)
            r = await self._client.get(
                "/profiles", params={"email": f"eq.{subject}", "select": "id"})
        else:
            # @handle is a discovery namespace — honors the opt-out flag
            r = await self._client.get(
                "/profiles",
                params={
                    "handle": f"eq.{subject.lstrip('@')}",
                    "discoverable": "eq.true",
                    "select": "id",
                },
            )
        r.raise_for_status()
        rows = r.json()
        return rows[0]["id"] if rows else None

    # ── access requests + blocking ────────────────────────────────────────

    async def request_access(self, requester_id: str, folder_id: str, role: str) -> dict:
        share = await self.get_share(folder_id)
        if not share:
            raise DeviceNotFound(folder_id)
        if share["owner_id"] == requester_id:
            raise GrantError("you own this folder")
        if role not in ("viewer", "editor", "manager"):
            raise GrantError("invalid role")
        r = await self._client.get(
            "/access_requests",
            params={
                "folder_id": f"eq.{folder_id}",
                "requester_id": f"eq.{requester_id}",
                "status": "eq.pending",
            },
        )
        r.raise_for_status()
        if r.json():
            raise GrantError("request already pending")
        r = await self._client.post(
            "/access_requests",
            json={"requester_id": requester_id, "folder_id": folder_id, "role": role},
        )
        r.raise_for_status()
        return r.json()[0]

    async def list_access_requests(self, user_id: str, direction: str) -> list[dict]:
        select = ("*,shared_folders!inner(label,device_id,owner_id,devices(name,revoked_at)),"
                  "profiles!access_requests_requester_id_fkey(email)")
        if direction == "incoming":
            params = {"select": select, "shared_folders.owner_id": f"eq.{user_id}"}
        else:
            params = {"select": select, "requester_id": f"eq.{user_id}"}
        r = await self._client.get("/access_requests", params=params)
        r.raise_for_status()
        out = []
        for row in r.json():
            s = row.get("shared_folders") or {}
            if (s.get("devices") or {}).get("revoked_at"):
                continue  # dead devices show nothing
            out.append({
                **{k: row.get(k) for k in ("id", "requester_id", "folder_id",
                                           "role", "status", "created_at")},
                "folder_label": s.get("label", ""),
                "device_name": (s.get("devices") or {}).get("name", ""),
                "owner_id": s.get("owner_id"),
                "requester_email": (row.get("profiles") or {}).get("email"),
            })
        return sorted(out, key=lambda x: x["created_at"] or "", reverse=True)

    async def resolve_access_request(
        self, owner_id: str, request_id: str, approve: bool, permissions: int
    ) -> dict:
        r = await self._client.get(
            "/access_requests", params={"id": f"eq.{request_id}"})
        r.raise_for_status()
        rows = r.json()
        if not rows:
            raise DeviceNotFound(request_id)
        req = rows[0]
        share = await self.get_share(req["folder_id"])
        if not share or share["owner_id"] != owner_id:
            raise GrantError("only the folder owner can resolve requests")
        if req["status"] != "pending":
            raise GrantError("request already resolved")
        r = await self._client.patch(
            "/access_requests",
            params={"id": f"eq.{request_id}"},
            json={"status": "approved" if approve else "denied",
                  "resolved_at": _now().isoformat()},
        )
        r.raise_for_status()
        if approve:
            await self.add_grant(req["folder_id"], req["requester_id"],
                                 permissions, owner_id)
        return req

    async def block_user(self, blocker_id: str, subject_id: str) -> None:
        if subject_id == blocker_id:
            raise GrantError("cannot block yourself")
        r = await self._client.post(
            "/blocked_users",
            headers={"Prefer": "return=minimal,resolution=merge-duplicates"},
            json={"blocker_id": blocker_id, "blocked_id": subject_id},
        )
        r.raise_for_status()

    async def unblock_user(self, blocker_id: str, subject_id: str) -> None:
        r = await self._client.delete(
            "/blocked_users",
            params={"blocker_id": f"eq.{blocker_id}",
                    "blocked_id": f"eq.{subject_id}"},
        )
        r.raise_for_status()

    async def list_blocked(self, blocker_id: str) -> list[dict]:
        r = await self._client.get(
            "/blocked_users",
            params={
                "blocker_id": f"eq.{blocker_id}",
                "select": "blocked_id,profiles!blocked_users_blocked_id_fkey(email)",
            },
        )
        r.raise_for_status()
        return [{"user_id": row["blocked_id"],
                 "email": (row.get("profiles") or {}).get("email")}
                for row in r.json()]

    # ── offline send queue ──────────────────────────────────────────────
    async def queue_pending_send(
        self, owner_id: str, src_device_id: str, dst_device_id: str,
        src_path: str, name: str, dst_path: str | None = None
    ) -> dict:
        r = await self._client.post(
            "/pending_sends",
            json={"owner_id": owner_id, "src_device_id": src_device_id,
                  "dst_device_id": dst_device_id, "src_path": src_path,
                  "name": name, "dst_path": dst_path},
        )
        r.raise_for_status()
        return r.json()[0]

    async def list_pending_sends(self, owner_id: str) -> list[dict]:
        r = await self._client.get(
            "/pending_sends",
            params={"owner_id": f"eq.{owner_id}",
                    "select": "id,src_device_id,dst_device_id,src_path,dst_path,"
                              "name,status,error,created_at,delivered_at,transfer_id",
                    "order": "created_at.desc"},
        )
        r.raise_for_status()
        return r.json()

    async def pending_sends_touching(self, device_id: str) -> list[dict]:
        r = await self._client.get(
            "/pending_sends",
            params={"status": "eq.queued",
                    "select": "id,owner_id,src_device_id,dst_device_id,src_path,"
                              "dst_path,name",
                    "or": f"(src_device_id.eq.{device_id},"
                          f"dst_device_id.eq.{device_id})"},
        )
        r.raise_for_status()
        return r.json()

    async def set_pending_send_transfer(self, send_id: str, transfer_id: str) -> None:
        r = await self._client.patch(
            "/pending_sends", params={"id": f"eq.{send_id}"},
            headers={"Prefer": "return=minimal"},
            json={"transfer_id": transfer_id, "status": "delivering"},
        )
        r.raise_for_status()

    async def finish_pending_send(
        self, send_id: str, ok: bool, error: str | None = None
    ) -> None:
        from datetime import datetime, timezone
        body: dict = {"status": "done" if ok else "failed", "error": error}
        if ok:
            body["delivered_at"] = datetime.now(timezone.utc).isoformat()
        r = await self._client.patch(
            "/pending_sends", params={"id": f"eq.{send_id}"},
            headers={"Prefer": "return=minimal"}, json=body,
        )
        r.raise_for_status()

    async def delete_pending_send(self, owner_id: str, send_id: str) -> bool:
        r = await self._client.delete(
            "/pending_sends",
            params={"id": f"eq.{send_id}", "owner_id": f"eq.{owner_id}"},
            headers={"Prefer": "return=representation"},
        )
        r.raise_for_status()
        return bool(r.json())

    # ── public share links ──────────────────────────────────────────────
    async def create_share_link(
        self, owner_id: str, device_id: str, path: str,
        expires_at, password_hash: str | None, one_time: bool = False
    ) -> dict:
        r = await self._client.post(
            "/share_links",
            json={"owner_id": owner_id, "device_id": device_id, "path": path,
                  "expires_at": expires_at, "password_hash": password_hash,
                  "one_time": one_time},
        )
        r.raise_for_status()
        return r.json()[0]

    async def get_share_link(self, link_id: str) -> dict | None:
        r = await self._client.get(
            "/share_links", params={"id": f"eq.{link_id}"},
        )
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def list_share_links(self, owner_id: str) -> list[dict]:
        r = await self._client.get(
            "/share_links",
            params={"owner_id": f"eq.{owner_id}",
                    "select": "id,device_id,path,expires_at,one_time,downloads,created_at",
                    "order": "created_at.desc"},
        )
        r.raise_for_status()
        return r.json()

    async def bump_share_link_downloads(self, link_id: str) -> None:
        # PostgREST can't increment atomically without an RPC — read+write
        # is fine at this traffic level
        row = await self.get_share_link(link_id)
        if row is None:
            return
        r = await self._client.patch(
            "/share_links", params={"id": f"eq.{link_id}"},
            headers={"Prefer": "return=minimal"},
            json={"downloads": (row.get("downloads") or 0) + 1},
        )
        r.raise_for_status()

    async def delete_share_link(self, owner_id: str, link_id: str) -> bool:
        r = await self._client.delete(
            "/share_links",
            params={"id": f"eq.{link_id}", "owner_id": f"eq.{owner_id}"},
            headers={"Prefer": "return=representation"},
        )
        r.raise_for_status()
        return bool(r.json())

    # ── scheduled AI automations ────────────────────────────────────────
    async def create_schedule(
        self, owner_id: str, prompt: str, plan: list[dict],
        interval_minutes: int, next_run_at
    ) -> dict:
        r = await self._client.post(
            "/schedules",
            json={"owner_id": owner_id, "prompt": prompt, "plan": plan,
                  "interval_minutes": interval_minutes,
                  "next_run_at": next_run_at},
        )
        r.raise_for_status()
        return r.json()[0]

    async def list_schedules(self, owner_id: str) -> list[dict]:
        r = await self._client.get(
            "/schedules",
            params={"owner_id": f"eq.{owner_id}",
                    "order": "created_at.desc"},
        )
        r.raise_for_status()
        return r.json()

    async def due_schedules(self) -> list[dict]:
        from datetime import datetime, timezone
        r = await self._client.get(
            "/schedules",
            params={"enabled": "eq.true",
                    "next_run_at": f"lte.{datetime.now(timezone.utc).isoformat()}"},
        )
        r.raise_for_status()
        return r.json()

    async def update_schedule_after_run(
        self, schedule_id: str, next_run_at, last_result: str
    ) -> None:
        from datetime import datetime, timezone
        r = await self._client.patch(
            "/schedules", params={"id": f"eq.{schedule_id}"},
            headers={"Prefer": "return=minimal"},
            json={"last_run_at": datetime.now(timezone.utc).isoformat(),
                  "next_run_at": next_run_at, "last_result": last_result},
        )
        r.raise_for_status()

    async def set_schedule_enabled(
        self, owner_id: str, schedule_id: str, enabled: bool) -> bool:
        r = await self._client.patch(
            "/schedules",
            params={"id": f"eq.{schedule_id}", "owner_id": f"eq.{owner_id}"},
            headers={"Prefer": "return=representation"},
            json={"enabled": enabled},
        )
        r.raise_for_status()
        return bool(r.json())

    async def delete_schedule(self, owner_id: str, schedule_id: str) -> bool:
        r = await self._client.delete(
            "/schedules",
            params={"id": f"eq.{schedule_id}", "owner_id": f"eq.{owner_id}"},
            headers={"Prefer": "return=representation"},
        )
        r.raise_for_status()
        return bool(r.json())

    # ── transfer history ────────────────────────────────────────────────
    async def record_transfer(
        self, transfer_id: str, owner_id: str, name: str, *,
        src_device_id: str | None = None, dst_device_id: str | None = None,
        dst_name: str | None = None, mode: str = "relay", status: str = "active",
        dst_owner_id: str | None = None, src_name: str | None = None
    ) -> dict:
        r = await self._client.post(
            "/transfer_history",
            json={"id": transfer_id, "owner_id": owner_id, "name": name,
                  "src_device_id": src_device_id,
                  "dst_device_id": dst_device_id, "dst_name": dst_name,
                  "dst_owner_id": dst_owner_id, "src_name": src_name,
                  "mode": mode, "status": status},
        )
        r.raise_for_status()
        return r.json()[0]

    async def update_transfer(
        self, transfer_id: str, *, status: str | None = None,
        received: int | None = None, size: int | None = None,
        error: str | None = None
    ) -> None:
        from datetime import datetime, timezone
        body = {k: v for k, v in (("status", status), ("received", received),
                                  ("size", size), ("error", error))
                if v is not None}
        if not body:
            return
        body["updated_at"] = datetime.now(timezone.utc).isoformat()
        r = await self._client.patch(
            "/transfer_history", params={"id": f"eq.{transfer_id}"},
            headers={"Prefer": "return=minimal"}, json=body,
        )
        r.raise_for_status()

    async def list_transfer_history(
        self, owner_id: str, limit: int = 100) -> list[dict]:
        # sends I initiated AND transfers where my devices received
        r = await self._client.get(
            "/transfer_history",
            params={"or": f"(owner_id.eq.{owner_id},dst_owner_id.eq.{owner_id})",
                    "order": "created_at.desc", "limit": str(limit)},
        )
        r.raise_for_status()
        return r.json()

    async def fail_stale_transfers(
        self, older_than_s: float, exclude: set[str]) -> int:
        """Starting/active rows with no live session — the process that
        tracked them died (deploy/restart) and left them hanging."""
        from datetime import datetime, timedelta, timezone
        cutoff = (datetime.now(timezone.utc)
                  - timedelta(seconds=older_than_s)).isoformat()
        r = await self._client.get(
            "/transfer_history",
            params={"status": "in.(starting,active)",
                    "created_at": f"lt.{cutoff}", "select": "id"},
        )
        r.raise_for_status()
        stale = [row["id"] for row in r.json() if row["id"] not in exclude]
        if not stale:
            return 0
        r = await self._client.patch(
            "/transfer_history",
            params={"id": f"in.({','.join(stale)})"},
            json={"status": "failed", "error": "interrupted — connection lost",
                  "updated_at": datetime.now(timezone.utc).isoformat()},
        )
        r.raise_for_status()
        return len(stale)

    async def clear_transfer_history(self, owner_id: str) -> int:
        r = await self._client.delete(
            "/transfer_history",
            params={"owner_id": f"eq.{owner_id}"},
            headers={"Prefer": "return=representation"},
        )
        r.raise_for_status()
        return len(r.json())


    # ── screen-share consent sessions ────────────────────────────────────

    async def request_screen_session(
        self, viewer_id: str, viewer_email: str | None,
        owner_id: str, device_id: str, device_name: str,
        kind: str = "request") -> dict:
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        # a live session for this pair+device is reusable — rejoin instead
        # of re-asking; a pending one just gets re-polled
        r = await self._client.get(
            "/screen_sessions",
            params={"viewer_id": f"eq.{viewer_id}",
                    "device_id": f"eq.{device_id}",
                    "status": "eq.active",
                    "or": f"(expires_at.is.null,expires_at.gt.{now})"},
        )
        r.raise_for_status()
        if r.json():
            return r.json()[0]
        r = await self._client.get(
            "/screen_sessions",
            params={"viewer_id": f"eq.{viewer_id}",
                    "device_id": f"eq.{device_id}",
                    "kind": f"eq.{kind}",
                    "status": "eq.pending"},
        )
        r.raise_for_status()
        if r.json():
            return r.json()[0]
        r = await self._client.post(
            "/screen_sessions",
            json={"viewer_id": viewer_id, "viewer_email": viewer_email,
                  "owner_id": owner_id, "device_id": device_id,
                  "device_name": device_name, "kind": kind},
        )
        r.raise_for_status()
        return r.json()[0]

    async def request_control(
        self, viewer_id: str, session_id: str) -> dict | None:
        r = await self._client.patch(
            "/screen_sessions",
            params={"id": f"eq.{session_id}", "viewer_id": f"eq.{viewer_id}",
                    "status": "eq.active",
                    "control": "in.(none,denied)"},
            headers={"Prefer": "return=representation"},
            json={"control": "pending"},
        )
        r.raise_for_status()
        rows = r.json()
        if rows:
            return rows[0]
        s = await self.get_screen_session(session_id)
        # already granted is a valid "yes" — stale writes aren't
        return s if s and s["control"] == "granted" else None

    async def respond_control(
        self, owner_id: str, session_id: str, approve: bool) -> dict | None:
        r = await self._client.patch(
            "/screen_sessions",
            params={"id": f"eq.{session_id}", "owner_id": f"eq.{owner_id}",
                    "control": "eq.pending"},
            headers={"Prefer": "return=representation"},
            json={"control": "granted" if approve else "denied"},
        )
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def get_screen_session(self, session_id: str) -> dict | None:
        r = await self._client.get(
            "/screen_sessions", params={"id": f"eq.{session_id}"})
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def list_screen_sessions(self, user_id: str) -> list[dict]:
        r = await self._client.get(
            "/screen_sessions",
            params={"or": f"(viewer_id.eq.{user_id},owner_id.eq.{user_id})",
                    "status": "in.(pending,active)",
                    "order": "created_at.desc", "limit": "50"},
        )
        r.raise_for_status()
        return r.json()

    async def respond_screen_session(
        self, user_id: str, session_id: str, approve: bool,
        ttl_s: float) -> bool:
        from datetime import datetime, timedelta, timezone
        s = await self.get_screen_session(session_id)
        if not s or s["status"] != "pending":
            return False
        # consent comes from the side that did NOT initiate: requests get
        # answered by the owner, offers by the intended viewer
        consenter = s["owner_id"] if s.get("kind") != "offer" else s["viewer_id"]
        if consenter != user_id:
            return False
        now = datetime.now(timezone.utc)
        body: dict = {"responded_at": now.isoformat()}
        if approve:
            body["status"] = "active"
            body["expires_at"] = (now + timedelta(seconds=ttl_s)).isoformat()
        else:
            body["status"] = "denied"
        r = await self._client.patch(
            "/screen_sessions",
            params={"id": f"eq.{session_id}", "status": "eq.pending"},
            headers={"Prefer": "return=representation"}, json=body,
        )
        r.raise_for_status()
        return len(r.json()) == 1

    async def end_screen_session(self, session_id: str, by_owner: bool) -> bool:
        from datetime import datetime, timezone
        r = await self._client.patch(
            "/screen_sessions",
            params={"id": f"eq.{session_id}",
                    "status": "in.(pending,active)"},
            headers={"Prefer": "return=representation"},
            json={"status": "revoked" if by_owner else "ended",
                  "ended_at": datetime.now(timezone.utc).isoformat()},
        )
        r.raise_for_status()
        return len(r.json()) == 1

    async def active_screen_session(
        self, viewer_id: str, device_id: str,
        session_id: str | None = None) -> dict | None:
        from datetime import datetime, timezone
        params = {"viewer_id": f"eq.{viewer_id}",
                  "device_id": f"eq.{device_id}",
                  "status": "eq.active",
                  "or": "(expires_at.is.null,expires_at.gt.%s)" % (
                      datetime.now(timezone.utc).isoformat())}
        if session_id:
            params["id"] = f"eq.{session_id}"
        r = await self._client.get("/screen_sessions", params=params)
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def expire_screen_sessions(self, pending_ttl: float = 300) -> int:
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        pend_cut = (now - timedelta(seconds=pending_ttl)).isoformat()
        n = 0
        for params in (
            {"status": "eq.pending", "created_at": f"lt.{pend_cut}"},
            {"status": "eq.active", "expires_at": f"lte.{now.isoformat()}"},
        ):
            r = await self._client.patch(
                "/screen_sessions", params=params,
                headers={"Prefer": "return=representation"},
                json={"status": "expired",
                      "ended_at": now.isoformat()},
            )
            r.raise_for_status()
            n += len(r.json())
        return n

    # ── web devices + staged sends ──

    async def register_web_device(
        self, owner_id: str, client_id: str, name: str, platform: str
    ) -> DeviceResponse:
        # partial unique index can't drive PostgREST upserts — query first
        r = await self._client.get(
            "/devices",
            params={"owner_id": f"eq.{owner_id}",
                    "web_client_id": f"eq.{client_id}"})
        r.raise_for_status()
        rows = r.json()
        if rows:
            r = await self._client.patch(
                "/devices", params={"id": f"eq.{rows[0]['id']}"},
                json={"name": name, "status": "online",
                      "last_seen_at": _now().isoformat()})
            r.raise_for_status()
            return DeviceResponse(**r.json()[0])
        r = await self._client.post(
            "/devices",
            json={"owner_id": owner_id, "name": name,
                  "platform": platform, "agent_version": "web",
                  "web_client_id": client_id, "status": "online"})
        r.raise_for_status()
        return DeviceResponse(**r.json()[0])

    def _send_row(self, r: dict) -> dict:
        fu = r.get("from") or {}
        tu = r.get("to") or {}
        return {
            "id": r["id"], "from_user": r["from_user"],
            "to_user": r["to_user"], "to_device_id": r.get("to_device_id"),
            "name": r["name"], "size": r["size"],
            "sha256": r.get("sha256"), "status": r["status"],
            "created_at": r["created_at"],
            "delivered_at": r.get("delivered_at"),
            "expires_at": r.get("expires_at"),
            "from_email": fu.get("email"), "to_email": tu.get("email"),
        }

    _SEND_SEL = ("*,from:profiles!web_sends_from_user_fkey(email),"
                 "to:profiles!web_sends_to_user_fkey(email)")

    async def create_web_send(
        self, from_user: str, to_user: str, to_device_id: str | None,
        name: str, size: int, sha256: str, expires_at,
    ) -> dict:
        r = await self._client.post(
            "/web_sends",
            params={"select": self._SEND_SEL},
            json={"from_user": from_user, "to_user": to_user,
                  "to_device_id": to_device_id, "name": name,
                  "size": size, "sha256": sha256,
                  "expires_at": expires_at.isoformat() if expires_at else None})
        r.raise_for_status()
        return self._send_row(r.json()[0])

    async def list_web_sends(self, user_id: str) -> list[dict]:
        r = await self._client.get(
            "/web_sends",
            params={"or": f"(from_user.eq.{user_id},to_user.eq.{user_id})",
                    "select": self._SEND_SEL,
                    "order": "created_at.desc", "limit": "100"})
        r.raise_for_status()
        return [self._send_row(x) for x in r.json()]

    async def get_web_send(self, send_id: str) -> dict | None:
        r = await self._client.get(
            "/web_sends",
            params={"id": f"eq.{send_id}", "select": self._SEND_SEL})
        r.raise_for_status()
        rows = r.json()
        return self._send_row(rows[0]) if rows else None

    async def update_web_send(self, send_id: str, **fields) -> dict | None:
        r = await self._client.patch(
            "/web_sends", params={"id": f"eq.{send_id}",
                                   "select": self._SEND_SEL},
            json=fields)
        r.raise_for_status()
        rows = r.json()
        return self._send_row(rows[0]) if rows else None

    async def delete_web_send(self, send_id: str) -> bool:
        r = await self._client.delete(
            "/web_sends", params={"id": f"eq.{send_id}"},
            headers={"Prefer": "return=representation"})
        r.raise_for_status()
        return bool(r.json())

    async def expire_web_sends(self) -> list[str]:
        now = _now().isoformat()
        r = await self._client.patch(
            "/web_sends",
            params={"status": "eq.waiting", "expires_at": f"lte.{now}",
                    "select": "id"},
            json={"status": "expired"})
        r.raise_for_status()
        return [row["id"] for row in r.json()]

    async def web_contacts(self, user_id: str) -> list[dict]:
        ids: set[str] = set()
        # owners of shares granted to me
        r = await self._client.get(
            "/folder_permissions",
            params={"subject_user_id": f"eq.{user_id}",
                    "select": "shared_folders(owner_id)"})
        r.raise_for_status()
        for g in r.json():
            s = g.get("shared_folders")
            if s:
                ids.add(s["owner_id"])
        # grantees of my shares
        r = await self._client.get(
            "/shared_folders",
            params={"owner_id": f"eq.{user_id}",
                    "select": "folder_permissions(subject_user_id)"})
        r.raise_for_status()
        for s in r.json():
            for g in s.get("folder_permissions") or []:
                ids.add(g["subject_user_id"])
        ids.discard(user_id)
        if not ids:
            return []
        joined = ",".join(ids)
        prof = await self._client.get(
            "/profiles", params={"id": f"in.({joined})",
                                  "select": "id,email"})
        prof.raise_for_status()
        emails = {p["id"]: p["email"] for p in prof.json()}
        dev = await self._client.get(
            "/devices",
            params={"owner_id": f"in.({joined})",
                    "platform": "eq.web", "revoked_at": "is.null",
                    "select": "id,owner_id,name,platform"})
        dev.raise_for_status()
        devs_by: dict[str, list[dict]] = {}
        for d in dev.json():
            devs_by.setdefault(d["owner_id"], []).append(
                {"id": d["id"], "name": d["name"], "platform": d["platform"]})
        return [{"user_id": uid, "email": emails.get(uid),
                 "devices": devs_by.get(uid, [])} for uid in sorted(ids)]

    async def get_email(self, user_id: str) -> str | None:
        r = await self._client.get(
            "/profiles", params={"id": f"eq.{user_id}", "select": "email"})
        r.raise_for_status()
        rows = r.json()
        return rows[0]["email"] if rows else None
