"""AI task planner: natural language → validated step plan → dispatch.

The LLM produces a JSON plan matching a response_schema; every step is
then re-validated here (allowlisted tools + per-tool arg schemas) BEFORE
anything reaches an agent. The model never executes commands — it only
proposes them, and sensitive ops require an explicit confirm flag.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import settings
from app.protocol import TOOL_NAMES

log = logging.getLogger("netsync.ai")

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent?key={key}"
)

# ops that touch data — require the caller to confirm the plan first.
# send_file / send_between aren't destructive: neither schema has an
# overwrite flag, so a send can only CREATE a file (existing names
# collision-rename) — the destination is never clobbered.
DESTRUCTIVE_TOOLS = {
    "delete_file", "rename_file", "move_file",
    "stop_sync", "pause_sync",
}

TOOL_ARG_SCHEMAS: dict[str, dict[str, Any]] = {
    "browse_folder": {"path": str},
    # _exts/_ext_label are set by the backend healer for category
    # searches ("documents", "excel") — ai.py pops them and filters
    # results server-side, so no agent version support is needed
    "search_files": {"query": str, "ext": str, "limit": int, "path": str,
                     "_exts": list, "_ext_label": str},
    "list_access": {"path": str},
    "compress_image": {"path": str, "keep_original": bool},
    "open_file": {"path": str},
    "download_file": {"path": str},
    "rename_file": {"path": str, "new_name": str},
    "move_file": {"src": str, "dst": str},
    "copy_file": {"src": str, "dst": str},
    "delete_file": {"path": str},
    "create_folder": {"path": str},
    "convert_document": {"path": str, "to": str},
    "send_between": {"path": str, "dest_device": str, "dest_path": str},
    "start_sync": {"session_id": str, "root": str, "peer_device_id": str},
    "pause_sync": {"session_id": str},
    "resume_sync": {"session_id": str},
    "stop_sync": {"session_id": str},
    "get_device_status": {},
    "get_transfer_status": {},
}
REQUIRED_ARGS: dict[str, set] = {
    "browse_folder": set(),
    "search_files": {"query"},
    "download_file": {"path"},
    "rename_file": {"path", "new_name"},
    "move_file": {"src", "dst"},
    "copy_file": {"src", "dst"},
    "delete_file": {"path"},
    "create_folder": {"path"},
    "convert_document": {"path", "to"},
    "compress_image": {"path"},
    "open_file": {"path"},
    "send_between": {"path", "dest_device", "dest_path"},
    "start_sync": {"session_id", "root", "peer_device_id"},
    "pause_sync": {"session_id"},
    "resume_sync": {"session_id"},
    "stop_sync": {"session_id"},
}

PLAN_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "steps": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "device": {"type": "STRING"},
                    "tool": {"type": "STRING"},
                    "args": {"type": "OBJECT"},
                    "description": {"type": "STRING"},
                },
                "required": ["tool"],
            },
        },
        "summary": {"type": "STRING"},
    },
    "required": ["steps"],
}

SYSTEM_PROMPT = """You are the planner for NetSync AI, a distributed file system.
Convert the user's request into a JSON plan of tool calls.

Available tools and required args:
- browse_folder {path} — list a directory on a device
- search_files {query, ext?, limit?, path?} — search the device's file
  index; path scopes the results to that folder. For "how many X /
  list all X files" set ext to the type — empty query + ext returns
  every file of that type
- download_file {path} — fetch a file
- rename_file {path, new_name} — the extension is preserved:
  new_name may not change it; leaving the suffix off is fine (it's
  re-appended automatically)
- move_file {src, dst} — move (cut + paste) a file/folder on ONE
  device; dst may be the target folder path — the source name is kept
- copy_file {src, dst} — copy within ONE device; the original stays;
  dst may be the target folder path
- delete_file {path}
- create_folder {path}
- convert_document {path, to} — convert a file to another format
  (pdf/docx/png/jpg/webp/txt…) right on the agent's PC; its result has
  "out_path"
- compress_image {path, keep_original?} — shrink a png/jpg/webp/gif/
  bmp/tiff image in place; the original is replaced unless the user
  says to keep it (then 'name (1).ext' is written beside it)
- open_file {path} — launch a file with the device's default app.
  Only on the user's OWN device — never on a colleague's machine
- send_between {path, dest_device, dest_path} — copy a file from this
  device to ANOTHER computer: step.device is the SOURCE pc,
  dest_device the target pc's name, dest_path the folder/file path on
  it ("send @x.png to @uche @Videos"). NEVER try copy_file across
  devices — it is same-machine only.
- start_sync {session_id, root, peer_device_id}
- pause_sync / resume_sync / stop_sync {session_id}
- get_device_status {} — platform, disk space and agent version on a
  device. "status of my devices" (plural) → one step per owned device,
  never just the first
- list_access {path?} — who can see a shared folder, and each person's
  role (viewer/editor/manager). "who has access to @Downloads",
  "list people I share with" → this tool; omit path to cover every
  folder the user shares. Only the folder's OWNER sees this.

Rules:
- "device" is the target device NAME and nothing else — just the name
  ("uche"), never a sentence, reasoning, or explanation in that field.
- A colleague device mention (@uche) covers EVERY folder that device
  shares with the caller — a file op on it searches all of them; do not
  add a path arg to limit it to one folder.
- The user can point at things with @name — the "Mentions" section lists
  what each @ref actually is (device name, absolute path, and the caller's
  access: owner / viewer / editor / manager). Use those exact names and
  paths in steps; never re-guess them.
- If a request needs write access but the target's access is "viewer",
  do NOT plan the write step — return a plan with no steps and a summary
  telling the user they don't have editor access to that folder and
  should ask its owner to upgrade them.
- If the request is ambiguous, produce a single get_device_status or
  browse_folder step to gather info rather than guessing destructive ops.
- Count/type questions are searchable — "how many pdfs in @Downloads"
  → search_files {ext:"pdf"} scoped to that folder; category asks
  ("documents", "excel files", "videos") → search_files {query:<the
  category word>}; the backend expands it to the right extensions.
  NEVER reply that you need a search term; the file type IS the
  search. Emit ONE search step per folder — identical steps count the
  same files twice.
- If the question can be answered from the context (e.g. which folders
  are shared, the caller's role on them, whether a device is offline),
  answer in "summary" with "steps": [] — never fake a tool call for
  information the context already carries.
- Never invent absolute paths the user didn't give; prefer search_files
  first when the exact path is unknown. When a @mention carries a path,
  copy it verbatim into the arg — a step missing its required arg is
  invalid output.
- A later step's arg may reuse an earlier step's result via
  "$prev.<field>" (or "$<stepN>.<field>") — e.g. "convert X to png and
  download it" is [convert_document {path:X,to:"png"}, download_file
  {path:"$prev.out_path"}].
- "…convert and save to @Folder" adds a hop: same machine →
  move_file {src:"$prev.out_path", dst:<the folder's path>}; another
  machine → send_between {path:"$prev.out_path", dest_device:<name>,
  dest_path:<folder path>}. Without a destination the result stays
  beside the original — never guess an absolute path.
- Batch ops — "copy/move/download every file containing X to @Folder"
  → [search_files {query:"X"}, copy_file {src:"$prev.results",
  dst:<the destination folder's path>}]. "$prev.results" runs the
  step once per search hit — NEVER plan a fixed number of copies and
  never scope the search to the destination folder.
- Batch compress — "compress all images in @Folder" → [search_files
  {query:"images", path:<the folder's path>}, compress_image
  {path:"$prev.results"}].
- Copy keeps the original (copy_file), move removes it (move_file),
  and cross-machine transfers use send_between — same semantics as
  manual copy/paste and cut/paste.
- Move and copy semantics — "copy" keeps the original, "move" removes
  it. Same computer → copy_file or move_file on that device (src is the
  file's path, dst the target folder). Different computers:
  "copy A to B" → send_between (the source stays untouched);
  "move A to B" → TWO steps — send_between to the destination FIRST,
  then delete_file {path} on the source. Steps run in order and stop on
  the first failure, so the delete only runs after the copy landed. A
  move needs delete rights on the source folder — if the caller's role
  there is "viewer", plan only the send_between and say in the summary
  the source couldn't be removed without delete permission.
- Output ONLY the JSON plan.

User guide — answer "how do I…" / "I'm stuck" questions from this
knowledge with a short numbered walkthrough in "summary" and steps: []
(don't fake tool calls for it). Put EACH step on its own line
("1. …\n2. …\n3. …") — the chat renders the summary with line breaks,
so a run-on line reads as one blob:

- Install on Windows: grab netsync-agent.exe from the site's download
  button → run it → the agent app opens → paste your pairing code into
  the pairing input and click Connect — it then stays connected in the
  background.
- Install on macOS (Intel + Apple Silicon): download the macOS zip →
  unzip → open the NetSyncAI folder → RIGHT-click "NetSync
  Agent.command" → Open (only needed once — it's an unsigned app, so
  the first launch must come from that right-click menu, not
  double-click) → approve the prompt → it asks for your pairing code.
- Connect a PC to your account: Devices → "Pair device" → copy the code
  → on that PC open the NetSync agent app, paste the code into the
  pairing input and click Connect. It then shows online under Computers
  and in the @-mention list.
- Share a folder + give access: go to the Permissions page → click the
  folder you want to share → choose "Share" → add people by email and
  give each a role — viewer: browse + download only · editor: also
  upload, rename, move, create/delete · manager: editor + start/pause
  sync. Change a role or revoke any time on that same page.
- Sync two folders: Synchronization → New sync → pick the device +
  folder on each side (one of your PCs, a colleague's shared folder, or
  a colleague's email — they choose the folder on accept) → choose
  one-way or two-way. Files keep matching live; a file changed on both
  sides keeps both copies.
- Transfers & the LAN advantage: when both computers share a network
  (like an office), file transfers go machine-to-machine at full speed —
  the cloud only coordinates. Off-network the same steps still work;
  bytes simply relay through the cloud. Nothing to configure either way.
- Chat downloads: asking for a file (e.g. "get @report.pdf from @uche")
  produces a Save card — click Save and it lands in your Downloads
  folder.
- Shared clipboard: the purple button at the bottom-right pastes text
  into a synced clipboard — open it on any signed-in device to copy;
  under Sharing you can grant a colleague viewer (read/copy) or editor
  (add/edit/pin/delete) access to your clipboard."""


class PlanStep(BaseModel):
    device: str | None = None
    tool: str
    args: dict[str, Any] = {}
    description: str | None = None


class Plan(BaseModel):
    steps: list[PlanStep]
    summary: str | None = None


class PlanError(Exception):
    pass


def _mention_line(m: dict) -> str:
    """'@Videos → folder "C:\\…\\Videos" on "uche" (access: viewer)'."""
    what = m.get("kind", "device")
    if what == "device":
        line = f'{m["ref"]} → computer "{m.get("device_name", m["ref"])}"'
    else:
        bits = [f'{m["ref"]} → {what}']
        if m.get("path"):
            bits.append(f'"{m["path"]}"')
        if m.get("device_name"):
            bits.append(f'on "{m["device_name"]}"')
        line = " ".join(bits)
    if m.get("access"):
        line += f" (access: {m['access']})"
    return line


async def generate_plan(
    prompt: str,
    device_names: list[str],
    colleague_names: list[str] | None = None,
    mentions: list[dict] | None = None,
    colleague_details: list[str] | None = None,
) -> Plan:
    """Call Gemini; returns a validated Plan or raises PlanError."""
    if not settings.gemini_api_key:
        raise PlanError("GEMINI_API_KEY not configured on the backend")

    ctx = [f"User's own devices: {', '.join(device_names) or 'none'}"]
    if colleague_names:
        ctx.append(f"Devices shared with the user: {', '.join(colleague_names)}")
    if colleague_details:
        ctx.append("Folders shared with the user:")
        ctx += [f"  {d}" for d in colleague_details]
    if mentions:
        ctx.append("Mentions (resolved @-references):")
        ctx += [f"  {_mention_line(m)}" for m in mentions]
    ctx.append(f"Request: {prompt}")

    url = GEMINI_URL.format(
        model=settings.gemini_model, key=settings.gemini_api_key
    )
    body = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": "\n".join(ctx)}]}],
        "generationConfig": {
            "response_mime_type": "application/json",
            "response_schema": PLAN_SCHEMA,
        },
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(url, json=body)
            # free-tier 503/429 spikes are transient — one retry smooths them
            if r.status_code in (429, 503):
                import asyncio
                await asyncio.sleep(2)
                r = await client.post(url, json=body)
            r.raise_for_status()
            data = r.json()
    except httpx.HTTPStatusError as exc:
        hint = (" — check GEMINI_API_KEY/GEMINI_MODEL: the key must be an "
                "AI Studio key (aistudio.google.com/apikey) and the model a "
                "current Gemini id (e.g. gemini-3.5-flash-lite — retired "
                "model names 404)"
                ) if exc.response.status_code in (400, 403, 404) else ""
        raise PlanError(f"gemini request failed: {exc}{hint}") from exc
    except httpx.HTTPError as exc:
        raise PlanError(f"gemini request failed: {exc}") from exc

    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        plan = Plan.model_validate_json(text)
    except (KeyError, IndexError, ValidationError, ValueError) as exc:
        raise PlanError(f"invalid plan from model: {exc}") from exc

    resolve_mentions(plan.steps, mentions or [], prompt)
    validate_steps(plan.steps)
    plan.steps = dedupe_steps(plan.steps)
    return plan


PATH_ARG_TOOLS = {
    "browse_folder", "download_file", "rename_file",
    "delete_file", "create_folder", "convert_document",
    "compress_image", "open_file", "list_access",
}

# "…copy/add/save/move them to @Folder" — the folder mention is the
# DESTINATION, not the place to search; it must not scope a search
_DEST_VERB = re.compile(
    r"(?:copy|move|add|save|send|put|transfer|paste)\w*\b[^@]{0,60}?"
    r"(?:to|into|inside|in)\s*@", re.I)


def _guess_query(prompt: str) -> str | None:
    """'files named proposals' → 'proposals';
    'files that contains ub in @Downloads' → 'ub';
    'find the report' → 'report'."""
    # "files that have ibeh in its name" — specific phrasing first;
    # a bare 'have' verb would eat trailing clauses like
    # "…folders that i have viewer access on"
    m = re.search(
        r"(?:have|has|with|containing?)\s+[\"']?(\w[\w.-]*?)\s*[\"']?\s+"
        r"in\s+(?:the\s+|its\s+|their\s+)?name\b", prompt, re.I)
    if not m:
        m = re.search(
            r"(?:named|called|like|contain(?:s|ing)?|match(?:ing|es)?)\s+"
            r"[\"']?(.+?)[\"']?\s*"
            # the term ends before a folder/location phrase or the
            # @-mention
            r"(?:\s+(?:in|inside|within|under|on|from)\s+.+|\s*@.+|[.?!]?\s*)$",
            prompt, re.I)
    if not m:
        m = re.search(
            r"(?:search(?:ing)?|find|look(?:ing)?\s+for|for)\s+"
            r"(?:my\s+)?(?:files?|folders?|documents?|anything)\s*"
            r"(?:named|called|like|matching)?\s*[\"']?(.+?)[\"']?\s*[.?!]?\s*$",
            prompt, re.I)
    if not m:
        # "all the pdf files", "list of jpg files", "how many pdf
        # files" — the term precedes "files"; the caller decides
        # whether it's an ext or a name term
        m = re.search(
            r"(?:all(?:\s+the)?|every|each|list(?:\s+of)?|show(?:\s+me)?|"
            r"how\s+many|many|count|number\s+of|only(?:\s+the)?|"
            r"just(?:\s+the)?|some)"
            r"\s+(\w[\w.-]*?)\s+files?", prompt, re.I)
    if not m:
        # "all the pdf on @uche", "how many pdfs are in @Downloads" —
        # term followed by a verb or location/device preposition
        m = re.search(
            r"(?:all(?:\s+the)?|every|each|any|my|the|those|these|"
            r"list(?:\s+of)?|how\s+many|many|count|number\s+of|"
            r"only(?:\s+the)?|just(?:\s+the)?|some)\s+"
            r"(\w[\w.-]*?)\s*(?:files?)?\s*"
            r"(?:are|is|on|in|inside|within|under|from|shared|that|with)\b",
            prompt, re.I)
    if not m:
        return None
    q = re.sub(r"\s*(files?|folders?)\s*$", "", m.group(1).strip())
    return q or None


_EXT_WORD = re.compile(
    r"^(?:pdf|docx?|xlsx?|pptx?|txt|md|csv|json|xml|html?|png|jpe?g|gif|"
    r"webp|svg|mp4|mkv|mov|avi|mp3|wav|zip|rar|7z)$", re.I)

# category words → the extensions they cover; ai.py filters results
# server-side (any agent version works). Singulars only — the caller
# tries the plural-stripped form too.
_TYPE_FILTERS: dict[str, list[str]] = {
    "document": [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt",
                 ".pptx", ".txt", ".md", ".csv", ".rtf", ".odt"],
    "excel": [".xls", ".xlsx", ".xlsm", ".csv"],
    "spreadsheet": [".xls", ".xlsx", ".xlsm", ".csv", ".ods"],
    "word": [".doc", ".docx", ".rtf", ".odt"],
    "powerpoint": [".ppt", ".pptx", ".ppsx"],
    "presentation": [".ppt", ".pptx", ".ppsx", ".key"],
    "image": [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
              ".bmp", ".heic"],
    "picture": [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
                ".bmp", ".heic"],
    "photo": [".jpg", ".jpeg", ".png", ".heic", ".webp"],
    "video": [".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".m4v"],
    "movie": [".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".m4v"],
    "audio": [".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"],
    "music": [".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"],
    "archive": [".zip", ".rar", ".7z", ".tar", ".gz"],
}


def resolve_mentions(
    steps: list[PlanStep], mentions: list[dict], prompt: str = ""
) -> None:
    """Fill path-like args the model left out from the caller's resolved
    @-mentions — the mention already knows the real absolute path, the
    model only had to say which ref it meant. Also fills a blank device
    from the mention's computer."""
    files = [m for m in mentions if m.get("kind") == "file" and m.get("path")]
    folders = [m for m in mentions if m.get("kind") == "folder" and m.get("path")]
    f = files[0] if len(files) == 1 else None
    d = folders[0] if len(folders) == 1 else None

    for s in steps:
        used: dict | None = None
        for k, v in list(s.args.items()):
            # the model may write the literal "@ref" as an arg — swap it
            # for the mention's real path
            if isinstance(v, str) and v.startswith("@"):
                hit = next((m for m in mentions
                            if m.get("ref", "").lower() == v.lower()), None)
                if hit and hit.get("path"):
                    s.args[k] = hit["path"]
        if s.tool == "search_files":
            if "query" not in s.args:
                s.args["query"] = _guess_query(prompt) or ""
            # a bare type/category word ("pdf", "pdfs", "documents",
            # "excel") as the query is a TYPE listing, not a name search
            # — FTS prefix "pdfs*" never hits ext token "pdf". Single
            # extensions use the agent's exact ext filter; categories get
            # an _exts marker ai.py filters results by server-side.
            if "ext" not in s.args and "_exts" not in s.args:
                base = (s.args["query"] or "").strip().lower()
                if base:
                    words = base.split()
                    # "videos" and "video files" both mean the video
                    # type listing — a tail word of file/files makes
                    # the leading word the category
                    head = (words[0] if len(words) > 1
                            and words[1:] in (["file"], ["files"])
                            else "")
                    cands = [
                        base,
                        base[:-1] if base.endswith("s") else "",
                        head,
                        head[:-1] if head.endswith("s") else ""]
                    cat = next((c for c in cands
                                if c in _TYPE_FILTERS), None)
                    if cat:
                        s.args["_exts"], s.args["_ext_label"] = (
                            _TYPE_FILTERS[cat], cat)
                        s.args["query"] = ""
                    else:
                        cand = (
                            base if _EXT_WORD.fullmatch(base)
                            else base[:-1] if base.endswith("s")
                            and _EXT_WORD.fullmatch(base[:-1]) else None)
                        if cand:
                            s.args["ext"], s.args["query"] = cand, ""
            # a @folder mention also scopes the search to that folder —
            # unless it's the DESTINATION ("copy matching files to @X"),
            # where scoping to it returns nothing
            if d and "path" not in s.args:
                if not _DEST_VERB.search(prompt or ""):
                    s.args["path"] = d["path"]
                    used = used or d
        if s.tool in PATH_ARG_TOOLS and "path" not in s.args:
            used = f or d
            if used:
                s.args["path"] = used["path"]
        elif s.tool in ("move_file", "copy_file"):
            if "src" not in s.args and f:
                s.args["src"], used = f["path"], f
            if "dst" not in s.args and d and s.args.get("src"):
                if s.args["src"].startswith("$"):
                    # "$prev.out_path" — the real filename only exists
                    # at runtime; a bare folder dst lets the agent keep it
                    s.args["dst"] = d["path"]
                else:
                    name = s.args["src"].replace("/", "\\").rstrip("\\").split("\\")[-1]
                    s.args["dst"] = d["path"].rstrip("\\/") + "\\" + name
                used = used or d
        elif s.tool == "send_between":
            if "path" not in s.args and f:
                s.args["path"], used = f["path"], f
            if "dest_path" not in s.args and d:
                s.args["dest_path"] = d["path"]
                # keep 'used' as the file mention — the step's device is
                # the SOURCE, not the destination
                used = used or d
            if "dest_device" not in s.args:
                m = d or next(
                    (m for m in mentions
                     if m.get("kind") == "device" and m.get("device_name")),
                    None)
                if m:
                    s.args["dest_device"] = m["device_name"]
        if s.tool == "rename_file" and "new_name" not in s.args:
            # "rename @x.png to test 1" — the name trails the 'to'; the
            # exec-layer extension guard re-appends the original suffix
            m = re.search(r"\bto\s+['\"]?(.+?)['\"]?[.?!]?\s*$",
                          prompt or "", re.I)
            if m and m.group(1).strip() and not m.group(1).startswith("@"):
                s.args["new_name"] = m.group(1).strip()
        if (s.tool == "compress_image" and "keep_original" not in s.args
                and re.search(
                    r"keep\s+(?:the\s+)?original|don'?t\s+(?:delete|"
                    r"replace|overwrite)|without\s+(?:delet|replac)",
                    prompt or "", re.I)):
            s.args["keep_original"] = True
        if s.tool == "convert_document" and "to" not in s.args:
            # "convert @a.png to jpg" — the target format sits in the
            # prompt, not the mention
            m = re.search(
                r"(?:to|into|as|in(?:to)?)\s+"
                r"(pdf|docx|doc|png|jpe?g|webp|txt|html?|bmp|tiff?|"
                r"xlsx?|csv|md)\b", prompt, re.I)
            if m:
                s.args["to"] = m.group(1).lower()
        if s.tool == "create_folder" and prompt:
            # "create a folder in <mention> called my tests" — the model
            # tends to reuse the mention's parent path verbatim; the new
            # folder's name must be appended or it just mkdir's the
            # already-existing root and reports a fake success. The name
            # stops at a location preposition ("called testing IN @X")
            # or an @mention — it never swallows the target
            name_m = re.search(
                r"(?:called|named|call\s+it|name\s+(?:it|the\s+folder)|"
                r"name\s+(?:should|shall|must)\s+be|"
                r"should\s+be\s+(?:called|named)|name\s+(?:is|as))\s+"
                r"['\"]?(.+?)"
                r"(?:['\"]?\s+(?:in|on|inside|into|at|under|within)\b.*$|"
                r"['\"]?\s*$)", prompt, re.I)
            p = s.args.get("path")
            if name_m and p:
                want = name_m.group(1).strip().strip("'\"")
                want = want.rstrip("?.!").strip()
                cur = p.replace("/", "\\").rstrip("\\").split("\\")[-1]
                if want and want.lower() != cur.lower():
                    s.args["path"] = p.rstrip("/\\") + "/" + want
        if not s.device:
            m = used or (mentions[0] if len(mentions) == 1 else None)
            if m and m.get("device_name"):
                s.device = m["device_name"]

    # "…and save it to @Folder" — a conversion always lands next to the
    # source, so the destination needs a hop the model often forgets:
    # same machine → move_file; another machine → send_between (editor
    # access on that folder is enforced when it executes). With no
    # folder mentioned the result stays beside the original.
    if (prompt and steps and steps[-1].tool == "convert_document"
            and folders
            and re.search(
                r"save(?:\s+(?:it|them|the\s+\w+))?\s+"
                r"(?:to|in|into|on|inside|under)\s*@",
                prompt, re.I)):
        dest = folders[-1]
        conv = steps[-1]
        dest_dev = dest.get("device_name") or ""
        if not conv.device or conv.device.lower() == dest_dev.lower():
            steps.append(PlanStep(
                tool="move_file", device=conv.device or dest_dev or None,
                args={"src": "$prev.out_path", "dst": dest["path"]},
                description=f"Save to {dest.get('ref') or dest_dev}"))
        else:
            steps.append(PlanStep(
                tool="send_between", device=conv.device,
                args={"path": "$prev.out_path",
                      "dest_device": dest_dev,
                      "dest_path": dest["path"]},
                description=f"Send to {dest.get('ref') or dest_dev}"))


def validate_steps(steps: list[PlanStep]) -> None:
    """Re-validate every step — the LLM output is untrusted input."""
    for i, s in enumerate(steps):
        # the planner may only use tools with an explicit arg schema —
        # folder sharing/management is never AI-controllable
        if s.tool not in TOOL_NAMES or s.tool not in TOOL_ARG_SCHEMAS:
            raise PlanError(f"step {i}: unknown tool '{s.tool}'")
        allowed = TOOL_ARG_SCHEMAS.get(s.tool, {})
        required = REQUIRED_ARGS.get(s.tool, set())
        for arg in s.args:
            if arg not in allowed:
                raise PlanError(f"step {i}: '{s.tool}' has no arg '{arg}'")
        missing = required - s.args.keys()
        if missing:
            raise PlanError(f"step {i}: '{s.tool}' missing {missing}")
        for arg, val in s.args.items():
            want = allowed[arg]
            if want is str and not isinstance(val, str):
                raise PlanError(f"step {i}: '{s.tool}.{arg}' must be a string")
            if want is int and not isinstance(val, int):
                raise PlanError(f"step {i}: '{s.tool}.{arg}' must be an int")
            if want is list and not isinstance(val, list):
                raise PlanError(f"step {i}: '{s.tool}.{arg}' must be a list")
            if want is bool and not isinstance(val, bool):
                raise PlanError(f"step {i}: '{s.tool}.{arg}' must be a bool")


def dedupe_steps(steps: list[PlanStep]) -> list[PlanStep]:
    """The model sometimes emits the same step twice — identical
    tool+device+args should run once (a repeated send just
    collision-renames a duplicate on the destination)."""
    seen: set = set()
    out: list[PlanStep] = []
    for s in steps:
        key = (s.tool, s.device,
               tuple(sorted((k, str(v)) for k, v in s.args.items())))
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


def needs_confirmation(plan: Plan) -> bool:
    return any(s.tool in DESTRUCTIVE_TOOLS for s in plan.steps)
