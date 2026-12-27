"""Where agent commands run. Docker: one throwaway container per run. Local: host subprocess (no isolation)."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Callable
from pathlib import Path

from .domain import ExecResult

OUT_CAP = 200_000
LineCb = Callable[[str], None] | None


async def run_proc(
    argv: list[str], *, stdin: str | None = None, timeout: float = 600, on_line: LineCb = None,
    cwd: str | None = None, env: dict[str, str] | None = None,
) -> ExecResult:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        cwd=cwd, env=env, limit=32 * 1024 * 1024,
    )
    chunks: list[str] = []
    size = 0

    async def pump() -> None:
        nonlocal size
        assert proc.stdout
        async for raw in proc.stdout:
            line = raw.decode(errors="replace")
            if on_line:
                on_line(line.rstrip("\n"))
            if size < OUT_CAP:
                chunks.append(line)
                size += len(line)

    async def feed() -> None:
        if stdin is not None and proc.stdin:
            try:
                proc.stdin.write(stdin.encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                proc.stdin.close()

    try:
        await asyncio.wait_for(asyncio.gather(feed(), pump(), proc.wait()), timeout=timeout)
        return ExecResult(proc.returncode or 0, "".join(chunks))
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return ExecResult(124, "".join(chunks) + "\n[timed out]", timed_out=True)
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise


class Sandbox:
    workdir: str  # path of the repo as the agent sees it

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def exec(
        self, argv: list[str], *, stdin: str | None = None, timeout: float = 600, on_line: LineCb = None,
    ) -> ExecResult:
        raise NotImplementedError

    async def sh(self, cmd: str, *, timeout: float = 600, on_line: LineCb = None) -> ExecResult:
        return await self.exec(["bash", "-lc", cmd], timeout=timeout, on_line=on_line)

    async def __aenter__(self) -> Sandbox:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()


class LocalSandbox(Sandbox):
    def __init__(self, host_dir: Path, env: dict[str, str] | None = None):
        self.host_dir = host_dir
        self.workdir = str(host_dir)
        self.env = {**os.environ, **(env or {})}

    async def exec(self, argv, *, stdin=None, timeout=600, on_line=None) -> ExecResult:
        return await run_proc(argv, stdin=stdin, timeout=timeout, on_line=on_line, cwd=self.workdir, env=self.env)


class DockerSandbox(Sandbox):
    workdir = "/work"

    def __init__(
        self, host_dir: Path, *, image: str, env: dict[str, str], mounts: list[str],
        memory: str = "4g", cpus: float = 2.0, network: str = "bridge",
    ):
        self.host_dir, self.image, self.env, self.mounts = host_dir, image, env, mounts
        self.memory, self.cpus, self.network = memory, cpus, network
        self.name = f"factory-{uuid.uuid4().hex[:10]}"

    async def start(self) -> None:
        argv = [
            "docker", "run", "-d", "--rm", "--name", self.name,
            "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/home/factory",
            "--memory", self.memory, "--cpus", str(self.cpus), "--network", self.network,
            "--pids-limit", "1024", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "-v", f"{self.host_dir}:/work", "-w", "/work",
        ]
        for k, v in self.env.items():
            argv += ["-e", f"{k}={v}"]
        for m in self.mounts:
            argv += ["-v", m]
        argv += [self.image, "sleep", "infinity"]
        res = await run_proc(argv, timeout=120)
        if not res.ok:
            raise RuntimeError(f"docker run failed: {res.output.strip()}")

    async def stop(self) -> None:
        await run_proc(["docker", "rm", "-f", self.name], timeout=60)

    async def exec(self, argv, *, stdin=None, timeout=600, on_line=None) -> ExecResult:
        return await run_proc(
            ["docker", "exec", "-i", "-w", "/work", self.name, *argv],
            stdin=stdin, timeout=timeout, on_line=on_line,
        )
