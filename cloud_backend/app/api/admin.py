"""Admin-only observability — site-wide usage counters + user list.

Reads aggregate over every account; gated by the admin_users table.
"""

from fastapi import APIRouter, Depends

from app.api.deps import AuthContext, admin_auth, get_device_store
from app.services.device_registry import DeviceStore

router = APIRouter(tags=["admin"])


@router.get("/admin/overview")
async def admin_overview(
    auth: AuthContext = Depends(admin_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return await store.admin_overview()


@router.get("/admin/users")
async def admin_users(
    auth: AuthContext = Depends(admin_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"users": await store.admin_users()}


@router.get("/admin/devices")
async def admin_devices(
    auth: AuthContext = Depends(admin_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"devices": await store.admin_devices()}


@router.get("/admin/activity")
async def admin_activity(
    limit: int = 100,
    auth: AuthContext = Depends(admin_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"activity": await store.admin_activity(min(limit, 300))}
