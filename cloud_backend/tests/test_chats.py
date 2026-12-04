"""AI chat history — server-side persistence replacing localStorage."""

import pytest


@pytest.mark.asyncio
async def test_chats_roundtrip(client, auth_headers):
    assert (await client.get("/api/v1/ai/chats",
                             headers=auth_headers)).json()["convs"] == []

    convs = [
        {"id": "c1", "title": "first", "at": 2,
         "messages": [{"prompt": "hi"}], "html": "", "chips": {}},
        {"id": "c2", "title": "second", "at": 1,
         "messages": [], "html": "<b>x</b>", "chips": {"m1": {}}},
    ]
    r = await client.put("/api/v1/ai/chats", json={"convs": convs},
                         headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["saved"] == 2

    got = (await client.get("/api/v1/ai/chats",
                            headers=auth_headers)).json()["convs"]
    assert [c["id"] for c in got] == ["c1", "c2"]  # newest first
    assert got[0]["messages"][0]["prompt"] == "hi"

    # second sync replaces wholesale — c2 dropped, c1 edited
    convs = [{"id": "c1", "title": "edited", "at": 2, "messages": []}]
    await client.put("/api/v1/ai/chats", json={"convs": convs},
                     headers=auth_headers)
    got = (await client.get("/api/v1/ai/chats",
                            headers=auth_headers)).json()["convs"]
    assert [c["id"] for c in got] == ["c1"]
    assert got[0]["title"] == "edited"


@pytest.mark.asyncio
async def test_chats_require_auth(client):
    assert (await client.get("/api/v1/ai/chats")).status_code == 401
    assert (await client.put("/api/v1/ai/chats",
                             json={"convs": []})).status_code == 401
