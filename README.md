# mcp-visor

`mcp-visor` is an MCP server that executes agent tool calls inside an isolated Docker sandbox instead of on the host machine.

It addresses the "Isolated Sandbox Docker Runtime" use case by exposing a minimal toolset for command execution and file I/O in a transient containerized runtime.

## Tools

- `execute_command(command: string, timeout_ms: int, stream_mode: string)`
  - Runs shell commands in `/workspace` inside a locked-down Docker container.
  - Applies timeout, CPU, memory, PID, and network restrictions.
  - Streams stdout/stderr live via MCP progress notifications (`stream_mode`: `line`, `chunk`, or `off`).
- `read_sandbox_file(path: string)`
  - Reads files only from the mounted sandbox workspace.
- `write_sandbox_file(path: string, content: string)`
  - Writes files only into the mounted sandbox workspace.

## Security Guardrails

- Host isolation: commands run in Docker, not on the host shell.
- Network isolation: `--network none`.
- Resource throttling: `--memory`, `--cpus`, and `--pids-limit`.
- Filesystem boundary: all file operations are normalized and restricted to `/workspace`.
- Command checks: blocks privileged host-control tokens such as `sudo` and nested `docker` commands.
- Timeout enforcement: runaway commands are terminated and reported with `timed_out=true`.

## Architecture

- Transport: MCP stdio via `FastMCP`.
- Runtime: async subprocess orchestration of `docker run` calls.
- Storage: isolated Docker volume (`mcp-visor-workspace` by default).
- Failure behavior: Docker unavailability and sandbox errors are returned as structured tool responses.

## Requirements

- Python 3.11+
- Docker daemon running locally

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

## Run

Local stdio (Cursor / Claude Desktop child process):

```bash
mcp-visor
# or
mcp-visor --transport stdio
```

Remote Streamable HTTP (recommended for networked clients):

```bash
mcp-visor --transport streamable-http --host 127.0.0.1 --port 8000
# endpoint: http://127.0.0.1:8000/mcp
```

Legacy standalone SSE transport (deprecated in MCP spec, still available):

```bash
mcp-visor --transport sse --host 127.0.0.1 --port 8000
```

## Configuration

Override defaults with environment variables:

- `MCP_VISOR_IMAGE` (default: `python:3.12-alpine`)
- `MCP_VISOR_VOLUME` (default: `mcp-visor-workspace`)
- `MCP_VISOR_WORKSPACE_PATH` (default: `/workspace`)
- `MCP_VISOR_MEMORY` (default: `512m`)
- `MCP_VISOR_CPUS` (default: `1.0`)
- `MCP_VISOR_MAX_OUTPUT_CHARS` (default: `30000`)
- `MCP_VISOR_MAX_COMMAND_LENGTH` (default: `5000`)
- `MCP_VISOR_DEFAULT_TIMEOUT_MS` (default: `120000`)
- `MCP_VISOR_MAX_TIMEOUT_MS` (default: `600000`)
- `MCP_VISOR_DEFAULT_STREAM_MODE` (default: `line`)
- `MCP_VISOR_STREAM_CHUNK_BYTES` (default: `256`, use `1` for near token-by-token chunk mode)
- `MCP_VISOR_PROGRESS_MIN_INTERVAL_MS` (default: `50`, rate-limits progress notifications)
- `MCP_VISOR_TRANSPORT` (default: `stdio`)
- `MCP_VISOR_HOST` / `MCP_VISOR_PORT` (default: `127.0.0.1:8000`)

## Example MCP config (Cursor-style)

```json
{
  "mcpServers": {
    "mcp-visor": {
      "command": "mcp-visor",
      "args": []
    }
  }
}
```

## Live streaming: what it really is

MCP has **two layers** people often conflate:

| Layer | What it is | What you see |
| --- | --- | --- |
| **Progress notifications** | JSON-RPC `notifications/progress` messages | Log lines / status while a tool still runs |
| **Transport (stdio / SSE / Streamable HTTP)** | How bytes move between client and server | Whether those notifications can be pushed promptly |

### Progress notifications (the protocol feature)

When a client calls a tool and wants live updates, it sends a `progressToken` in request metadata:

```json
{
  "method": "tools/call",
  "params": {
    "name": "execute_command",
    "arguments": { "command": "pytest -q", "stream_mode": "line" },
    "_meta": { "progressToken": "req-42" }
  }
}
```

While the sandbox runs, `mcp-visor` emits:

```json
{
  "method": "notifications/progress",
  "params": {
    "progressToken": "req-42",
    "progress": 7,
    "message": "tests/test_api.py::test_health PASSED"
  }
}
```

Rules from the MCP spec:

- `progress` must **monotonically increase** (we use one increment per emitted chunk).
- `total` is optional (unknown for open-ended shell output).
- `message` is human-readable text (we put stdout/stderr lines here, prefixed with `[stderr]` when needed).

The **final tool result** is still a single JSON response containing full `stdout` / `stderr` (possibly truncated). Progress notifications are side-channel updates, not partial tool results.

`mcp-visor` uses FastMCP `Context.report_progress()` which wires this automatically when the client supplies a token.

### Transports: stdio vs SSE vs Streamable HTTP

**stdio** (default for Cursor local MCP)

- Server is a child process; JSON-RPC lines on stdin/stdout.
- Progress notifications are additional JSON-RPC lines on the **same pipe** before the final `tools/call` result.
- Works for local agents without opening a port.

**SSE (legacy)**

- Older pattern: long-lived HTTP `text/event-stream` connection for server → client push.
- Superseded by Streamable HTTP in MCP spec ≥ 2025-03-26.
- Still exposed as `--transport sse` for compatibility.

**Streamable HTTP (modern remote transport)**

- Client `POST`s JSON-RPC to `/mcp`.
- Server may respond with either one JSON body **or** an SSE stream (`Content-Type: text/event-stream`) containing **multiple** JSON-RPC messages (progress notifications + final result).
- This is the “SSE with progress notifications” people mean for remote servers: **SSE is the HTTP framing; progress is the MCP message type inside the stream.**

### `stream_mode` on `execute_command`

| Mode | Behavior |
| --- | --- |
| `line` | Emit one progress notification per stdout/stderr line (best for test runners, builds) |
| `chunk` | Emit fixed-size byte chunks (`MCP_VISOR_STREAM_CHUNK_BYTES`, default 256). Set to `1` for near token-by-token |
| `off` | Buffer until completion (no live progress; still returns full output) |

Response fields:

- `live_streamed`: `true` when progress notifications were actually sent (client provided `progressToken` and mode ≠ `off`).
- `stream_mode`: mode used for the invocation.

### Runtime behavior

- Docker stdout/stderr are read asynchronously (no blocking `communicate()` when streaming).
- The MCP event loop stays responsive while logs are pumped.
- Output is still aggregated for the final tool payload and subject to `MCP_VISOR_MAX_OUTPUT_CHARS` truncation.
