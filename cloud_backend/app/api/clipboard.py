"""Shared clipboard — one live slot per user across all their devices.

Paste on the desktop, copy on the phone (or vice-versa): the slot is a
single row keyed by user_id, overwritten on every save.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, current_auth, get_device_store
from app.services.device_registry import DeviceStore

router = APIRouter(tags=["clipboard"])

MAX_CLIP = 64 * 1024   # 64 KiB of text is plenty for a paste buffer


class ClipboardBody(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_CLIP)


@router.get("/clipboard")
async def get_clipboard(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    row = await store.get_clipboard(auth.user_id)
    return {"content": (row or {}).get("content", ""),
            "updated_at": (row or {}).get("updated_at")}


@router.put("/clipboard")
async def put_clipboard(
    body: ClipboardBody,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    row = await store.set_clipboard(auth.user_id, body.content)
    return {"content": row["content"], "updated_at": row.get("updated_at")}
