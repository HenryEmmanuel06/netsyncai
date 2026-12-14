"""Admin gate + platform-wide analytics."""
import pytest

pytestmark = pytest.mark.asyncio

TEST_USER = "11111111-1111-1111-1111-111111111111"
TEST_EMAIL = f"{TEST_USER[:8]}@example.com"


def _become_admin():
    from app.api import deps
    deps._memory_store._admins = {TEST_EMAIL}


async def test_admin_routes_reject_non_admins(client, auth_headers):
    r = await client.get("/api/v1/admin/overview", headers=auth_headers)
    assert r.status_code == 403
    r = await client.get("/api/v1/admin/users", headers=auth_headers)
    assert r.status_code == 403


async def test_admin_gate_does_not_leak_to_other_users(
        client, other_auth_headers):
    _become_admin()
    r = await client.get("/api/v1/admin/overview",
                         headers=other_auth_headers)
    assert r.status_code == 403


async def test_me_preferences_reports_admin_flag(client, auth_headers):
    r = await client.get("/api/v1/me/preferences", headers=auth_headers)
    assert r.json()["is_admin"] is False
    _become_admin()
    r = await client.get("/api/v1/me/preferences", headers=auth_headers)
    assert r.json()["is_admin"] is True


async def test_admin_overview_and_users(client, auth_headers):
    _become_admin()
    await client.post("/api/v1/devices", headers=auth_headers, json={
        "name": "Laptop", "platform": "windows", "agent_version": "0.4.21"})

    ov = (await client.get("/api/v1/admin/overview",
                           headers=auth_headers)).json()
    assert ov["users"] >= 1 and ov["devices"] >= 1
    for key in ("devices_online", "shared_folders", "access_grants",
                "sync_sessions", "clipboard_items", "ai_chats",
                "activity", "users_online"):
        assert key in ov

    users = (await client.get("/api/v1/admin/users",
                              headers=auth_headers)).json()["users"]
    assert any(u["id"] == TEST_USER for u in users)


async def test_normal_user_routes_unaffected(client, auth_headers):
    assert (await client.get("/api/v1/me/preferences",
                             headers=auth_headers)).status_code == 200


async def test_admin_devices_and_activity(client, auth_headers):
    _become_admin()
    await client.post("/api/v1/devices", headers=auth_headers, json={
        "name": "Office PC", "platform": "windows",
        "agent_version": "0.4.21"})

    devices = (await client.get("/api/v1/admin/devices",
                                headers=auth_headers)).json()["devices"]
    assert devices and devices[0]["owner_email"] == TEST_EMAIL

    r = await client.get("/api/v1/admin/activity?limit=5",
                         headers=auth_headers)
    assert r.status_code == 200
    assert isinstance(r.json()["activity"], list)


async def test_admin_devices_reject_non_admins(client, auth_headers):
    assert (await client.get("/api/v1/admin/devices",
                             headers=auth_headers)).status_code == 403
    assert (await client.get("/api/v1/admin/activity",
                             headers=auth_headers)).status_code == 403
