"""AI planner tests — validation is offline; endpoint uses a stubbed plan."""

import pytest

from app.ai.planner import (
    Plan,
    PlanError,
    PlanStep,
    needs_confirmation,
    validate_steps,
)
from app.orchestration.dispatcher import DeviceOffline
from tests.conftest import OTHER_USER

# ── validation ───────────────────────────────────────────────────────────────

def test_valid_plan_passes():
    validate_steps([
        PlanStep(tool="browse_folder", args={"path": "C:\\x"}),
        PlanStep(tool="search_files", args={"query": "q", "limit": 5}),
    ])


def test_unknown_tool_rejected():
    with pytest.raises(PlanError, match="unknown tool"):
        validate_steps([PlanStep(tool="run_shell", args={})])


def test_owner_only_tools_never_plannable():
    for tool in ("add_folder", "remove_folder", "list_local_dirs", "set_folder_access"):
        with pytest.raises(PlanError, match="unknown tool"):
            validate_steps([PlanStep(tool=tool, args={})])


def test_unknown_arg_rejected():
    with pytest.raises(PlanError, match="no arg"):
        validate_steps([
            PlanStep(tool="search_files", args={"query": "x", "evil": 1})
        ])


def test_missing_required_arg():
    with pytest.raises(PlanError, match="missing"):
        validate_steps([PlanStep(tool="rename_file", args={"path": "x"})])


def test_wrong_arg_type():
    with pytest.raises(PlanError, match="must be"):
        validate_steps([
            PlanStep(tool="search_files", args={"query": 1})
        ])


def test_confirmation_detection():
    assert needs_confirmation(Plan(steps=[PlanStep(tool="delete_file", args={"path": "x"})]))
    assert not needs_confirmation(Plan(steps=[PlanStep(tool="browse_folder", args={"path": "x"})]))


# ── endpoint ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_task_without_key_422(client, auth_headers, monkeypatch):
    monkeypatch.setattr("app.ai.planner.settings.gemini_api_key", "")
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "list files"}, headers=auth_headers)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_destructive_plan_needs_confirm(client, auth_headers, monkeypatch):
    from app.ai.planner import Plan, PlanStep

    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[
            PlanStep(device="PC", tool="delete_file", args={"path": "C:\\x"})
        ], summary="delete it")

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    await client.post("/api/v1/devices", json={"name": "PC"}, headers=auth_headers)

    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "delete x"}, headers=auth_headers)
    assert r.json()["needs_confirmation"] is True
    assert r.json()["executed"] is False

    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "delete x", "confirm": True},
                          headers=auth_headers)
    assert r.json()["executed"] is True
    # device is offline → step fails gracefully, not a 500
    assert r.json()["steps"][0]["ok"] is False


@pytest.mark.asyncio
async def test_readonly_plan_executes_immediately(client, auth_headers, monkeypatch):
    from app.ai.planner import Plan, PlanStep

    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[
            PlanStep(device="PC", tool="browse_folder", args={"path": ""})
        ])

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    await client.post("/api/v1/devices", json={"name": "PC"}, headers=auth_headers)

    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "list my roots"}, headers=auth_headers)
    assert r.json()["needs_confirmation"] is False
    assert r.json()["steps"][0]["ok"] is False  # offline, but executed


# ── colleague-device permissions ─────────────────────────────────────────────

async def _share_to_other(client, auth_headers, bits):
    """Owner registers PC + shares C:\\shared\\docs, grants OTHER_USER `bits`."""
    r = await client.post("/api/v1/devices", json={"name": "PC"},
                          headers=auth_headers)
    dev = r.json()
    r = await client.post("/api/v1/sharing", headers=auth_headers, json={
        "device_id": dev["id"], "root_path": r"C:\shared\docs",
        "label": "Docs"})
    folder_id = r.json()["id"]
    await client.post(f"/api/v1/sharing/{folder_id}/grants",
                      headers=auth_headers,
                      json={"subject": OTHER_USER, "permissions": bits})
    return dev["id"]


@pytest.mark.asyncio
async def test_viewer_gets_clear_editor_denial(
    client, auth_headers, other_auth_headers, monkeypatch
):
    """AI steps on a colleague's device honor grant bits — a viewer told
    to rename gets a plain-language refusal, not an opaque failure."""
    await _share_to_other(client, auth_headers, bits=3)  # viewer

    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[PlanStep(
            device="PC", tool="rename_file",
            args={"path": r"C:\shared\docs\a.txt", "new_name": "b.txt"})])

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "rename @a.txt in @Docs", "confirm": True,
                                "mentions": [
                                    {"ref": "@a.txt", "kind": "file",
                                     "device_name": "PC",
                                     "path": r"C:\shared\docs\a.txt",
                                     "access": "viewer"},
                                    {"ref": "@Docs", "kind": "folder",
                                     "device_name": "PC",
                                     "path": r"C:\shared\docs",
                                     "access": "viewer"},
                                ]},
                          headers=other_auth_headers)
    step = r.json()["steps"][0]
    assert step["ok"] is False
    assert "don't have editor access" in step["error"]
    assert "viewer" in step["error"]


@pytest.mark.asyncio
async def test_step_outside_shared_root_denied(
    client, auth_headers, other_auth_headers, monkeypatch
):
    """A path outside every granted root must not reach the agent at all."""
    await _share_to_other(client, auth_headers, bits=3)

    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[PlanStep(
            device="PC", tool="download_file",
            args={"path": r"C:\elsewhere\secret.txt"})])

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "get secret"},
                          headers=other_auth_headers)
    step = r.json()["steps"][0]
    assert step["ok"] is False
    assert "don't have access" in step["error"]


@pytest.mark.asyncio
async def test_step_inside_shared_root_reaches_dispatch(
    client, auth_headers, other_auth_headers, monkeypatch
):
    """A permitted path passes the check — then fails only because the
    test device is offline (dispatch attempted, not denied)."""
    await _share_to_other(client, auth_headers, bits=3)

    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[PlanStep(
            device="PC", tool="download_file",
            args={"path": r"C:\shared\docs\a.txt"})])

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "get a"}, headers=other_auth_headers)
    step = r.json()["steps"][0]
    assert step["ok"] is False
    assert "access" not in (step["error"] or "")


@pytest.mark.asyncio
async def test_sync_control_denied_on_colleague_device(
    client, auth_headers, other_auth_headers, monkeypatch
):
    await _share_to_other(client, auth_headers, bits=1023)  # even managers

    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[PlanStep(
            device="PC", tool="stop_sync", args={"session_id": "s1"})])

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "stop sync", "confirm": True},
                          headers=other_auth_headers)
    step = r.json()["steps"][0]
    assert step["ok"] is False
    assert "only available on your own computers" in step["error"]


def test_scope_to_grants_filters_results():
    from app.api.ai import _scope_to_grants
    roots = [{"root_path": r"C:\shared\docs"}]
    out = _scope_to_grants({"results": [
        {"path": r"C:\shared\docs\a.txt"},
        {"path": r"C:\private\b.txt"},
    ]}, "search_files", roots)
    assert [r["path"] for r in out["results"]] == [r"C:\shared\docs\a.txt"]


def test_resolve_mentions_fills_missing_path():
    """Model dropped the path arg — the @file mention already knows it."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="download_file", args={})]
    resolve_mentions(steps, [
        {"ref": "@HENRY EBONG 2.pdf", "kind": "file",
         "device_name": "PC", "path": r"C:\docs\HENRY EBONG 2.pdf",
         "access": "viewer"},
    ])
    assert steps[0].args["path"] == r"C:\docs\HENRY EBONG 2.pdf"
    assert steps[0].device == "PC"          # device filled too
    validate_steps(steps)                   # now passes required-arg check


def test_resolve_mentions_copy_dst_from_folder():
    """'copy @a.pdf to @Docs' → dst = folder + file name."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="copy_file", args={})]
    resolve_mentions(steps, [
        {"ref": "@a.pdf", "kind": "file", "device_name": "PC",
         "path": r"C:\in\a.pdf", "access": "owner"},
        {"ref": "@Docs", "kind": "folder", "device_name": "PC",
         "path": r"C:\out\Docs", "access": "editor"},
    ])
    assert steps[0].args["src"] == r"C:\in\a.pdf"
    assert steps[0].args["dst"] == r"C:\out\Docs\a.pdf"


def test_guess_query_patterns():
    from app.ai.planner import _guess_query
    assert _guess_query("files named proposals") == "proposals"
    assert _guess_query(
        "show me the list of files that contains ub in @Downloads") == "ub"
    assert _guess_query("find files containing report.pdf") == "report.pdf"
    assert _guess_query("files named foo in @Docs") == "foo"
    assert _guess_query("delete the folder") is None
    # count/list questions extract the type term
    assert _guess_query(
        "@Downloads how many pdfs are in this folder") == "pdfs"
    assert _guess_query("how many pdf files are in Downloads") == "pdf"
    assert _guess_query("count the jpg files on @uche") == "jpg"
    # "files that have X in its name"
    assert _guess_query("list files that have ibeh in its name") == "ibeh"
    assert _guess_query("show files containing draft") == "draft"
    # category words survive as the term (resolve_mentions maps them)
    assert _guess_query("how many document files in @X") == "document"
    assert _guess_query("list only excel files") == "excel"


def test_search_type_word_flips_to_ext():
    """'how many pdfs' → exact ext filter, not a name search."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="search_files", args={})]
    resolve_mentions(steps, [
        {"ref": "@Downloads", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads", "access": "owner"},
    ], "@Downloads how many pdfs are in this folder")
    assert steps[0].args["ext"] == "pdf"
    assert steps[0].args["query"] == ""
    assert steps[0].args["path"] == r"C:\u\Downloads"


def test_model_supplied_plural_type_flips_to_ext():
    """Model wrote query='pdfs' itself — still becomes an ext filter."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="search_files", args={"query": "pdfs"})]
    resolve_mentions(steps, [], "list pdfs")
    assert steps[0].args["ext"] == "pdf"
    assert steps[0].args["query"] == ""


def test_document_category_becomes_exts_marker():
    """'how many document files' → multi-ext backend filter."""
    from app.ai.planner import resolve_mentions, validate_steps
    steps = [PlanStep(tool="search_files", args={})]
    resolve_mentions(steps, [
        {"ref": "@Downloads", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads", "access": "owner"},
    ], "how many document files are in @Downloads")
    assert steps[0].args["_ext_label"] == "document"
    assert ".pdf" in steps[0].args["_exts"]
    assert ".xlsx" in steps[0].args["_exts"]
    assert steps[0].args["query"] == ""
    validate_steps(steps)


def test_guard_rename_preserves_extension():
    from app.api.files import _guard_rename
    from app.orchestration.dispatcher import CommandFailed
    import pytest
    # different ext refused; missing appended; same passes
    with pytest.raises(CommandFailed):
        _guard_rename(r"C:\d\a.pdf", "b.docx")
    assert _guard_rename(r"C:\d\a.pdf", "b") == "b.pdf"
    assert _guard_rename(r"C:\d\a.pdf", "b.pdf") == "b.pdf"
    assert _guard_rename(r"C:\d\a.pdf", "b.PDF") == "b.PDF"
    # extensionless / directory paths aren't constrained here — the
    # agent makes the final call once it knows it's a file
    assert _guard_rename(r"C:\d\noext", "x.txt") == "x.txt"


def test_convert_document_heals_path_and_to():
    """'convert @test.png to jpg' — mention fills path, prompt fills to."""
    from app.ai.planner import resolve_mentions, validate_steps
    steps = [PlanStep(tool="convert_document", args={})]
    resolve_mentions(steps, [
        {"ref": "@test.png", "kind": "file", "device_name": "PC",
         "path": r"C:\pic\test.png", "access": "editor"},
    ], "convert @test.png to jpg")
    assert steps[0].args["path"] == r"C:\pic\test.png"
    assert steps[0].args["to"] == "jpg"
    validate_steps(steps)


def test_convert_save_to_appends_move_on_same_machine():
    """'…and save to @Desktop' on the same device → move_file hop."""
    from app.ai.planner import resolve_mentions, validate_steps
    steps = [PlanStep(tool="convert_document",
                      args={"path": r"C:\pic\a.png", "to": "jpg"})]
    resolve_mentions(steps, [
        {"ref": "@Desktop", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Desktop", "access": "editor"},
    ], "convert @a.png to jpg and save to @Desktop")
    assert len(steps) == 2
    hop = steps[1]
    assert hop.tool == "move_file"
    assert hop.args["src"] == "$prev.out_path"
    assert hop.args["dst"] == r"C:\u\Desktop"
    validate_steps(steps)


def test_convert_save_to_other_machine_appends_send():
    """Destination on another device → send_between hop."""
    from app.ai.planner import resolve_mentions, validate_steps
    steps = [PlanStep(tool="convert_document", device="PC",
                      args={"path": r"C:\pic\a.png", "to": "jpg"})]
    resolve_mentions(steps, [
        {"ref": "@Videos", "kind": "folder", "device_name": "uche",
         "path": r"D:\u\Videos", "access": "editor"},
    ], "convert @a.png to jpg and save to @Videos")
    assert len(steps) == 2
    hop = steps[1]
    assert hop.tool == "send_between"
    assert hop.args["path"] == "$prev.out_path"
    assert hop.args["dest_device"] == "uche"
    assert hop.args["dest_path"] == r"D:\u\Videos"
    validate_steps(steps)


def test_convert_without_save_target_stays_put():
    """No 'save to' → single convert step, unchanged."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="convert_document",
                      args={"path": r"C:\pic\a.png", "to": "jpg"})]
    resolve_mentions(steps, [], "convert @a.png to jpg")
    assert len(steps) == 1


def test_create_folder_name_should_be_phrasing():
    """'the name should be X' appends the name to the parent path."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="create_folder",
                      args={"path": r"C:\u\Downloads"})]
    resolve_mentions(steps, [
        {"ref": "@Downloads", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads", "access": "owner"},
    ], "create a new folder in @Downloads the name should be new ai folder")
    assert steps[0].args["path"].replace("/", "\\").endswith(
        "Downloads\\new ai folder")

    steps = [PlanStep(tool="create_folder",
                      args={"path": r"C:\u\Docs"})]
    resolve_mentions(steps, [], "make a folder in @Docs should be named reports")
    assert steps[0].args["path"].replace("/", "\\").endswith("Docs\\reports")


def test_destination_mention_does_not_scope_search():
    """'copy files with ibeh to @new ai folder' — @folder is the
    DESTINATION; the search must stay device-wide or it finds nothing."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="search_files", args={"query": "ibeh"})]
    resolve_mentions(steps, [
        {"ref": "@new ai folder", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads\new ai folder", "access": "editor"},
    ], "copy any file that contain ibeh and add them to @new ai folder")
    assert "path" not in steps[0].args


def test_literal_ref_arg_swapped_for_path():
    """Model wrote dst='@new ai folder' verbatim — becomes the path."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="copy_file",
                      args={"src": r"C:\a\b.pdf",
                            "dst": "@new ai folder"})]
    resolve_mentions(steps, [
        {"ref": "@new ai folder", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads\new ai folder", "access": "editor"},
    ], "copy @b.pdf to @new ai folder")
    assert steps[0].args["dst"] == r"C:\u\Downloads\new ai folder"


def test_source_folder_still_scopes_search():
    """'files containing ub in @Downloads' — source folder scopes fine."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="search_files", args={"query": "ub"})]
    resolve_mentions(steps, [
        {"ref": "@Downloads", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads", "access": "owner"},
    ], "show me files that contains ub in @Downloads")
    assert steps[0].args["path"] == r"C:\u\Downloads"


def test_rename_new_name_healed_from_prompt():
    """'rename @test.png to test 1' — new_name comes from the prompt;
    the exec guard re-appends the extension at dispatch."""
    from app.ai.planner import resolve_mentions, validate_steps
    steps = [PlanStep(tool="rename_file", args={})]
    resolve_mentions(steps, [
        {"ref": "@test.png", "kind": "file", "device_name": "PC",
         "path": r"C:\pic\test.png", "access": "editor"},
    ], "rename @test.png to test 1")
    assert steps[0].args["path"] == r"C:\pic\test.png"
    assert steps[0].args["new_name"] == "test 1"
    validate_steps(steps)


def test_compress_image_heals_and_keep_original():
    """'compress @test.png' fills path; 'keep the original' → flag."""
    from app.ai.planner import resolve_mentions, validate_steps
    steps = [PlanStep(tool="compress_image", args={})]
    resolve_mentions(steps, [
        {"ref": "@test.png", "kind": "file", "device_name": "PC",
         "path": r"C:\pic\test.png", "access": "editor"},
    ], "compress @test.png")
    assert steps[0].args["path"] == r"C:\pic\test.png"
    assert "keep_original" not in steps[0].args
    validate_steps(steps)

    steps = [PlanStep(tool="compress_image",
                      args={"path": r"C:\pic\test.png"})]
    resolve_mentions(steps, [], "compress @test.png but keep the original")
    assert steps[0].args["keep_original"] is True
    validate_steps(steps)


def test_excel_category_becomes_exts_marker():
    """'only excel files' → xls/xlsx only."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="search_files", args={"query": "excel"})]
    resolve_mentions(steps, [], "list only excel files")
    assert steps[0].args["_exts"] == [".xls", ".xlsx", ".xlsm", ".csv"]
    assert steps[0].args["query"] == ""


def test_resolve_mentions_search_scopes_to_folder():
    """'files containing ub in @Downloads' → query + folder path scope."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="search_files", args={})]
    resolve_mentions(steps, [
        {"ref": "@Downloads", "kind": "folder", "device_name": "PC",
         "path": r"C:\u\Downloads", "access": "editor"},
    ], "show me files that contains ub in @Downloads")
    assert steps[0].args["query"] == "ub"
    assert steps[0].args["path"] == r"C:\u\Downloads"
    assert steps[0].device == "PC"


def test_convert_document_in_schema():
    from app.ai.planner import TOOL_ARG_SCHEMAS, validate_steps
    assert TOOL_ARG_SCHEMAS["convert_document"] == {"path": str, "to": str}
    steps = [PlanStep(tool="convert_document",
                      args={"path": r"C:\a.jpeg", "to": "png"})]
    validate_steps(steps)


def test_search_files_accepts_path_scope():
    """'pdf files inside @Desktop' — folder mention scopes the search."""
    steps = [PlanStep(tool="search_files",
                      args={"query": "pdf", "path": r"C:\U\Desktop"})]
    validate_steps(steps)


def test_browse_search_includes_folders(monkeypatch):
    """_browse_search must return matching dirs as is_dir hits."""
    import asyncio
    import app.api.files as fapi
    from app.api.files import _browse_search

    async def fake_dispatch(device_id, tool, args, timeout=30):
        return {"entries": [
            {"name": "Adobe", "is_dir": True,
             "path": r"C:\D\Adobe"},
            {"name": "AdobeHelp.air", "is_dir": False,
             "path": r"C:\D\AdobeHelp.air"},
            {"name": "x.txt", "is_dir": False,
             "path": r"C:\D\x.txt"},
        ]}

    monkeypatch.setattr(fapi, "dispatch", fake_dispatch)
    rows = asyncio.run(_browse_search("dev1", r"C:\D", "adob", None))
    names = {(r["name"], r["is_dir"]) for r in rows}
    assert ("Adobe", True) in names and ("AdobeHelp.air", False) in names
    assert ("x.txt", False) not in names


def test_dedupe_steps():
    from app.ai.planner import dedupe_steps
    a = PlanStep(tool="send_between",
                 args={"path": "a", "dest_device": "u", "dest_path": "V"})
    b = PlanStep(tool="send_between",
                 args={"dest_path": "V", "path": "a", "dest_device": "u"})
    c = PlanStep(tool="send_between",
                 args={"path": "a", "dest_device": "u", "dest_path": "W"})
    out = dedupe_steps([a, b, c])
    assert len(out) == 2 and out[1].args["dest_path"] == "W"


def test_guess_query_all_the_pdf_files():
    from app.ai.planner import _guess_query, resolve_mentions
    assert _guess_query("give me the list of all the pdf files inside @Desktop") == "pdf"
    # ext-word queries become ext + empty query, not a literal name search
    steps = [PlanStep(tool="search_files", args={})]
    resolve_mentions(steps, [{"ref": "@Desktop", "kind": "folder",
                              "path": r"C:\U\Desktop", "device_name": "PC"}],
                     "give me the list of all the pdf files inside @Desktop")
    s = steps[0]
    assert s.args["ext"] == "pdf" and s.args["query"] == ""
    assert s.args["path"] == r"C:\U\Desktop"
    validate_steps(steps)


def test_create_folder_appends_name():
    """'create a folder in @X called my test' → path gets \my test."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="create_folder",
                      args={"path": r"C:\U\Desktop\shared"})]
    resolve_mentions(steps, [], "create a folder in @X called my test")
    assert steps[0].args["path"] == r"C:\U\Desktop\shared/my test"
    # already-named path stays untouched
    steps = [PlanStep(tool="create_folder",
                      args={"path": r"C:\U\Desktop\shared\my test"})]
    resolve_mentions(steps, [], "create a folder in @X called my test")
    assert steps[0].args["path"] == r"C:\U\Desktop\shared\my test"
    # "called testing in @Videos" — the name stops at 'in', it never
    # swallows the @mention into the folder name
    steps = [PlanStep(tool="create_folder",
                      args={"path": r"C:\Users\U\Videos"})]
    resolve_mentions(
        steps, [], "create a folder called testing in @Videos")
    assert steps[0].args["path"] == r"C:\Users\U\Videos/testing"


def test_match_device_reasoning_blob():
    """'uches laptop name is uche which is correct…' still finds uche."""
    from app.api.ai import _match_device
    blob = ("uches laptop name is uche which is correct here since the "
            "mention is @uche which maps to device uche and path is "
            "C:\\Users\\USER\\Videos or search from root")
    did, n = _match_device({"uche": "d1", "henry (2)": "d2"}, blob)
    assert did == "d1"


def test_guess_query_all_the_pdf_on_device():
    from app.ai.planner import _guess_query, resolve_mentions
    q = _guess_query(
        "list all the pdf on @uche shared folders that i have viewer or editor access")
    assert q == "pdf"
    steps = [PlanStep(tool="search_files", args={})]
    resolve_mentions(steps, [{"ref": "@uche", "kind": "device",
                              "device_name": "uche", "access": "editor"}],
                     "list all the pdf on @uche shared folders")
    s = steps[0]
    assert s.args["ext"] == "pdf" and s.args["query"] == ""


def test_send_between_schema_and_healing():
    """send_between fills path/dest_path/dest_device from mentions."""
    from app.ai.planner import TOOL_ARG_SCHEMAS, resolve_mentions, validate_steps
    assert TOOL_ARG_SCHEMAS["send_between"] == {
        "path": str, "dest_device": str, "dest_path": str}
    steps = [PlanStep(tool="send_between", args={})]
    resolve_mentions(steps, [
        {"ref": "@logo.png", "kind": "file", "path": r"G:\V\logo.png",
         "device_name": "uche"},
        {"ref": "@Desktop", "kind": "folder", "path": r"C:\U\Desktop",
         "device_name": "henry (2)"},
    ])
    s = steps[0]
    assert s.args["path"] == r"G:\V\logo.png"
    assert s.args["dest_path"] == r"C:\U\Desktop"
    assert s.args["dest_device"] == "henry (2)"
    assert s.device == "uche"          # source device from the file mention
    validate_steps(steps)


def test_match_device_prefix_and_ambiguity():
    from app.api.ai import _match_device
    names = {"henry (2)": "a", "work pc": "b"}
    assert _match_device(names, "henry") == ("a", 1)      # prefix
    assert _match_device(names, "henry (2)") == ("a", 1)  # exact
    assert _match_device(names, "work") == ("b", 1)
    assert _match_device(names, "office") == (None, 0)
    names2 = {**names, "henry (3)": "c"}
    assert _match_device(names2, "henry") == (None, 2)    # ambiguous


@pytest.mark.asyncio
async def test_device_status_expands_to_all_devices(
    client, auth_headers, monkeypatch
):
    """'status of my devices' with no device named → one step per PC."""
    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        return Plan(steps=[PlanStep(tool="get_device_status", args={})])

    r1 = await client.post("/api/v1/devices", json={"name": "PC1"},
                           headers=auth_headers)
    r2 = await client.post("/api/v1/devices", json={"name": "PC2"},
                           headers=auth_headers)
    pc2 = r2.json()["id"]

    async def half(device_id, tool, args, timeout=30):
        if device_id == pc2:
            raise DeviceOffline()
        return {"sessions": [], "drives": []}

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    monkeypatch.setattr("app.api.ai.dispatch", half)
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "status of my devices"},
                          headers=auth_headers)
    steps = r.json()["steps"]
    assert [s["device"] for s in steps] == ["PC1", "PC2"]
    assert steps[0]["ok"] is True
    assert steps[1]["ok"] is False and "offline" in steps[1]["error"].lower()


def test_resolve_refs_chains_convert_to_download():
    """convert_document → download_file via $prev.out_path."""
    from app.api.ai import _resolve_refs
    from app.schemas.ai import PlanStepOut
    done = [PlanStepOut(device="PC", tool="convert_document", args={},
                        result={"out_path": r"C:\a.png"}, ok=True)]
    args = _resolve_refs({"path": "$prev.out_path"}, done)
    assert args["path"] == r"C:\a.png"
    # numeric refs and the plain past-through
    args = _resolve_refs({"path": "$0.out_path", "to": "png"}, done)
    assert args == {"path": r"C:\a.png", "to": "png"}
    # unresolved ref is a plan error, not a silent wrong path
    with pytest.raises(PlanError, match="couldn't resolve"):
        _resolve_refs({"path": "$prev.out_path"}, [])


def test_resolve_mentions_ambiguous_stays_missing():
    """Two file mentions → we can't guess which one the model meant."""
    from app.ai.planner import resolve_mentions
    steps = [PlanStep(tool="download_file", args={})]
    resolve_mentions(steps, [
        {"ref": "@a.pdf", "kind": "file", "path": r"C:\a.pdf"},
        {"ref": "@b.pdf", "kind": "file", "path": r"C:\b.pdf"},
    ])
    assert "path" not in steps[0].args
    with pytest.raises(PlanError, match="missing"):
        validate_steps(steps)


@pytest.mark.asyncio
async def test_missing_path_recovered_from_mention(
    client, auth_headers, monkeypatch
):
    """End to end: a path-less download step is healed by the mention and
    reaches dispatch (offline device → offline error, not 'missing')."""
    async def fake_plan(prompt, devices, colleagues=None, mentions=None, details=None):
        from app.ai.planner import resolve_mentions
        steps = [PlanStep(device="PC", tool="download_file", args={})]
        resolve_mentions(steps, mentions or [])
        return Plan(steps=steps)

    monkeypatch.setattr("app.api.ai.generate_plan", fake_plan)
    await client.post("/api/v1/devices", json={"name": "PC"},
                      headers=auth_headers)
    r = await client.post("/api/v1/ai/task",
                          json={"prompt": "download @HENRY EBONG 2.pdf",
                                "mentions": [
                                    {"ref": "@HENRY EBONG 2.pdf",
                                     "kind": "file", "device_name": "PC",
                                     "path": r"C:\docs\HENRY EBONG 2.pdf",
                                     "access": "owner"}]},
                          headers=auth_headers)
    step = r.json()["steps"][0]
    assert step["args"]["path"] == r"C:\docs\HENRY EBONG 2.pdf"
    assert "missing" not in (step["error"] or "")

