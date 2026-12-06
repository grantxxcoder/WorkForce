"""The installer: the one place a new package is fetched from the internet.

It runs in its own container with internet access, no secrets and no view of any agent's
checkout, and does two things only. It works out what the project's package list and lock
file look like with one approved package added (downloading nothing into the project and
running none of the package's code). And it reinstalls a project's dependencies for the sandbox,
with the owner's own setup command, after the owner has signed the change off.
"""

import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from workforce.packages import registry
from workforce.sandbox.server import RunResult, run_command
from workforce.sandbox.setup import SetupError, install, project_from_seed

_ADD_TIMEOUT_SECONDS = 300
_REFRESH_TIMEOUT_SECONDS = 1800


@dataclass(frozen=True)
class PackageSpec:
    name: str
    version: str
    dev: bool = False
    ecosystem: str = registry.NPM.key

    def __str__(self) -> str:
        return registry.ecosystem(self.ecosystem).spec(self.name, self.version)


class InstallerError(RuntimeError):
    pass


class Installer(Protocol):
    def add(self, cwd: Path, package: PackageSpec) -> RunResult: ...

    def refresh(self, project: str) -> None: ...


class AddRequest(BaseModel):
    name: str
    version: str
    dev: bool = False
    ecosystem: str = registry.NPM.key
    manifest: str  # the checkout's package.json or pyproject.toml
    lock: str | None = None  # its lock file, if it has one


class AddResult(RunResult):
    manifest: str = ""
    lock: str = ""


class RefreshRequest(BaseModel):
    project: str


def add_command(package: PackageSpec) -> str:
    """Record the package without installing it and without running any of its code."""
    if package.ecosystem == registry.PYPI.key:
        # --no-build refuses a package that could only be read by running its build code.
        words = ["uv", "add", "--no-sync", "--no-build", *(["--dev"] if package.dev else [])]
        return shlex.join([*words, str(package)])
    words = ["npm", "install", "--package-lock-only", "--ignore-scripts", "--save-exact"]
    words += ["--no-audit", "--no-fund", "--save-dev" if package.dev else "--save-prod"]
    return shlex.join([*words, str(package)])


def create_installer_app(*, repos_dir: Path, deps_dir: Path, seed_file: Path) -> FastAPI:
    app = FastAPI(title="Workforce installer")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/add")
    def add(request: AddRequest) -> AddResult:
        if request.ecosystem not in registry.ECOSYSTEMS:
            raise HTTPException(400, f"Unknown kind of project: {request.ecosystem!r}")
        problem = registry.valid(request.name, request.version, request.ecosystem)
        if problem:
            raise HTTPException(400, problem)
        package = PackageSpec(request.name, request.version, request.dev, request.ecosystem)
        files = registry.ecosystem(request.ecosystem)
        # Worked out in a scratch folder: this container never sees an agent's checkout.
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch)
            (folder / files.manifest).write_text(request.manifest)
            if request.lock is not None:
                (folder / files.lock).write_text(request.lock)
            done = run_command(add_command(package), folder, _ADD_TIMEOUT_SECONDS)
            result = AddResult(**done.model_dump())
            if done.exit_code == 0:
                result.manifest = (folder / files.manifest).read_text()
                result.lock = (folder / files.lock).read_text()
            return result

    @app.post("/refresh")
    def refresh(request: RefreshRequest) -> dict[str, str]:
        try:
            chosen = project_from_seed(seed_file, request.project)
            home = install(chosen, repos_dir=repos_dir, deps_dir=deps_dir)
        except SetupError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"installed": str(home)}

    return app


class InstallerClient:
    def __init__(self, http: httpx.Client, url: str) -> None:
        self._http = http
        self._url = url.rstrip("/")

    def add(self, cwd: Path, package: PackageSpec) -> RunResult:
        """Send the checkout's two files, and write back what the installer made of them."""
        files = registry.ecosystem(package.ecosystem)
        manifest, lock = cwd / files.manifest, cwd / files.lock
        if not manifest.is_file():
            raise InstallerError(f"This project has no {files.manifest}")
        body = {
            "name": package.name,
            "version": package.version,
            "dev": package.dev,
            "ecosystem": package.ecosystem,
            "manifest": manifest.read_text(),
            "lock": lock.read_text() if lock.is_file() else None,
        }
        result = AddResult.model_validate(self._post("add", body, _ADD_TIMEOUT_SECONDS + 30).json())
        if result.exit_code == 0:
            manifest.write_text(result.manifest)
            lock.write_text(result.lock)
        return RunResult(**result.model_dump(include={"exit_code", "output", "timed_out"}))

    def refresh(self, project: str) -> None:
        self._post("refresh", {"project": project}, _REFRESH_TIMEOUT_SECONDS)

    def _post(self, path: str, body: dict[str, object], timeout: int) -> httpx.Response:
        try:
            response = self._http.post(f"{self._url}/{path}", json=body, timeout=timeout)
        except httpx.HTTPError as exc:
            raise InstallerError(f"The installer could not be reached: {exc}") from exc
        if response.status_code != 200:
            raise InstallerError(f"The installer refused: {response.text[:300]}")
        return response
