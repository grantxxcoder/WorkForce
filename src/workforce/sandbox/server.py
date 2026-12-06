"""The small service inside the sandbox container. It runs one command in one checkout.

It trusts its caller (only the worker can reach it) but not the command: that runs with
no network, no secrets, a time limit and the container's CPU and memory limits.
"""

import os
import shutil
import signal
import subprocess
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

MAX_OUTPUT_CHARS = 6000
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


class RunRequest(BaseModel):
    cwd: str
    command: str
    timeout_seconds: int = Field(default=600, ge=1, le=3600)
    links: dict[str, str] = Field(
        default_factory=dict,
        description="Installed dependencies to make visible for the run: name in the "
        "checkout -> directory under the dependencies folder.",
    )


class RunResult(BaseModel):
    exit_code: int
    output: str
    timed_out: bool = False


def create_sandbox_app(*, worktrees_dir: Path, deps_dir: Path) -> FastAPI:
    app = FastAPI(title="Workforce sandbox")
    worktrees, deps = worktrees_dir.resolve(), deps_dir.resolve()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/run")
    def run(request: RunRequest) -> RunResult:
        cwd = Path(request.cwd).resolve()
        if not cwd.is_dir() or not cwd.is_relative_to(worktrees) or cwd == worktrees:
            raise HTTPException(400, f"{request.cwd} is not a checkout")
        made = _link_dependencies(cwd, request.links, deps)
        try:
            return run_command(request.command, cwd, request.timeout_seconds)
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


def run_command(command: str, cwd: Path, timeout_seconds: int) -> RunResult:
    process = subprocess.Popen(
        command,
        shell=True,
        cwd=cwd,
        env=_ENV,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,  # so a timeout can stop everything the command started
    )
    try:
        output, _ = process.communicate(timeout=timeout_seconds)
        return RunResult(exit_code=process.returncode, output=_tail(output))
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        output, _ = process.communicate()
        note = f"\n[stopped after {timeout_seconds} seconds]"
        return RunResult(exit_code=124, output=_tail(output) + note, timed_out=True)


def _tail(output: str) -> str:
    """The end of the output: that is where test and compiler failures are summarised."""
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return f"[earlier output cut]\n{output[-MAX_OUTPUT_CHARS:]}"
