"""AI task endpoint schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TaskMention(BaseModel):
    """An @-reference the client resolved for the planner — device, shared
    folder, or file. The LLM sees these as ground truth (names + absolute
    paths + the caller's access level); it never has to guess."""
    ref: str                                # "@Videos" as typed in the prompt
    kind: str                               # device | folder | file
    device_id: str | None = None
    device_name: str | None = None
    path: str | None = None
    access: str | None = None               # owner | viewer | editor | manager


class TaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    confirm: bool = False   # required when the plan contains destructive tools
    mentions: list[TaskMention] = []


class PlanStepOut(BaseModel):
    device: str | None
    tool: str
    args: dict[str, Any]
    description: str | None = None
    ok: bool | None = None
    result: Any = None
    error: str | None = None


class TaskResponse(BaseModel):
    summary: str | None
    needs_confirmation: bool
    executed: bool
    steps: list[PlanStepOut]
