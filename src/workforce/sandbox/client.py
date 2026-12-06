"""How the worker asks the sandbox to run one of a project's checks."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

from workforce.sandbox.server import RunResult

ARGS = "{args}"  # in a command: where an agent's own arguments go
_SPARE_SECONDS = 30  # on top of the command's own limit, before giving up on the sandbox


@dataclass(frozen=True)
class Checks:
    """What an agent may run in its checkout: named commands the owner chose."""

    commands: dict[str, str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    timeout_seconds: int = 600
    # Whose checks these are, so each run can be queued and shown under the right name.
    agent_id: int | None = None
    team_id: int | None = None
    project_id: int | None = None

    def __bool__(self) -> bool:
        return bool(self.commands)

    @property
    def plain(self) -> dict[str, str]:
        """Checks an agent runs and waits for: those that take no arguments."""
        return {name: text for name, text in self.commands.items() if ARGS not in text}

    @property
    def with_arguments(self) -> dict[str, str]:
        """Commands an agent supplies arguments to, such as a script to run."""
        return {name: text for name, text in self.commands.items() if ARGS in text}


@dataclass(frozen=True)
class Limits:
    """What one run may use. Zero cores or memory means no limit of that kind."""

    seconds: int
    cores: int = 0
    memory_gb: float = 0.0


class Sandbox(Protocol):
    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult: ...


class SandboxError(RuntimeError):
    pass


class SandboxClient:
    def __init__(self, http: httpx.Client, url: str) -> None:
        self._http = http
        self._url = url.rstrip("/")

    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult:
        return self.run_within(cwd, command, checks.links, Limits(checks.timeout_seconds))

    def limits(self) -> tuple[int, float]:
        """The cores and memory (GB) the sandbox container is limited to; zero: no limit."""
        try:
            response = self._http.get(f"{self._url}/limits", timeout=10)
            response.raise_for_status()
            told = response.json()
            return int(told["cores"]), float(told["memory_gb"])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise SandboxError(f"The sandbox could not be asked for its limits: {exc}") from exc

    def run_within(
        self, cwd: Path, command: str, links: dict[str, str], limits: Limits
    ) -> RunResult:
        body = {
            "cwd": str(cwd),
            "command": command,
            "timeout_seconds": limits.seconds,
            "links": links,
            "cores": limits.cores,
            "memory_gb": limits.memory_gb,
        }
        try:
            response = self._http.post(
                f"{self._url}/run", json=body, timeout=limits.seconds + _SPARE_SECONDS
            )
        except httpx.HTTPError as exc:
            raise SandboxError(f"The sandbox could not be reached: {exc}") from exc
        if response.status_code != 200:
            raise SandboxError(f"The sandbox refused the run: {response.text[:300]}")
        return RunResult.model_validate(response.json())
