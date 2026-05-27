from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from mcp.server.fastmcp import Context

StreamName = Literal["stdout", "stderr"]
StreamMode = Literal["off", "line", "chunk"]


@dataclass(frozen=True)
class OutputChunk:
    """One incremental sandbox output event."""

    stream: StreamName
    text: str
    sequence: int


class ProgressEmitter:
    """
    Maps sandbox output chunks to MCP notifications/progress messages.

    The MCP client must send a progressToken in request _meta; FastMCP exposes it
    on ctx.request_context.meta and ctx.report_progress() sends the notification.
    """

    def __init__(self, ctx: Context, *, min_interval_s: float = 0.05) -> None:
        self._ctx = ctx
        self._min_interval_s = min_interval_s
        self._last_emit = 0.0
        self._progress = 0.0

    @property
    def enabled(self) -> bool:
        meta = self._ctx.request_context.meta
        return meta is not None and meta.progressToken is not None

    async def emit_chunk(self, chunk: OutputChunk) -> None:
        if not self.enabled:
            return

        now = time.perf_counter()
        if now - self._last_emit < self._min_interval_s:
            return

        self._progress += 1.0
        prefix = "[stderr] " if chunk.stream == "stderr" else ""
        message = f"{prefix}{chunk.text.rstrip(chr(10) + chr(13))}"
        await self._ctx.report_progress(progress=self._progress, message=message)
        self._last_emit = now

    async def emit_status(self, message: str) -> None:
        if not self.enabled:
            return
        self._progress += 1.0
        await self._ctx.report_progress(progress=self._progress, message=message)
