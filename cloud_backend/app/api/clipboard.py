"""Shared clipboard — a cross-device snippet history per user.

Paste on the desktop, copy on the phone: items are a list (newest or
pinned first), each editable, pinnable, deletable.

Sharing: an owner grants another account 'viewer' (read + copy) or
'editor' (everything) access to their whole clipboard. Item routes take
an optional ?owner=<id> — without it they act on the caller's own list.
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


class ShareBody(BaseModel):
    email: str = Field(min_length=3)
    access: str = Field(default="viewer", pattern="^(viewer|editor)$")


async def _scope(store: DeviceStore, auth: AuthContext,
                 owner: str | None) -> tuple[str, str]:
    """(clipboard owner's user_id, caller's access) — no owner param
    means the caller's own clipboard with full rights."""
    if not owner or owner == auth.user_id:
        return auth.user_id, "owner"
    share = await store.get_clipboard_share(owner, auth.user_id)
    if not share:
        raise http_404("that account doesn't share a clipboard with you")
    return owner, share["access"]


# ── grants ─────────────────────────────────────────────────────────────
# literal routes must be declared before /clipboard/{item_id}

@router.get("/clipboard/shares")
async def list_shares(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """granting = who sees my clipboard; receiving = clipboards I see."""
    granting, receiving = (
        await store.list_clipboard_shares_for(auth.user_id),
        await store.list_clipboard_shares_to(auth.user_id),
    )
    return {"granting": granting, "receiving": receiving}


@router.post("/clipboard/shares", status_code=201)
async def create_share(
    body: ShareBody,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    subject = await store.resolve_user(body.email)
    if not subject:
        raise http_422("no account matches that email or handle")
    if subject == auth.user_id:
        raise http_422("that's your own clipboard")
    if await store.get_clipboard_share(auth.user_id, subject):
        raise http_422("already shared — change their access instead")
    return await store.upsert_clipboard_share(
        auth.user_id, subject, body.access)


class SharePatch(BaseModel):
    access: str = Field(pattern="^(viewer|editor)$")


@router.patch("/clipboard/shares/{share_id}")
async def update_share(
    share_id: str,
    body: SharePatch,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    row = await store.update_clipboard_share(
        auth.user_id, share_id, body.access)
    if row is None:
        raise http_404("grant not found")
    return row


@router.delete("/clipboard/shares/{share_id}", status_code=204)
async def delete_share(
    share_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not await store.delete_clipboard_share(auth.user_id, share_id):
        raise http_404("grant not found")
    return Response(status_code=204)


# ── items (own or shared clipboard via ?owner=) ───────────────────────

@router.get("/clipboard")
async def list_clipboard(
    owner: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    owner_id, access = await _scope(store, auth, owner)
    return {"items": await store.list_clipboard(owner_id),
            "access": access}


@router.post("/clipboard", status_code=201)
async def create_clipboard_item(
    body: ClipboardCreate,
    owner: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    owner_id, access = await _scope(store, auth, owner)
    if access == "viewer":
        raise http_422("you have view access to this clipboard — "
                       "ask its owner for editor access")
    return await store.create_clipboard_item(owner_id, body.content)


@router.patch("/clipboard/{item_id}")
async def update_clipboard_item(
    item_id: str,
    body: ClipboardPatch,
    owner: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if body.content is None and body.pinned is None:
        raise http_422("nothing to update")
    owner_id, access = await _scope(store, auth, owner)
    if access == "viewer":
        raise http_422("you have view access to this clipboard — "
                       "ask its owner for editor access")
    row = await store.update_clipboard_item(
        owner_id, item_id, body.model_dump(exclude_none=True))
    if row is None:
        raise http_404("clipboard item not found")
    return row


@router.delete("/clipboard/{item_id}", status_code=204)
async def delete_clipboard_item(
    item_id: str,
    owner: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    owner_id, access = await _scope(store, auth, owner)
    if access == "viewer":
        raise http_422("you have view access to this clipboard — "
                       "ask its owner for editor access")
    if not await store.delete_clipboard_item(owner_id, item_id):
        raise http_404("clipboard item not found")
    return Response(status_code=204)
