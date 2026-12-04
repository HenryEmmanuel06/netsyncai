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


TEST_USER = "11111111-1111-1111-1111-111111111111"
OTHER_USER = "22222222-2222-2222-2222-222222222222"


@pytest.mark.asyncio
async def test_clipboard_sharing(client, auth_headers, other_auth_headers):
    me = (await client.post("/api/v1/clipboard", json={"content": "mine"},
                            headers=auth_headers)).json()

    # no grant yet → 404
    assert (await client.get(f"/api/v1/clipboard?owner={TEST_USER}",
                             headers=other_auth_headers)).status_code == 404

    # grant the other user viewer access (uuid resolves directly)
    r = await client.post("/api/v1/clipboard/shares",
                          json={"email": OTHER_USER, "access": "viewer"},
                          headers=auth_headers)
    assert r.status_code == 201

    # viewer can list + copy but not write
    r = await client.get(f"/api/v1/clipboard?owner={TEST_USER}",
                         headers=other_auth_headers)
    assert r.json()["access"] == "viewer"
    assert [i["id"] for i in r.json()["items"]] == [me["id"]]
    assert (await client.post(f"/api/v1/clipboard?owner={TEST_USER}",
                              json={"content": "intruder"},
                              headers=other_auth_headers)).status_code == 422

    # upgrade to editor → writes allowed on the owner's clipboard
    grants = (await client.get("/api/v1/clipboard/shares",
                               headers=auth_headers)).json()
    sid = grants["granting"][0]["id"]
    await client.patch(f"/api/v1/clipboard/shares/{sid}",
                       json={"access": "editor"}, headers=auth_headers)
    r = await client.post(f"/api/v1/clipboard?owner={TEST_USER}",
                          json={"content": "edited by colleague"},
                          headers=other_auth_headers)
    assert r.status_code == 201

    # revoke → back to 404
    assert (await client.delete(f"/api/v1/clipboard/shares/{sid}",
                                headers=auth_headers)).status_code == 204
    assert (await client.get(f"/api/v1/clipboard?owner={TEST_USER}",
                             headers=other_auth_headers)).status_code == 404


@pytest.mark.asyncio
async def test_clipboard_not_found_and_empty(client, auth_headers):
    assert (await client.patch("/api/v1/clipboard/nope",
                               json={"pinned": True},
                               headers=auth_headers)).status_code == 404
    assert (await client.delete("/api/v1/clipboard/nope",
                                headers=auth_headers)).status_code == 404
    assert (await client.post("/api/v1/clipboard", json={"content": ""},
                              headers=auth_headers)).status_code in (400, 422)
