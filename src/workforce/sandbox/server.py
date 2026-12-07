"""The small service inside the sandbox container. It runs one command in one checkout.

It trusts its caller (only the worker can reach it) but not the command: that runs with
no network, no secrets, a time limit and the container's CPU and memory limits.
"""

import contextlib
import os
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

MAX_OUTPUT_CHARS = 6000
MAX_SECONDS = 8 * 3600  # the longest this will accept for any one run
_ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/tmp",
    "CI": "1",
    "npm_config_cache": "/tmp/.npm",
    "npm_config_update_notifier": "false",
    "PYTHONDONTWRITEBYTECODE": "1",
    "UV_CACHE_DIR": "/tmp/.uv-cache",
    "UV_PYTHON_DOWNLOADS": "never",  # Python projects use the Python in this image
}
# Number-crunching libraries start one thread per core of the whole machine unless told
# otherwise; a run is told how many cores it has.
_THREAD_SETTINGS = (
    "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS", "RAYON_NUM_THREADS",
)  # fmt: skip


class RunRequest(BaseModel):
    cwd: str
    command: str
    timeout_seconds: int = Field(default=600, ge=1, le=MAX_SECONDS)
    links: dict[str, str] = Field(
        default_factory=dict,
        description="Installed dependencies to make visible for the run: name in the "
        "checkout -> directory under the dependencies folder.",
    )
    cores: int = Field(default=0, ge=0, description="Cores it may use; 0 for no limit.")
    memory_gb: float = Field(default=0.0, ge=0, description="Memory it may use; 0 for no limit.")


class RunResult(BaseModel):
    exit_code: int
    output: str
    timed_out: bool = False
    over_memory: bool = False
    seconds: float = 0.0  # how long it really took
    peak_memory_gb: float = 0.0  # the most memory it held at once


def create_sandbox_app(*, worktrees_dir: Path, deps_dir: Path) -> FastAPI:
    app = FastAPI(title="Workforce sandbox")
    worktrees, deps = worktrees_dir.resolve(), deps_dir.resolve()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/limits")
    def limits() -> dict[str, float]:
        """What this container is itself allowed, so runs are never promised more."""
        cores, memory = own_limits()
        return {"cores": cores, "memory_gb": memory}

    @app.post("/run")
    def run(request: RunRequest) -> RunResult:
        cwd = Path(request.cwd).resolve()
        if not cwd.is_dir() or not cwd.is_relative_to(worktrees) or cwd == worktrees:
            raise HTTPException(400, f"{request.cwd} is not a checkout")
        made = _link_dependencies(cwd, request.links, deps)
        try:
            return run_command(
                request.command,
                cwd,
                request.timeout_seconds,
                cores=request.cores,
                memory_gb=request.memory_gb,
            )
        finally:
            for overlay in made:
                shutil.rmtree(overlay, ignore_errors=True)  # removes links, never targets

    return app


def _link_dependencies(cwd: Path, links: dict[str, str], deps: Path) -> list[Path]:
    """Make names like ``node_modules`` available in the checkout, for this run only.

    The installed copy is read-only, but tools write scratch files beside their packages
    (Vite, for one, needs ``node_modules/.vite-temp``). So the checkout gets a real folder
    of its own whose entries point at the installed ones: reading goes to the installed
    copy, writing stays in the checkout and is thrown away afterwards.
    """
    made: list[Path] = []
    for name, source in links.items():
        target, overlay = Path(source).resolve(), cwd / name
        if Path(name).name != name or not target.is_relative_to(deps):
            raise HTTPException(400, f"Refusing to link {name!r} to {source!r}")
        if not target.is_dir() or overlay.exists() or overlay.is_symlink():
            continue
        overlay.mkdir()
        made.append(overlay)
        for entry in target.iterdir():
            (overlay / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    return made


def own_limits(root: Path = Path("/sys/fs/cgroup")) -> tuple[int, float]:
    """The cores and memory (GB) this container is limited to; zero where it is not."""
    cores, memory = 0, 0.0
    try:
        quota, period = (root / "cpu.max").read_text().split()
        if quota != "max":
            cores = max(1, int(quota) // int(period))
    except (OSError, ValueError):
        pass
    try:
        most = (root / "memory.max").read_text().strip()
        if most != "max":
            memory = round(int(most) / 1024**3, 2)
    except (OSError, ValueError):
        pass
    return cores, memory


class _Cores:
    """Hands each run its own processor cores, so one run cannot crowd out another."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy: dict[int, int] = dict.fromkeys(sorted(os.sched_getaffinity(0)), 0)

    def take(self, count: int) -> list[int]:
        with self._lock:
            quietest = sorted(self._busy, key=lambda core: (self._busy[core], core))
            chosen = quietest[: max(1, min(count, len(quietest)))]
            for core in chosen:
                self._busy[core] += 1
            return chosen

    def give_back(self, cores: list[int]) -> None:
        with self._lock:
            for core in cores:
                self._busy[core] -= 1


_CORES = _Cores()
_PAGE = os.sysconf("SC_PAGE_SIZE")
_WATCH_SECONDS = 0.25


def _memory_of_session(session_id: int) -> int:
    """Bytes of memory held right now by everything a command started."""
    total = 0
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            stat = Path(entry.path, "stat").read_text()
            # The fields after the name in brackets: state, parent, group, session, ...
            if int(stat.rsplit(")", 1)[1].split()[3]) != session_id:
                continue
            total += int(Path(entry.path, "statm").read_text().split()[1]) * _PAGE
        except (OSError, ValueError, IndexError):
            continue  # the process ended while we looked
    return total


def run_command(
    command: str, cwd: Path, timeout_seconds: int, *, cores: int = 0, memory_gb: float = 0.0
) -> RunResult:
    """Run one command to the end, or stop it when it runs out of time or memory.

    ``cores`` and ``memory_gb`` are limits; zero means no limit of that kind.
    """
    env = dict(_ENV)
    if cores:
        env |= dict.fromkeys(_THREAD_SETTINGS, str(cores))
    started = time.monotonic()
    process = subprocess.Popen(
        command,
        shell=True,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,  # so a limit can stop everything the command started
    )
    mine = _CORES.take(cores) if cores else []
    if mine:
        with contextlib.suppress(OSError):  # it may already have ended
            os.sched_setaffinity(process.pid, mine)
    chunks: deque[str] = deque()
    kept = 0

    def read() -> None:
        nonlocal kept
        assert process.stdout is not None
        for line in process.stdout:
            chunks.append(line)
            kept += len(line)
            while kept > 4 * MAX_OUTPUT_CHARS and len(chunks) > 1:
                kept -= len(chunks.popleft())

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    limit_bytes = memory_gb * 1024**3
    peak, note, timed_out, over_memory = 0, "", False, False
    try:
        while process.poll() is None:
            peak = max(peak, _memory_of_session(process.pid))
            elapsed = time.monotonic() - started
            if elapsed > timeout_seconds:
                timed_out, note = True, f"\n[stopped after {timeout_seconds} seconds]"
            elif limit_bytes and peak > limit_bytes:
                over_memory = True
                note = f"\n[stopped: it used more than its {memory_gb:g} GB of memory]"
            if note:
                os.killpg(process.pid, signal.SIGKILL)
                break
            time.sleep(_WATCH_SECONDS)
        process.wait()
        reader.join(timeout=5)
    finally:
        _CORES.give_back(mine)
    return RunResult(
        exit_code=124 if timed_out else 137 if over_memory else process.returncode,
        output=_tail("".join(chunks)) + note,
        timed_out=timed_out,
        over_memory=over_memory,
        seconds=round(time.monotonic() - started, 1),
        peak_memory_gb=round(peak / 1024**3, 2),
    )


def _tail(output: str) -> str:
    """The end of the output: that is where test and compiler failures are summarised."""
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return f"[earlier output cut]\n{output[-MAX_OUTPUT_CHARS:]}"
