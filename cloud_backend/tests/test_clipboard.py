"""Shared clipboard: a per-user history list — create/list/pin/edit/delete."""

import pytest


@pytest.mark.asyncio
async def test_clipboard_history(client, auth_headers):
    r = await client.get("/api/v1/clipboard", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["items"] == []

    a = (await client.post("/api/v1/clipboard", json={"content": "first"},
                           headers=auth_headers)).json()
    b = (await client.post("/api/v1/clipboard", json={"content": "second"},
                           headers=auth_headers)).json()
    items = (await client.get("/api/v1/clipboard",
                              headers=auth_headers)).json()["items"]
    assert [i["id"] for i in items] == [b["id"], a["id"]]  # newest first

    # pin the older one → it jumps to the top
    r = await client.patch(f"/api/v1/clipboard/{a['id']}",
                           json={"pinned": True}, headers=auth_headers)
    assert r.json()["pinned"] is True
    items = (await client.get("/api/v1/clipboard",
                              headers=auth_headers)).json()["items"]
    assert items[0]["id"] == a["id"]

    # edit content in place
    r = await client.patch(f"/api/v1/clipboard/{a['id']}",
                           json={"content": "edited"}, headers=auth_headers)
    assert r.json()["content"] == "edited"

    # delete
    assert (await client.delete(f"/api/v1/clipboard/{b['id']}",
                                headers=auth_headers)).status_code == 204
    items = (await client.get("/api/v1/clipboard",
                              headers=auth_headers)).json()["items"]
    assert [i["id"] for i in items] == [a["id"]]


@pytest.mark.asyncio
async def test_clipboard_requires_auth(client):
    assert (await client.get("/api/v1/clipboard")).status_code == 401
    assert (await client.post("/api/v1/clipboard",
                              json={"content": "x"})).status_code == 401
    assert (await client.delete("/api/v1/clipboard/x")).status_code == 401


@pytest.mark.asyncio
async def test_clipboard_not_found_and_empty(client, auth_headers):
    assert (await client.patch("/api/v1/clipboard/nope",
                               json={"pinned": True},
                               headers=auth_headers)).status_code == 404
    assert (await client.delete("/api/v1/clipboard/nope",
                                headers=auth_headers)).status_code == 404
    assert (await client.post("/api/v1/clipboard", json={"content": ""},
                              headers=auth_headers)).status_code in (400, 422)
