from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import PurePosixPath

from .config import SandboxConfig
from .models import CommandResult, FileReadResult, FileWriteResult
from .streaming import OutputChunk, StreamMode, StreamName


class SandboxError(RuntimeError):
    """Raised when sandbox execution fails before command start."""


class DockerSandboxRuntime:
    def __init__(self, config: SandboxConfig) -> None:
        self.config = config
        self._volume_ready = False
        self._ready_lock = asyncio.Lock()

    async def execute_command(
        self,
        command: str,
        timeout_ms: int | None,
        *,
        stream_mode: StreamMode = "line",
        on_output: Callable[[OutputChunk], Awaitable[None]] | None = None,
    ) -> CommandResult:
        await self.ensure_ready()
        self._validate_command(command)
        stream_mode = self._normalize_stream_mode(stream_mode)

        timeout_ms = timeout_ms or self.config.default_timeout_ms
        timeout_ms = min(timeout_ms, self.config.max_timeout_ms)
        start = time.perf_counter()

        args = self._docker_run_base_args() + ["sh", "-lc", command]
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        assert process.stdout is not None
        assert process.stderr is not None

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        sequence = 0
        timed_out = False

        async def emit(stream: StreamName, text: str) -> None:
            nonlocal sequence
            if not text:
                return
            sequence += 1
            if stream == "stdout":
                stdout_parts.append(text)
            else:
                stderr_parts.append(text)
            if on_output is not None:
                await on_output(OutputChunk(stream=stream, text=text, sequence=sequence))

        async def pump() -> None:
            if stream_mode == "off":
                stdout, stderr = await process.communicate()
                if stdout:
                    await emit("stdout", stdout.decode("utf-8", errors="replace"))
                if stderr:
                    await emit("stderr", stderr.decode("utf-8", errors="replace"))
                return

            async def read_stream(pipe: asyncio.StreamReader, stream: str) -> None:
                if stream_mode == "line":
                    while True:
                        chunk = await pipe.readline()
                        if not chunk:
                            break
                        await emit(stream, chunk.decode("utf-8", errors="replace"))
                    return

                bufsize = self.config.stream_chunk_bytes
                while True:
                    chunk = await pipe.read(bufsize)
                    if not chunk:
                        break
                    await emit(stream, chunk.decode("utf-8", errors="replace"))

            await asyncio.gather(
                read_stream(process.stdout, "stdout"),
                read_stream(process.stderr, "stderr"),
            )

        try:
            await asyncio.wait_for(
                asyncio.gather(pump(), process.wait()),
                timeout=timeout_ms / 1000,
            )
        except TimeoutError:
            timed_out = True
            process.kill()
            await process.wait()

        duration_ms = int((time.perf_counter() - start) * 1000)
        exit_code = 124 if timed_out else (process.returncode or 0)

        stdout_text = "".join(stdout_parts)
        stderr_text = "".join(stderr_parts)
        stdout_text, stderr_text, truncated = self._truncate_output(stdout_text, stderr_text)

        return CommandResult(
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout_text,
            stderr=stderr_text,
            truncated=truncated,
            duration_ms=duration_ms,
        )

    def _normalize_stream_mode(self, stream_mode: str) -> StreamMode:
        normalized = stream_mode.strip().lower()
        if normalized in {"off", "line", "chunk"}:
            return normalized  # type: ignore[return-value]
        raise SandboxError("stream_mode must be one of: off, line, chunk.")

    async def read_file(self, path: str) -> FileReadResult:
        await self.ensure_ready()
        safe_path = self._safe_workspace_path(path)

        script = (
            "from pathlib import Path; import json; "
            f"p = Path({safe_path!r}); "
            "print(json.dumps({'exists': p.exists(), "
            "'content': p.read_text(encoding='utf-8') if p.exists() else ''}))"
        )
        result = await self._run_python_script(script)
        if result.exit_code != 0:
            raise SandboxError(f"Failed to read file: {result.stderr or result.stdout}")

        payload = json.loads(result.stdout.strip() or "{}")
        return FileReadResult(path=safe_path, exists=bool(payload.get("exists")), content=payload.get("content", ""))

    async def write_file(self, path: str, content: str) -> FileWriteResult:
        await self.ensure_ready()
        safe_path = self._safe_workspace_path(path)

        script = (
            "from pathlib import Path; import json; "
            f"p = Path({safe_path!r}); "
            "p.parent.mkdir(parents=True, exist_ok=True); "
            f"data = {content!r}; "
            "p.write_text(data, encoding='utf-8'); "
            "print(json.dumps({'bytes_written': len(data.encode('utf-8'))}))"
        )
        result = await self._run_python_script(script)
        if result.exit_code != 0:
            raise SandboxError(f"Failed to write file: {result.stderr or result.stdout}")

        payload = json.loads(result.stdout.strip() or "{}")
        return FileWriteResult(path=safe_path, bytes_written=int(payload.get("bytes_written", 0)))

    async def ensure_ready(self) -> None:
        if self._volume_ready:
            return
        async with self._ready_lock:
            if self._volume_ready:
                return
            await self._ensure_docker_binary()
            await self._ensure_volume()
            self._volume_ready = True

    async def _run_python_script(self, script: str) -> CommandResult:
        args = self._docker_run_base_args() + ["python", "-c", script]
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        stdout_text = stdout.decode("utf-8", errors="replace")
        stderr_text = stderr.decode("utf-8", errors="replace")
        stdout_text, stderr_text, truncated = self._truncate_output(stdout_text, stderr_text)

        return CommandResult(
            exit_code=process.returncode or 0,
            stdout=stdout_text,
            stderr=stderr_text,
            truncated=truncated,
            duration_ms=0,
        )

    async def _ensure_docker_binary(self) -> None:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "version",
            "--format",
            "{{.Server.Version}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            raise SandboxError(
                "Docker is unavailable. Install/start Docker before launching mcp-visor. "
                f"Details: {stderr.decode('utf-8', errors='replace').strip()}"
            )

    async def _ensure_volume(self) -> None:
        inspect = await asyncio.create_subprocess_exec(
            "docker",
            "volume",
            "inspect",
            self.config.volume_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await inspect.communicate()
        if inspect.returncode == 0:
            return

        create = await asyncio.create_subprocess_exec(
            "docker",
            "volume",
            "create",
            self.config.volume_name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await create.communicate()
        if create.returncode != 0:
            raise SandboxError(
                f"Unable to create Docker volume '{self.config.volume_name}': "
                f"{stderr.decode('utf-8', errors='replace').strip()}"
            )

    def _docker_run_base_args(self) -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pids-limit",
            "256",
            "--memory",
            self.config.memory_limit,
            "--cpus",
            self.config.cpu_limit,
            "--volume",
            f"{self.config.volume_name}:{self.config.workspace_path}",
            "--workdir",
            self.config.workspace_path,
            self.config.image,
        ]

    def _safe_workspace_path(self, path: str) -> str:
        if not path:
            raise SandboxError("Path cannot be empty.")
        raw = PurePosixPath(path)
        if raw.is_absolute():
            candidate = raw
        else:
            candidate = PurePosixPath(self.config.workspace_path) / raw

        normalized = PurePosixPath("/")
        for part in candidate.parts:
            if part in {"", "."}:
                continue
            if part == "..":
                normalized = normalized.parent
            else:
                normalized = normalized / part

        workspace_root = PurePosixPath(self.config.workspace_path)
        normalized_text = str(normalized)
        if normalized_text != str(workspace_root) and not normalized_text.startswith(f"{workspace_root}/"):
            raise SandboxError("Path escapes sandbox workspace.")
        return normalized_text

    def _truncate_output(self, stdout: str, stderr: str) -> tuple[str, str, bool]:
        budget = self.config.max_output_chars
        combined_len = len(stdout) + len(stderr)
        if combined_len <= budget:
            return stdout, stderr, False

        half = budget // 2
        trimmed_stdout = stdout[-half:] if len(stdout) > half else stdout
        remaining = budget - len(trimmed_stdout)
        trimmed_stderr = stderr[-remaining:] if len(stderr) > remaining else stderr
        return trimmed_stdout, trimmed_stderr, True

    def _validate_command(self, command: str) -> None:
        if not command.strip():
            raise SandboxError("Command cannot be empty.")
        if len(command) > self.config.max_command_length:
            raise SandboxError(
                f"Command exceeds max length ({self.config.max_command_length} chars)."
            )
        forbidden = ["docker ", "sudo ", "mount ", "shutdown ", "reboot "]
        lowered = command.lower()
        if any(token in lowered for token in forbidden):
            raise SandboxError("Command contains forbidden privileged operation.")

