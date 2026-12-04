"""AI assistant conversation history — server-side chat store so
conversations follow the account instead of living in browser
localStorage. The frontend owns the message shape; the row is opaque.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, current_auth, get_device_store
from app.services.device_registry import DeviceStore

router = APIRouter(tags=["chats"])

MAX_CHATS = 50


class ChatSyncBody(BaseModel):
    # the whole list the client holds — newest first, capped
    convs: list[dict] = Field(max_length=MAX_CHATS)


@router.get("/ai/chats")
async def list_chats(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"convs": await store.list_ai_chats(auth.user_id)}


@router.put("/ai/chats")
async def sync_chats(
    body: ChatSyncBody,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    n = await store.put_ai_chats(auth.user_id, body.convs)
    return {"saved": n}
