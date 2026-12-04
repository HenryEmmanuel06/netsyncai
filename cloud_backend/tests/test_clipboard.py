"""Shared clipboard: one slot per user — get/save/overwrite."""

import pytest


@pytest.mark.asyncio
async def test_clipboard_roundtrip(client, auth_headers):
    r = await client.get("/api/v1/clipboard", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["content"] == ""

    r = await client.put("/api/v1/clipboard",
                         json={"content": "hello from the phone"},
                         headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["content"] == "hello from the phone"

    r = await client.get("/api/v1/clipboard", headers=auth_headers)
    assert r.json()["content"] == "hello from the phone"

    # a second save overwrites — it's a clipboard, not a history
    r = await client.put("/api/v1/clipboard",
                         json={"content": "replaced"},
                         headers=auth_headers)
    r = await client.get("/api/v1/clipboard", headers=auth_headers)
    assert r.json()["content"] == "replaced"


@pytest.mark.asyncio
async def test_clipboard_requires_auth(client):
    assert (await client.get("/api/v1/clipboard")).status_code == 401
    assert (await client.put("/api/v1/clipboard",
                             json={"content": "x"})).status_code == 401


@pytest.mark.asyncio
async def test_clipboard_empty_rejected(client, auth_headers):
    r = await client.put("/api/v1/clipboard", json={"content": ""},
                         headers=auth_headers)
    assert r.status_code in (400, 422)
