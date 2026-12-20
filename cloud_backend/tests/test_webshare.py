"""Staged web sends — phone↔phone sharing without an agent."""
import io

import pytest

from app.api.deps import get_device_store


@pytest.mark.anyio
async def test_register_web_device_idempotent(client, auth_headers):
    r1 = await client.post("/api/v1/devices/web", headers=auth_headers,
                           json={"client_id": "c-1", "name": "iPhone · Safari",
                                 "platform": "web"})
    assert r1.status_code == 200
    r2 = await client.post("/api/v1/devices/web", headers=auth_headers,
                           json={"client_id": "c-1", "name": "iPhone · Safari",
                                 "platform": "web"})
    assert r2.status_code == 200
    assert r1.json()["device"]["id"] == r2.json()["device"]["id"]


@pytest.mark.anyio
async def test_send_to_self_device_and_download(client, auth_headers):
    d = await client.post("/api/v1/devices/web", headers=auth_headers,
                          json={"client_id": "c-2", "name": "Android · Chrome",
                                "platform": "web"})
    dev_id = d.json()["device"]["id"]
    r = await client.post(
        f"/api/v1/webshare?to_device_id={dev_id}",
        headers=auth_headers,
        files={"file": ("photo.jpg", io.BytesIO(b"fakejpeg" * 100))})
    assert r.status_code == 200, r.text
    send = r.json()["send"]
    assert send["status"] == "waiting" and send["size"] == 800

    lst = await client.get("/api/v1/webshare", headers=auth_headers)
    assert any(s["id"] == send["id"] for s in lst.json()["incoming"])

    dl = await client.get(f"/api/v1/webshare/{send['id']}/download",
                          headers=auth_headers)
    assert dl.status_code == 200 and dl.content == b"fakejpeg" * 100
    dl2 = await client.get("/api/v1/webshare", headers=auth_headers)
    row = next(s for s in dl2.json()["incoming"] if s["id"] == send["id"])
    assert row["status"] == "delivered"


@pytest.mark.anyio
async def test_send_to_colleague_user(client, auth_headers, other_auth_headers):
    # ensure OTHER_USER's profile row exists (any authed call creates it)
    await client.get("/api/v1/devices", headers=other_auth_headers)
    store = get_device_store()
    # create a share relationship: TEST shares with OTHER
    dev = await store.register_web_device(
        "11111111-1111-1111-1111-111111111111", "c-3", "src PC", "web")
    share = await store.create_shared_folder(
        "11111111-1111-1111-1111-111111111111", dev.id, "Docs", "/docs")
    await store.add_grant(
        share["id"], "22222222-2222-2222-2222-222222222222", 7,
        "11111111-1111-1111-1111-111111111111")

    r = await client.post(
        "/api/v1/webshare?to_user_id=22222222-2222-2222-2222-222222222222",
        headers=auth_headers,
        files={"file": ("notes.txt", io.BytesIO(b"hello colleague"))})
    assert r.status_code == 200, r.text

    # recipient sees it incoming and can download
    lst = await client.get("/api/v1/webshare", headers=other_auth_headers)
    inc = lst.json()["incoming"]
    assert len(inc) == 1 and inc[0]["name"] == "notes.txt"
    dl = await client.get(f"/api/v1/webshare/{inc[0]['id']}/download",
                          headers=other_auth_headers)
    assert dl.content == b"hello colleague"


@pytest.mark.anyio
async def test_send_to_unknown_user_404(client, auth_headers):
    r = await client.post(
        "/api/v1/webshare?to_user_id=99999999-9999-9999-9999-999999999999",
        headers=auth_headers,
        files={"file": ("x.bin", io.BytesIO(b"x"))})
    assert r.status_code == 404


@pytest.mark.anyio
async def test_send_to_any_account_works(client, auth_headers, other_auth_headers):
    # OTHER_USER's profile exists the moment they make any authed call —
    # they don't need to be a share counterpart to receive a send
    await client.get("/api/v1/devices", headers=other_auth_headers)
    r = await client.post(
        "/api/v1/webshare?to_user_id=22222222-2222-2222-2222-222222222222",
        headers=auth_headers,
        files={"file": ("hi.txt", io.BytesIO(b"hello"))})
    assert r.status_code == 200, r.text
    lst = await client.get("/api/v1/webshare", headers=other_auth_headers)
    assert lst.json()["incoming"][0]["name"] == "hi.txt"


@pytest.mark.anyio
async def test_device_scoped_send_hidden_elsewhere(client, auth_headers, other_auth_headers):
    # recipient registers a phone + a desktop browser
    phone = await client.post("/api/v1/devices/web", headers=other_auth_headers,
                              json={"client_id": "web:mobile", "name": "iPhone",
                                    "platform": "web"})
    desk = await client.post("/api/v1/devices/web", headers=other_auth_headers,
                             json={"client_id": "web:desktop", "name": "PC",
                                   "platform": "web"})
    phone_id, desk_id = phone.json()["device"]["id"], desk.json()["device"]["id"]
    # two sends: one scoped to the phone, one to the whole account
    for target in (f"to_device_id={phone_id}", "to_user_id=22222222-2222-2222-2222-222222222222"):
        r = await client.post(f"/api/v1/webshare?{target}", headers=auth_headers,
                              files={"file": ("f.bin", io.BytesIO(b"x"))})
        assert r.status_code == 200, r.text
    # phone view: sees both; desktop view: only the account-level one
    lst = await client.get(f"/api/v1/webshare?device_id={phone_id}",
                           headers=other_auth_headers)
    assert len(lst.json()["incoming"]) == 2
    lst = await client.get(f"/api/v1/webshare?device_id={desk_id}",
                           headers=other_auth_headers)
    inc = lst.json()["incoming"]
    assert len(inc) == 1 and inc[0]["to_device_id"] is None
    # and the scoped send can't be downloaded from the wrong device
    scoped = next(s for s in (await client.get(
        f"/api/v1/webshare?device_id={phone_id}",
        headers=other_auth_headers)).json()["incoming"] if s["to_device_id"])
    dl = await client.get(
        f"/api/v1/webshare/{scoped['id']}/download?device_id={desk_id}",
        headers=other_auth_headers)
    assert dl.status_code == 404
    dl = await client.get(
        f"/api/v1/webshare/{scoped['id']}/download?device_id={phone_id}",
        headers=other_auth_headers)
    assert dl.status_code == 200


@pytest.mark.anyio
async def test_size_cap(client, auth_headers, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "web_send_max_mb", 1)
    d = await client.post("/api/v1/devices/web", headers=auth_headers,
                          json={"client_id": "c-5", "name": "ph", "platform": "web"})
    r = await client.post(
        f"/api/v1/webshare?to_device_id={d.json()['device']['id']}",
        headers=auth_headers,
        files={"file": ("big.bin", io.BytesIO(b"x" * (1024 * 1024 + 1)))})
    assert r.status_code == 422
    # nothing lingers — row and staged file are both gone
    lst = await client.get("/api/v1/webshare", headers=auth_headers)
    assert not lst.json()["outgoing"]


@pytest.mark.anyio
async def test_lookup_resolves_any_account(client, auth_headers, other_auth_headers):
    # other user's browser registers a web device
    await client.post("/api/v1/devices/web", headers=other_auth_headers,
                      json={"client_id": "c-6", "name": "Pixel · Chrome",
                            "platform": "web"})
    # no share relationship needed — any account email resolves
    r = await client.get(
        "/api/v1/webshare/lookup?email=22222222@example.com",
        headers=auth_headers)
    j = r.json()
    assert j["found"] and j["devices"][0]["name"] == "Pixel · Chrome"
    # unknown email → not found
    r = await client.get(
        "/api/v1/webshare/lookup?email=nobody@example.com",
        headers=auth_headers)
    assert r.json() == {"found": False}


@pytest.mark.anyio
async def test_other_user_cannot_download(client, auth_headers, other_auth_headers):
    d = await client.post("/api/v1/devices/web", headers=auth_headers,
                          json={"client_id": "c-4", "name": "my phone",
                                "platform": "web"})
    r = await client.post(
        f"/api/v1/webshare?to_device_id={d.json()['device']['id']}",
        headers=auth_headers,
        files={"file": ("mine.bin", io.BytesIO(b"m"))})
    send_id = r.json()["send"]["id"]
    dl = await client.get(f"/api/v1/webshare/{send_id}/download",
                          headers=other_auth_headers)
    assert dl.status_code == 404
