"""Run the solver as a child process the farm can stop for good: its own process group on POSIX (the whole
tree is signalled), `taskkill /T` on Windows."""

import asyncio
import contextlib
import os
import signal
import subprocess
import sys

ENV_KEEP_EXACT = {
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "TMPDIR",
    "LANG", "LC_ALL", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "COMSPEC", "PATHEXT", "VULKAN_SDK",
    "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "LD_LIBRARY_PATH",
    # where the TinyGPU helper's Python and kernels are (docs/tinygpu.md); a hand-started worker passes them
    # on,
    # a launchd one has tinygpu.json instead. Not the helper's test-hook variables.
    "EMFDTD_TINYGPU_PYTHON", "EMFDTD_TINYGPU_CACHE",
}  # fmt: skip
ENV_KEEP_PREFIX = ("VK_", "XDG_", "EMFDTD_DEVICE_", "MESA_", "__GLX", "NVIDIA_")


def scrubbed_env(environ=None):
    """The environment the solver gets: what it needs to find the Vulkan loader and a temp folder, nothing
    else (no tokens or credentials the worker's user happens to have in the shell)."""
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if k in ENV_KEEP_EXACT or k.startswith(ENV_KEEP_PREFIX)}


class Running:
    def __init__(self, proc, stream=None):
        self.proc = proc
        self.stream = proc.stdout if stream is None else stream  # the lines pump() reads
        self.killed = False
        self.turn_timed_out = False  # pump(): the start marker never came within the wait allowed for it
        self.turn_started = False  # pump(): the start marker came (a run with no marker never sets it)
        # pump(): the child's output was read to its end (end of file), so every line it printed was seen;
        # False when the reading was cut short (a cancel or a timeout before the output closed)
        self.output_complete = False
        # Seconds between a SIGTERM and the SIGKILL, or None to SIGKILL at once. Set for a solve on an eGPU
        # (TinyGPU): emfdtd ends on SIGTERM at the next chunk (status 75 with a checkpoint folder, else 143)
        # and
        # its helper closes the card, because a helper killed mid-kernel left the card unusable for minutes
        # (2026-12-26, docs/tinygpu.md).
        self.grace_s = None
        self._terminated = False

    def kill_tree(self):
        """Stop the child and everything in its process group for good: SIGKILL at once, or with grace_s set,
        SIGTERM now and SIGKILL after grace_s seconds if it is still running (Windows: taskkill /T /F)."""
        self.killed = True
        if self.proc.returncode is not None:
            return
        if self.grace_s and sys.platform != "win32":
            if self._terminated:
                return  # asked once; the SIGKILL is already scheduled
            self._terminated = True
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            with contextlib.suppress(RuntimeError):  # no running loop: nothing can wait, kill now
                asyncio.get_running_loop().call_later(self.grace_s, self._kill_now)
                return
        self._kill_now()

    def _kill_now(self):
        """SIGKILL the child's process group (no-op once it has ended)."""
        if self.proc.returncode is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True, check=False
            )
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.proc.pid, signal.SIGKILL)


def start_time(pid):
    """When process `pid` started, as text that, with the pid, names that one process (a pid the system gives
    to another process later comes with another start time), or None when it cannot be read (no such
    process). POSIX: `ps -o lstart=` with LC_ALL=C, so the text is the same whoever reads it (the worker
    records it, `agent stop` compares it; -ww as everywhere, docs/lessons.md 43); Windows: the process's
    creation time in ticks, from PowerShell."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if sys.platform == "win32":
        argv = [
            "powershell",
            "-NoProfile",
            "-Command",
            f"(Get-Process -Id {pid}).StartTime.ToUniversalTime().Ticks",
        ]
    else:
        argv = ["ps", "-ww", "-o", "lstart=", "-p", str(pid)]
    try:
        r = subprocess.run(
            argv, capture_output=True, text=True, timeout=15, check=False, env={**os.environ, "LC_ALL": "C"}
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = " ".join((r.stdout or "").split())
    return text if r.returncode == 0 and text else None


def _kill_late(fut):
    """The start was cancelled before its caller got the handle: kill the child as soon as it exists."""
    if not fut.cancelled() and fut.exception() is None:
        fut.result().kill_tree()


async def start(argv, cwd, env=None, stdout_path=None):
    """Start argv (a list, never a shell string) with stdout and stderr merged, or, with `stdout_path`, stdout
    written straight to that file and stderr read as the lines (a dry run's stdout is one JSON document, which
    may be one line far longer than a stream reader's line limit). If the caller is cancelled while the child
    is being created, the child is killed rather than left running unowned."""
    fut = asyncio.ensure_future(_spawn(argv, cwd, env, stdout_path))
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        fut.add_done_callback(_kill_late)
        raise


async def _spawn(argv, cwd, env, stdout_path=None):
    """Create the child in its own process group (POSIX session, Windows group) so the whole tree can be
    killed; stderr goes to stdout, unless `stdout_path` names a file for stdout: stderr is then the pipe."""
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    out = open(stdout_path, "wb") if stdout_path else None  # noqa: SIM115  (closed below; the child has its own)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=scrubbed_env() if env is None else env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=out if out is not None else asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE if out is not None else asyncio.subprocess.STDOUT,
            **kwargs,
        )
    finally:
        if out is not None:
            out.close()
    return Running(proc, proc.stderr if out is not None else None)


async def _wait_for_start(running, started, wait_s):
    """True once the start marker came or the child ended, False when neither happened within `wait_s`."""
    marker = asyncio.ensure_future(started.wait())
    ended = asyncio.ensure_future(running.proc.wait())
    try:
        await asyncio.wait({marker, ended}, timeout=wait_s, return_when=asyncio.FIRST_COMPLETED)
    finally:
        marker.cancel()
        ended.cancel()
    return started.is_set() or running.proc.returncode is not None


LINE_CAP = 1 << 20  # a longer line reaches on_line in pieces of this size (the log still gets every byte)


async def _lines(stream):
    """The child's output as lines (bytes, each with its newline), from reads of up to 64 KiB. A stream
    reader's own line iteration raises on a line over its 64 KiB limit and stops reading, which leaves the
    child blocked on a full pipe; a build's or a script's output can have such a line (a one-line JSON
    document, a long link command). A line over LINE_CAP comes in pieces of LINE_CAP."""
    buf = b""
    while True:
        chunk = await stream.read(1 << 16)
        if not chunk:
            if buf:
                yield buf
            return
        buf += chunk
        start = 0
        while True:
            cut = buf.find(b"\n", start)
            if cut < 0:
                break
            yield buf[start : cut + 1]
            start = cut + 1
        buf = buf[start:]
        while len(buf) > LINE_CAP:
            yield buf[:LINE_CAP]
            buf = buf[LINE_CAP:]


async def pump(  # noqa: C901  (complexity ratchet: split when next touched)
    running, log_path, on_line, max_bytes, timeout, soft_stop=None, soft_wait=60.0,
    start_marker=None, start_wait=None, on_start=None, cancel_wait=0.0,
):  # fmt: skip
    """Copy the child's output (`running.stream`) to log_path (capped), call on_line(text) for each line, and
    wait for it to end.
    At the timeout the tree is killed, unless `soft_stop` (a function that asks the child to write a
    checkpoint and leave) is given: then the child gets `soft_wait` seconds to leave before the kill.
    With `start_marker` (a line a wrapper prints when the queue it waited in let the solver start) the
    timeout counts from that line, not from the spawn: before it, the child may wait up to `start_wait`
    seconds, its lines go to on_line but not to the log, and if the marker never comes the tree is killed
    and `running.turn_timed_out` is set. `on_start` is called when the marker arrives.
    When this is cancelled, the tree is killed and, with `cancel_wait` > 0, the output is still read until the
    child has exited (up to that many seconds; a second cancel stops the wait): the lines it prints while it
    stops can say what it held (the farm worker's card-open line, docs/farm.md "An eGPU lost while open").
    `running.output_complete` says whether the output was read to its end.
    Returns (returncode, timed_out, last_lines)."""
    last = []
    written = 0
    started = asyncio.Event() if start_marker is not None else None

    async def read():
        nonlocal written
        with open(log_path, "ab") as log:
            async for raw in _lines(running.stream):
                line = raw.decode("utf-8", "replace").rstrip()
                if started is not None and not started.is_set():
                    if line == start_marker:
                        started.set()
                        running.turn_started = True
                        if on_start is not None:
                            on_start()
                    else:
                        on_line(line)  # the queue's own words: shown as the phase, kept out of the log
                        last.append(line)  # ... but kept for the reason if the queue command fails
                        del last[:-20]
                    continue
                last.append(line)
                del last[:-20]
                if written < max_bytes:
                    log.write(raw[: max_bytes - written])
                    written += len(raw)
                on_line(line)
        running.output_complete = True

    reader = asyncio.ensure_future(read())
    timed_out = False
    try:
        if started is not None and not await _wait_for_start(running, started, start_wait):
            running.turn_timed_out = True
            running.kill_tree()
            await running.proc.wait()
            return running.proc.returncode, False, last
        await asyncio.wait_for(running.proc.wait(), timeout)
    except asyncio.TimeoutError:
        timed_out = True
        if soft_stop is not None:
            with contextlib.suppress(Exception):
                soft_stop()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(running.proc.wait(), soft_wait)
        if running.proc.returncode is None:
            running.kill_tree()
        await running.proc.wait()
    except asyncio.CancelledError:
        running.kill_tree()
        if cancel_wait > 0:
            with contextlib.suppress(asyncio.TimeoutError):  # a second cancel ends the wait (and this run)
                await asyncio.wait_for(asyncio.shield(running.proc.wait()), cancel_wait)
        raise
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(reader, 5)
    return running.proc.returncode, timed_out, last
