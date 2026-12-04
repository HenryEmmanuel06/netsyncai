"""Shared clipboard — a cross-device snippet history per user.

Paste on the desktop, copy on the phone: items are a list (newest or
pinned first), each editable, pinnable, deletable.
"""

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, current_auth, get_device_store
from app.errors import http_404, http_422
from app.services.device_registry import DeviceStore

router = APIRouter(tags=["clipboard"])

MAX_CLIP = 64 * 1024   # 64 KiB of text is plenty for a paste buffer


class ClipboardCreate(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_CLIP)


class ClipboardPatch(BaseModel):
    content: str | None = Field(default=None, min_length=1,
                                max_length=MAX_CLIP)
    pinned: bool | None = None


@router.get("/clipboard")
async def list_clipboard(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"items": await store.list_clipboard(auth.user_id)}


@router.post("/clipboard", status_code=201)
async def create_clipboard_item(
    body: ClipboardCreate,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return await store.create_clipboard_item(auth.user_id, body.content)


@router.patch("/clipboard/{item_id}")
async def update_clipboard_item(
    item_id: str,
    body: ClipboardPatch,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if body.content is None and body.pinned is None:
        raise http_422("nothing to update")
    row = await store.update_clipboard_item(
        auth.user_id, item_id, body.model_dump(exclude_none=True))
    if row is None:
        raise http_404("clipboard item not found")
    return row


@router.delete("/clipboard/{item_id}", status_code=204)
async def delete_clipboard_item(
    item_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not await store.delete_clipboard_item(auth.user_id, item_id):
        raise http_404("clipboard item not found")
    return Response(status_code=204)
