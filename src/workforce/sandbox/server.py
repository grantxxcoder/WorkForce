"""The small service inside the sandbox container. It runs one command in one checkout.

It trusts its caller (only the worker can reach it) but not the command: that runs with
no network, no secrets, a time limit and the container's CPU and memory limits.
"""

import os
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
            return _run(request.command, cwd, request.timeout_seconds)
        finally:
            for link in made:
                link.unlink(missing_ok=True)

    return app


def _link_dependencies(cwd: Path, links: dict[str, str], deps: Path) -> list[Path]:
    """Point names like ``node_modules`` at the installed copy, for this run only."""
    made: list[Path] = []
    for name, source in links.items():
        target, link = Path(source).resolve(), cwd / name
        if Path(name).name != name or not target.is_relative_to(deps):
            raise HTTPException(400, f"Refusing to link {name!r} to {source!r}")
        if target.exists() and not link.exists() and not link.is_symlink():
            link.symlink_to(target, target_is_directory=target.is_dir())
            made.append(link)
    return made


def _run(command: str, cwd: Path, timeout_seconds: int) -> RunResult:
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
