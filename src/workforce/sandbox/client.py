"""How the worker asks the sandbox to run one of a project's checks."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

from workforce.sandbox.server import RunResult

_SPARE_SECONDS = 30  # on top of the command's own limit, before giving up on the sandbox


@dataclass(frozen=True)
class Checks:
    """What an agent may run in its checkout: named commands the owner chose."""

    commands: dict[str, str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    timeout_seconds: int = 600

    def __bool__(self) -> bool:
        return bool(self.commands)


class Sandbox(Protocol):
    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult: ...


class SandboxError(RuntimeError):
    pass


class SandboxClient:
    def __init__(self, http: httpx.Client, url: str) -> None:
        self._http = http
        self._url = url.rstrip("/")

    def run(self, cwd: Path, command: str, checks: Checks) -> RunResult:
        body = {
            "cwd": str(cwd),
            "command": command,
            "timeout_seconds": checks.timeout_seconds,
            "links": checks.links,
        }
        try:
            response = self._http.post(
                f"{self._url}/run", json=body, timeout=checks.timeout_seconds + _SPARE_SECONDS
            )
        except httpx.HTTPError as exc:
            raise SandboxError(f"The sandbox could not be reached: {exc}") from exc
        if response.status_code != 200:
            raise SandboxError(f"The sandbox refused the run: {response.text[:300]}")
        return RunResult.model_validate(response.json())
