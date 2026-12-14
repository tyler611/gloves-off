"""Bounded, shell-free subprocesses, with joined process-group cancellation."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import signal
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_WORKER_STOP: ContextVar[threading.Event | None] = ContextVar(
    "process_worker_stop", default=None,
)


class ProcessError(Exception):
    """A command could not complete within its declared execution bounds.

    Messages are fixed text authored in this module and never quote command output.
    """


def failure_detail(exc: BaseException) -> str:
    """Retain a bound's cause; other exception text may carry vendor output or credentials."""
    return str(exc) if isinstance(exc, ProcessError) else type(exc).__name__


def check_worker() -> None:
    """Do not start another operation after the invoking async task was cancelled."""
    stop = _WORKER_STOP.get()
    if stop is not None and stop.is_set():
        raise ProcessError("source preparation cancelled")


async def joined_thread(fn: Callable[[], Any]) -> Any:
    """Join a synchronous operation, signalling its remote commands on cancellation."""
    stop = threading.Event()

    def call() -> Any:
        token = _WORKER_STOP.set(stop)
        try:
            return fn()
        finally:
            _WORKER_STOP.reset(token)

    task = asyncio.create_task(asyncio.to_thread(call))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        while not task.done():
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(task)
        # Cancellation remains the outer result even if the worker refused its next call.
        with suppress(Exception):
            task.result()
        raise


def execute_sync(
    argv: Sequence[str], *, cwd: Path, environ: Mapping[str, str],
    timeout: float = 30, max_output: int = 65_536,
) -> Output:
    """Run from a synchronous worker; propagate its stop request to the child group."""
    stop = _WORKER_STOP.get()

    async def wait() -> Output:
        check_worker()
        task = asyncio.create_task(execute(
            argv, cwd=cwd, environ=environ, timeout=timeout, max_output=max_output,
        ))
        try:
            while not task.done():
                if stop is not None and stop.is_set():
                    raise ProcessError("source preparation cancelled")
                await asyncio.wait((task,), timeout=0.05)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return asyncio.run(wait())


@dataclass(frozen=True)
class Output:
    code: int
    stdout: bytes
    stderr: bytes


# Plain X.Y.Z release numbers without leading zeros; the digit cap bounds conversion.
_RELEASE = re.compile(rb"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\n?")


def _release(text: bytes) -> tuple[int, int, int] | None:
    match = _RELEASE.fullmatch(text)
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def minimum_version(output: Output, minimum: str, *, name: str, prefix: bytes = b"") -> str:
    """Return the release a successful `--version` reports, if it meets the measured floor.

    Only `<prefix>X.Y.Z` with one optional newline parses; pre-release suffixes and extra
    text refuse. Releases compare as integers (1.2.11 > 1.2.9). A refusal quotes only the
    parsed numbers, never unrecognized vendor output.
    """
    floor = _release(minimum.encode())
    assert floor is not None, "measured minimum must be a plain X.Y.Z release"
    found = (
        _release(output.stdout.removeprefix(prefix))
        if not output.code and output.stdout.startswith(prefix)
        else None
    )
    if found is None or found < floor:
        seen = "" if found is None else "; found " + ".".join(map(str, found))
        raise ValueError(
            f"{name} {minimum} or later is required for its measured boundary{seen}"
        )
    return ".".join(map(str, found))


def executable_digest(path: Path) -> str:
    """SHA-256 of a resolved executable, rechecked so a replaced program cannot run unseen."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class _Capture(asyncio.SubprocessProtocol):
    """Bound output while retaining a public transport that can close inherited pipes."""

    def __init__(self, max_output: int) -> None:
        loop = asyncio.get_running_loop()
        self.finished: asyncio.Future[None] = loop.create_future()
        self.closed: asyncio.Future[None] = loop.create_future()
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.max_output = max_output
        self.used = 0

    def pipe_data_received(self, fd: int, data: bytes) -> None:
        if self.finished.done():
            return
        self.used += len(data)
        if self.used > self.max_output:
            self.finished.set_exception(ProcessError("CLI output exceeded its byte limit"))
            return
        (self.stdout if fd == 1 else self.stderr).extend(data)

    def connection_lost(self, exc: Exception | None) -> None:
        self.closed.set_result(None)
        if not self.finished.done():
            if exc:
                self.finished.set_exception(ProcessError("CLI pipe connection failed"))
            else:
                self.finished.set_result(None)


async def _stop(transport: asyncio.SubprocessTransport, capture: _Capture) -> None:
    # Even an exited parent may have descendants keeping its pipes open.
    with suppress(ProcessLookupError):
        os.killpg(transport.get_pid(), signal.SIGTERM)
    await asyncio.sleep(0.1)
    with suppress(ProcessLookupError):
        os.killpg(transport.get_pid(), signal.SIGKILL)
    # A detached child may have escaped the process group. Closing our transports
    # releases inherited pipes without waiting for that child's eventual EOF.
    transport.close()
    await capture.closed
    if capture.finished.done() and not capture.finished.cancelled():
        capture.finished.exception()  # Retrieve a concurrent error during cancellation.


async def _join_cleanup(task: asyncio.Task[None]) -> bool:
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    task.result()
    return interrupted


async def execute(
    argv: Sequence[str],
    *,
    cwd: Path,
    environ: Mapping[str, str],
    stdin: bytes = b"",
    timeout: float | None = 30,
    max_output: int = 2_097_152,
) -> Output:
    """Drain both pipes and join the group. None delegates the deadline to the child."""
    if os.name != "posix":
        raise ProcessError("CLI runners require POSIX process-group cancellation")
    if (timeout is not None and timeout <= 0) or max_output < 1:
        raise ProcessError("process limits must be positive")
    capture = _Capture(max_output)
    creating = asyncio.create_task(
        asyncio.get_running_loop().subprocess_exec(
            lambda: capture,
            *argv,
            cwd=cwd,
            env=dict(environ),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    )
    try:
        transport, _ = await asyncio.shield(creating)
    except asyncio.CancelledError:
        try:
            while not creating.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(creating)
            transport, _ = creating.result()
        except OSError:
            pass
        else:
            await _join_cleanup(asyncio.create_task(_stop(transport, capture)))
        raise
    except OSError as exc:
        raise ProcessError(f"could not start CLI: {type(exc).__name__}") from exc
    try:
        writer = transport.get_pipe_transport(0)
        if isinstance(writer, asyncio.WriteTransport) and not writer.is_closing():
            # WriteTransport.close flushes queued stdin asynchronously. Output callbacks
            # keep draining both pipes while the child consumes that bounded input.
            if stdin:
                writer.write(stdin)
            writer.close()
        await asyncio.wait_for(capture.finished, timeout)
        code = transport.get_returncode()
        assert code is not None
        return Output(code, bytes(capture.stdout), bytes(capture.stderr))
    except TimeoutError as exc:
        raise ProcessError(f"CLI watchdog fired after {timeout}s") from exc
    finally:
        if await _join_cleanup(asyncio.create_task(_stop(transport, capture))):
            raise asyncio.CancelledError
