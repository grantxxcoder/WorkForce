"""Finishes an approved package: once its change is merged, install it and resume the work."""

import logging
from functools import partial

from sqlalchemy import Engine
from sqlmodel import Session

from workforce.db import session_scope
from workforce.models import PackageRequest, PackageStatus, Project, Task, TaskStatus
from workforce.packages import service as packages
from workforce.workflows.base import Job, Staff

log = logging.getLogger(__name__)


class Packages:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        jobs: list[Job] = []
        for request in packages.unfinished(session):
            if request.id is None or request.status is not PackageStatus.APPROVED:
                continue
            task = session.get(Task, request.install_task_id)
            if task is not None and task.status is TaskStatus.DONE:
                jobs.append(Job(f"package:{request.id}", None, partial(self.finish, request.id)))
        if packages.settled_elsewhere(session):
            jobs.insert(0, Job("packages:tidy", None, self.tidy))
        return jobs

    def tidy(self) -> None:
        with session_scope(self._engine) as session:
            packages.tidy(session)

    def finish(self, request_id: int) -> None:
        """Never raises: a failed install is recorded and reported to the owner."""
        with session_scope(self._engine) as session:
            request = session.get_one(PackageRequest, request_id)
            if request.status is not PackageStatus.APPROVED:
                return
            project = session.get_one(Project, request.project_id)
        problem = self._install(project)
        with session_scope(self._engine) as session:
            request = session.get_one(PackageRequest, request_id)
            if problem:
                log.warning("Package request %s could not be installed: %s", request_id, problem)
                packages.failed(session, request, problem)
            else:
                packages.installed(session, request)

    def _install(self, project: Project) -> str:
        """Reinstall the project's dependencies for the sandbox. Returns what went wrong."""
        deps = self._staff.deps
        if deps.installer is None:
            return "no installer service is running"
        if not project.setup_command:
            return ""  # the project installs nothing for its checks
        try:
            deps.git.sync_clone(project.repo_owner, project.repo_name, token=deps.tokens.token())
            deps.installer.refresh(project.name)
        except Exception as exc:
            return f"{type(exc).__name__}: {exc}"
        return ""
