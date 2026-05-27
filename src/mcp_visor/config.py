from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SandboxConfig:
    image: str = os.getenv("MCP_VISOR_IMAGE", "python:3.12-alpine")
    volume_name: str = os.getenv("MCP_VISOR_VOLUME", "mcp-visor-workspace")
    workspace_path: str = os.getenv("MCP_VISOR_WORKSPACE_PATH", "/workspace")
    memory_limit: str = os.getenv("MCP_VISOR_MEMORY", "512m")
    cpu_limit: str = os.getenv("MCP_VISOR_CPUS", "1.0")
    max_output_chars: int = int(os.getenv("MCP_VISOR_MAX_OUTPUT_CHARS", "30000"))
    max_command_length: int = int(os.getenv("MCP_VISOR_MAX_COMMAND_LENGTH", "5000"))
    default_timeout_ms: int = int(os.getenv("MCP_VISOR_DEFAULT_TIMEOUT_MS", "120000"))
    max_timeout_ms: int = int(os.getenv("MCP_VISOR_MAX_TIMEOUT_MS", "600000"))
    stream_chunk_bytes: int = int(os.getenv("MCP_VISOR_STREAM_CHUNK_BYTES", "256"))
    progress_min_interval_ms: int = int(os.getenv("MCP_VISOR_PROGRESS_MIN_INTERVAL_MS", "50"))
    default_stream_mode: str = os.getenv("MCP_VISOR_DEFAULT_STREAM_MODE", "line")
    transport: str = os.getenv("MCP_VISOR_TRANSPORT", "stdio")
    host: str = os.getenv("MCP_VISOR_HOST", "127.0.0.1")
    port: int = int(os.getenv("MCP_VISOR_PORT", "8000"))
