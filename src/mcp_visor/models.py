from __future__ import annotations

from pydantic import BaseModel, Field


class CommandResult(BaseModel):
    exit_code: int
    timed_out: bool = False
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    duration_ms: int
    stream_mode: str | None = None
    live_streamed: bool = False


class FileReadResult(BaseModel):
    path: str
    exists: bool
    content: str = ""


class FileWriteResult(BaseModel):
    path: str
    bytes_written: int = Field(ge=0)
