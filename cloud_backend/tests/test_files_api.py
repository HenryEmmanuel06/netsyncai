import pytest

pytestmark = pytest.mark.asyncio


async def _register(client, headers):
    r = await client.post(
        "/api/v1/devices", json={"name": "File-PC"}, headers=headers
    )
    return r.json()


async def test_browse_offline_device(client, auth_headers):
    dev = await _register(client, auth_headers)
    r = await client.get(
        f"/api/v1/devices/{dev['id']}/browse", headers=auth_headers
    )
    assert r.status_code == 409
    assert "offline" in r.json()["detail"]["error"]


async def test_browse_other_users_device(client, other_auth_headers):
    r = await client.get(
        "/api/v1/devices/any-id/browse", headers=other_auth_headers
    )
    assert r.status_code == 404


async def test_files_endpoints_require_auth(client):
    for method, url in [
        ("get", "/api/v1/devices/x/browse"),
        ("get", "/api/v1/devices/x/search"),
        ("post", "/api/v1/devices/x/rename"),
        ("delete", "/api/v1/devices/x/file?path=a"),
    ]:
        r = await getattr(client, method)(url)
        assert r.status_code == 401


async def test_search_offline(client, auth_headers):
    dev = await _register(client, auth_headers)
    r = await client.get(
        f"/api/v1/devices/{dev['id']}/search?q=x", headers=auth_headers
    )
    assert r.status_code == 409


async def test_convert_rejects_malformed_target(client, auth_headers):
    dev = await _register(client, auth_headers)
    for bad in ("p", "../x", "pdf;rm", "toolongext"):
        r = await client.post(f"/api/v1/devices/{dev['id']}/convert",
                              json={"path": "C:\\a.docx", "to": bad}, headers=auth_headers)
        assert r.status_code == 422, bad


async def test_convert_forwards_target_format(client, auth_headers, monkeypatch):
    from app.api import files

    dev = await _register(client, auth_headers)
    calls = []

    async def fake_authorize(*a, **k):
        return dev, True

    async def fake_dispatch(device_id, tool, args, timeout=30.0):
        calls.append((tool, args))
        return {"name": "a.pptx", "created": "C:\\a.pptx", "size": 1}

    monkeypatch.setattr(files, "_authorize", fake_authorize)
    monkeypatch.setattr(files, "dispatch", fake_dispatch)
    r = await client.post(f"/api/v1/devices/{dev['id']}/convert",
                          json={"path": "C:\\a.pdf", "to": "PPTX"}, headers=auth_headers)
    assert r.status_code == 200
    assert calls == [("convert_document", {"path": "C:\\a.pdf", "to": "pptx",
                                          "_owner_op": True})]


async def test_search_passes_limit_and_truncates(client, auth_headers, monkeypatch):
    from app.api import files

    dev = await _register(client, auth_headers)
    seen = {}

    async def fake_dispatch(device_id, tool, args, timeout=30.0):
        seen.update(args)
        return {"results": [{"name": f"f{i}.txt", "rel_path": f"f{i}.txt",
                             "path": f"C:\\f{i}.txt"} for i in range(20)]}

    monkeypatch.setattr(files, "dispatch", fake_dispatch)
    r = await client.get(f"/api/v1/devices/{dev['id']}/search?q=f&limit=8",
                         headers=auth_headers)
    assert r.status_code == 200
    assert seen["limit"] == 8                 # owner: no over-fetch needed
    assert len(r.json()["results"]) == 8
