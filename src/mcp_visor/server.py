from __future__ import annotations

import argparse
import json
from typing import Any

from mcp.server.fastmcp import Context, FastMCP

from .config import SandboxConfig
from .docker_runtime import DockerSandboxRuntime, SandboxError
from .streaming import ProgressEmitter, StreamMode

_config = SandboxConfig()
mcp = FastMCP(
    "mcp-visor",
    host=_config.host,
    port=_config.port,
)
runtime = DockerSandboxRuntime(_config)


def _error_payload(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


@mcp.tool()
async def execute_command(
    command: str,
    ctx: Context,
    timeout_ms: int = 120000,
    stream_mode: str = "line",
) -> dict[str, Any]:
    """
    Execute a shell command inside an isolated Docker sandbox.

    Live output is pushed to the MCP client via notifications/progress when the
    client supplies a progressToken in tools/call _meta (Cursor/Claude do this
    for long-running tools).

    Args:
        command: shell command to run in /workspace within the sandbox container.
        timeout_ms: hard timeout in milliseconds.
        stream_mode: off | line | chunk — how stdout/stderr are streamed.
    """
    mode: StreamMode = (stream_mode or _config.default_stream_mode).lower()  # type: ignore[assignment]
    emitter = ProgressEmitter(
        ctx,
        min_interval_s=_config.progress_min_interval_ms / 1000,
    )

    async def on_output(chunk) -> None:
        await emitter.emit_chunk(chunk)

    try:
        if emitter.enabled:
            await emitter.emit_status(f"Starting sandbox command ({mode} stream)")
        result = await runtime.execute_command(
            command=command,
            timeout_ms=timeout_ms,
            stream_mode=mode,
            on_output=on_output if mode != "off" else None,
        )
        if emitter.enabled:
            await emitter.emit_status(
                f"Command finished (exit={result.exit_code}, timed_out={result.timed_out})"
            )
    except SandboxError as exc:
        return _error_payload(str(exc))

    payload = json.loads(result.model_dump_json())
    payload["stream_mode"] = mode
    payload["live_streamed"] = mode != "off" and emitter.enabled
    return {"ok": True, **payload}


@mcp.tool()
async def read_sandbox_file(path: str) -> dict[str, Any]:
    """
    Read a file from the sandbox workspace.

    Args:
        path: absolute path under /workspace or relative path.
    """
    try:
        result = await runtime.read_file(path)
    except SandboxError as exc:
        return _error_payload(str(exc))
    return {"ok": True, **json.loads(result.model_dump_json())}


@mcp.tool()
async def write_sandbox_file(path: str, content: str) -> dict[str, Any]:
    """
    Write a UTF-8 file in the sandbox workspace.

    Args:
        path: absolute path under /workspace or relative path.
        content: full file contents to write.
    """
    try:
        result = await runtime.write_file(path=path, content=content)
    except SandboxError as exc:
        return _error_payload(str(exc))
    return {"ok": True, **json.loads(result.model_dump_json())}


def main() -> None:
    parser = argparse.ArgumentParser(description="mcp-visor sandbox MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default=_config.transport,
        help="MCP wire transport (default: stdio for Cursor local MCP)",
    )
    parser.add_argument("--host", default=_config.host, help="Bind host for HTTP transports")
    parser.add_argument("--port", type=int, default=_config.port, help="Bind port for HTTP transports")
    args = parser.parse_args()

    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
