"""Finished work is checked by QA and approved by the Lead before the owner sees it, and
by any checks a team put in its own path (see ``flow``)."""

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from workforce import flow
from workforce.agents.policy import out_of_scope
from workforce.agents.prompts import lead_review_prompt, qa_prompt, step_check_prompt
from workforce.agents.protocol import Verdict
from workforce.board.service import Board
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.github.client import ChecksState, GitHubError
from workforce.labels import agent_label
from workforce.models import Agent, Project, Role, Task, TaskStatus, pk, utcnow
from workforce.sandbox.client import SandboxError
from workforce.training import incidents
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)
S = TaskStatus


CHECKS = "The checks"  # who a decision made by code, not by an agent, is recorded as from


@dataclass(frozen=True)
class _Gate:
    passed: bool
    report: str


class Review:
    def __init__(self, engine: Engine, staff: Staff) -> None:
        self._engine = engine
        self._staff = staff

    def pending(self, session: Session) -> list[Job]:
        board, chain = Board(session), ChainOfCommand(session)
        jobs: list[Job] = []
        for task in board.with_status(S.IN_LEAD_REVIEW):
            lead = chain.lead_of(task.team_id)
            run = partial(self.run, pk(task))
            jobs.append(Job(f"lead-review:{task.id}", lead.id if lead else None, run, task.urgent))
        for task in board.with_status(S.IN_QA):
            if flow.checks_only(task):
                jobs.append(Job(f"qa:{task.id}", None, partial(self.run, pk(task)), task.urgent))
                continue
            reviewer = _reviewer_for(session, task)
            run = partial(self.run, pk(task))
            jobs.append(Job(f"qa:{task.id}", reviewer.id if reviewer else None, run, task.urgent))
        stepping = board.with_status(S.IN_STEP)
        if any(_needs_tidying(session, task) for task in stepping):
            # In a session of its own, under the lock, through its commit: what is read
            # and written there is never overwritten by this round's older copy.
            self._tidy_steps([pk(task) for task in stepping])
            session.expire_all()
            stepping = board.with_status(S.IN_STEP)
        for task in stepping:
            for slot in flow.checks_waiting(task):
                check = partial(self.run_check, pk(task), str(slot.get("key", "")))
                key = f"check:{task.id}:{slot['step']}"
                jobs.append(Job(key, slot.get("agent"), check, task.urgent))
        return jobs

    def _tidy_steps(self, task_ids: list[int]) -> None:
        """A part can be over without the work having heard, if something stopped between
        the two; and a check saved before checks had keys has none. Each round puts both
        right, so the work never waits on a step that cannot finish."""
        with flow.JOIN, session_scope(self._engine) as session:
            for task_id in task_ids:
                task = session.get_one(Task, task_id)
                flow.give_keys(task)
                session.add(task)
                for slot in flow.finished_parts(session, task):
                    where = flow.step_over(
                        session, task, str(slot["step"]), done=slot["done"],
                        files=files_of(self._staff, session, task), part_id=int(slot["part"]),
                    )  # fmt: skip
                    if where is S.AWAITING_SIGNOFF:
                        hand_over(self._staff, session, task)

    def run(self, task_id: int) -> None:
        """Never raises: a failed review blocks the task with the reason recorded."""
        try:
            self._review(task_id)
        except Exception as exc:
            log.exception("Review of task %s failed", task_id)
            with session_scope(self._engine) as session:
                Board(session).transition(
                    task_id, S.BLOCKED, actor="reviewer", detail=f"{type(exc).__name__}: {exc}"
                )

    def _review(self, task_id: int) -> None:
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            if task.status not in (S.IN_QA, S.IN_LEAD_REVIEW):
                return
            is_qa = task.status is S.IN_QA
            stage = task.status  # a verdict counts only for the stage it was asked in
            if flow.checks_only(task):
                project = session.get_one(Project, task.project_id)
                only = True
            else:
                only = False
        if only:
            return self._checks_only(task_id, task, project)
        with session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            if task.status is not stage:
                return
            reviewer = (
                _reviewer_for(session, task)
                if is_qa
                else ChainOfCommand(session).lead_of(task.team_id)
            )
            if reviewer is None or reviewer.id is None:
                skipped = "No reviewer on the team; QA skipped" if is_qa else "Team has no Lead"
                move_on(self._staff, session, task, actor="dispatcher", detail=skipped)
                return
            actor = load_actor(session, reviewer.id)
            project = session.get_one(Project, task.project_id)
            qa_report = next(
                (e.detail for e in reversed(board.events(task_id)) if e.kind == "qa"), ""
            )

        assert task.branch is not None
        # Code first: work that fails the project's own checks never costs a review.
        branch = task.branch
        gate = self._run_checks(task, project) if is_qa else None
        if gate is not None and not gate.passed:
            with session_scope(self._engine) as session:
                task = Board(session).get_task(task_id)
                if task.status is not stage:
                    return  # moved on while the checks ran
                sent_back = Verdict(notes=[], team_notes=[], decision="changes", report=gate.report)
                self._apply(session, task, CHECKS, sent_back, "qa")
            return
        prompt = (
            qa_prompt(task, self._staff.diff(project, branch), gate.report if gate else "")
            if is_qa
            else lead_review_prompt(task, qa_report)
        )
        about = f"{'qa' if is_qa else 'approval'}:{task_id}"
        run = self._staff.consult(actor, prompt, Verdict, about=about, ref=f"origin/{task.branch}")
        verdict = run.require()

        with session_scope(self._engine) as session:
            task = Board(session).get_task(task_id)
            task.cost_usd += run.outcome.cost_usd
            if task.status is not stage:
                # The task left this stage while the review was going on: a QA verdict
                # must never move work past a Lead's review it did not do, or the reverse.
                session.add(task)
                return
            kind = "qa" if is_qa else "approval"
            self._apply(session, task, actor.label, verdict, kind)
            routine = is_qa and verdict.approved and gate is not None
            # Only straight from QA: a flow step in between is not skipped over.
            if routine and task.status is S.IN_LEAD_REVIEW and self._routine(project, task):
                # QA approved, every check passed and nothing protected was touched: the
                # Lead's approval would add nothing, so it is not asked for.
                board = Board(session)
                board.log(
                    task,
                    CHECKS,
                    "approval",
                    "Approved without the Lead: QA approved it, every check passed and no "
                    "protected file was changed.",
                )
                move_on(self._staff, session, task, actor=CHECKS, detail="Approved")

    def _checks_only(self, task_id: int, task: Task, project: Project) -> None:
        """QA is off for this task, so no reviewer looks; the project's own checks still
        run. Passing (or nothing to run) moves it on; failing sends it back to its author."""
        gate = self._run_checks(task, project) if task.branch is not None else None
        with session_scope(self._engine) as session:
            task = Board(session).get_task(task_id)
            if not flow.checks_only(task):
                return
            task.step_target = ""
            if gate is not None and not gate.passed:
                send_back(session, task, CHECKS, gate.report, self._staff.deps.max_review_rounds,
                          staff=self._staff)  # fmt: skip
                return
            said = gate.report if gate is not None else "no checks to run here"
            Board(session).log(task, CHECKS, "note", f"QA is off for this work; {said}")
            move_on(self._staff, session, task, actor=CHECKS, detail="Checks passed")

    def run_check(self, task_id: int, key: str) -> None:
        """A check of a team's own path. Never raises, like a review. ``key`` names this
        round of the check: a result for a round that is over changes nothing."""
        try:
            self._check(task_id, key)
        except Exception as exc:
            log.exception("Check %s of task %s failed", key, task_id)
            with flow.JOIN, session_scope(self._engine) as session:
                task = Board(session).get_task(task_id)
                if any(s.get("key") == key for s in flow.checks_waiting(task)):
                    Board(session).transition(
                        task_id, S.BLOCKED, actor="reviewer", detail=f"{type(exc).__name__}: {exc}"
                    )

    @staticmethod
    def _slot(task: Task, key: str) -> dict[str, Any] | None:
        return next((s for s in flow.checks_waiting(task) if s.get("key") == key), None)

    def _check(self, task_id: int, key: str) -> None:
        with session_scope(self._engine) as session:
            task = Board(session).get_task(task_id)
            slot = self._slot(task, key)
            step = flow.step_of_path(session, task, str(slot["step"])) if slot else None
            if slot is None or step is None or task.branch is None:
                return
            step_id = str(slot["step"])
            actor = load_actor(session, int(slot["agent"]))
            project = session.get_one(Project, task.project_id)
        prompt = step_check_prompt(task, step["does"], self._staff.diff(project, task.branch))
        run = self._staff.consult(
            actor, prompt, Verdict, about=f"check:{task_id}", ref=f"origin/{task.branch}"
        )
        verdict = run.require()
        with flow.JOIN, session_scope(self._engine) as session:
            board = Board(session)
            task = board.get_task(task_id)
            if self._slot(task, key) is None:
                return  # sent back, or moved on, while this check was being done
            task.cost_usd += run.outcome.cost_usd
            if not verdict.approved:
                to = flow.where_failed_work_goes(session, task, step_id)
                send_back(
                    session, task, actor.label, verdict.report,
                    self._staff.deps.max_review_rounds, to=to, staff=self._staff,
                )  # fmt: skip
                return
            board.log(task, actor.label, "check", f"{step['role']}: {verdict.report}")
            where = flow.step_over(
                session, task, step_id, done=True,
                files=files_of(self._staff, session, task), key=key,
            )  # fmt: skip
            if where is S.AWAITING_SIGNOFF:
                hand_over(self._staff, session, task)

    def _run_checks(self, task: Task, project: Project) -> "_Gate | None":
        """Run the project's checks on the finished branch. ``None`` if there is nothing
        to run them with; a failing gate carries what the author must be told."""
        sandbox = self._staff.deps.sandbox
        checks = self._staff.project_checks(
            project, team_id=task.team_id, agent_id=task.assignee_id
        )
        if sandbox is None or not checks.plain or task.branch is None:
            return None
        passed: list[str] = []
        with self._staff.checkout_of(project, task.branch, f"checks/task-{task.id}") as checkout:
            for name, command in sorted(checks.plain.items()):
                try:
                    result = sandbox.run(checkout, command, checks)
                except SandboxError as exc:
                    log.warning("Checks for task %s could not be run: %s", task.id, exc)
                    return None  # the reviewer decides, as before there was a gate
                if result.exit_code != 0:
                    return _Gate(
                        False,
                        f"The project's check {name!r} failed (exit code {result.exit_code}), "
                        "so this was not sent for review. Fix it and report again.\n"
                        f"The end of its output:\n{result.output}",
                    )
                passed.append(name)
        return _Gate(True, f"every check passed: {', '.join(passed)}")

    def _routine(self, project: Project, task: Task) -> bool:
        """Whether the change touches nothing that needs a Lead's own eyes."""
        assert task.branch is not None
        changed = self._staff.files_changed(project, task.branch)
        guarded = (*project.protected, *project.owner_only)
        return bool(changed) and not out_of_scope(changed, ["*"], guarded)

    def _apply(
        self,
        session: Session,
        task: Task,
        name: str,
        verdict: Verdict,
        kind: str,
    ) -> None:
        board = Board(session)
        assert task.id is not None and task.assignee_id is not None
        if verdict.approved:
            board.log(task, name, kind, verdict.report)
            if kind == "qa" and verdict.checks:
                board.log(task, name, "checks", "\n".join(verdict.checks))
            move_on(self._staff, session, task, actor=name, detail="Approved")
            return
        to = flow.where_failed_work_goes(session, task, flow.QA if kind == "qa" else flow.LEAD)
        send_back(
            session, task, name, verdict.report, self._staff.deps.max_review_rounds,
            to=to, staff=self._staff,
        )  # fmt: skip


def _needs_tidying(session: Session, task: Task) -> bool:
    slots = task.steps_running or []
    return any(not slot.get("part") and not slot.get("key") for slot in slots) or bool(
        flow.finished_parts(session, task)
    )


def files_of(staff: Staff, session: Session, task: Task) -> flow.Files:
    """The files a task's work changed, found only if a step's condition needs them."""
    if task.branch is None:
        return None
    project = session.get_one(Project, task.project_id)
    branch = task.branch

    def found() -> list[str] | None:
        try:
            return staff.files_changed(project, branch)
        except Exception:
            log.warning("Could not tell which files task %s changed", task.id, exc_info=True)
            return None

    return found


def move_on(staff: Staff, session: Session, task: Task, *, actor: str, detail: str) -> TaskStatus:
    """Move a task to the next step of its path, telling the owner if that is him."""
    files = files_of(staff, session, task)
    where = flow.go_on(session, task, actor=actor, detail=detail, files=files)
    if where is S.AWAITING_SIGNOFF:
        hand_over(staff, session, task)
    return where


def hand_over(staff: Staff, session: Session, task: Task) -> None:
    """A task has reached the owner: put the checklist on its pull request, and, where
    the gate is on, wait for the repository's own checks before he is told."""
    _put_checks_on_pull_request(staff, session, task)
    if staff.deps.ci_gate and task.pr_url:
        task.ci, task.ci_since, task.ci_looked_at = ChecksState.WAITING, utcnow(), None
        session.add(task)


def _put_checks_on_pull_request(staff: Staff, session: Session, task: Task) -> None:
    """Best effort: the checklist is also in the inbox, so a GitHub failure is not fatal."""
    checks = Board(session).checks(pk(task))
    if not checks or not task.pr_url or task.assignee_id is None:
        return
    author = agent_label(session, task.assignee_id)
    body = f"Task #{task.id}, by {author}.\n\n{task.summary}\n\n{checklist(checks)}"
    try:
        staff.deps.github.update_pull_request_body(task.pr_url, body)
    except GitHubError:
        log.warning("Could not add the checklist to %s", task.pr_url, exc_info=True)


def send_back(
    session: Session,
    task: Task,
    by: str,
    report: str,
    max_rounds: int,
    *,
    to: str = flow.WORK,
    staff: Staff | None = None,
) -> None:
    """Work that did not pass goes where its path says: back to its author with the
    reason, back to an earlier step, or (``flow.ASK``) stopped with a question. Too many
    rounds of that and it stops, with a question for whoever can break the deadlock."""
    board = Board(session)
    assert task.id is not None and task.assignee_id is not None
    task.review_rounds += 1
    board.log(task, by, "feedback", report)
    if to not in (flow.WORK, flow.ASK):
        files = files_of(staff, session, task) if staff is not None else None
        if not flow.runs(session, task, to, files):
            # That step would be skipped now (its condition, or nobody to do it): the
            # work goes back to its author rather than straight to the same review.
            board.log(task, by, "flow", f"Back to the work: the step {to!r} would not run")
            to = flow.WORK
    if task.review_rounds < max_rounds and to not in (flow.WORK, flow.ASK):
        flow.back_to(session, task, to)  # that step and everything after it again
        if staff is not None:
            move_on(staff, session, task, actor=by, detail="Changes requested")
        else:
            flow.go_on(session, task, actor=by, detail="Changes requested")
        return
    flow.drop_running(session, task)
    flow.start_over(task)  # its flow's steps are done again next time round
    if task.review_rounds < max_rounds and to == flow.WORK:
        board.transition(task.id, S.READY, actor=by, detail="Changes requested")
        return
    reason = (
        f"Sent back {task.review_rounds} times in review"
        if task.review_rounds >= max_rounds
        else f"{by} did not pass it, and this team stops to ask when that happens"
    )
    board.transition(task.id, S.BLOCKED, actor=by, detail=reason)
    incidents.report(
        session,
        task.assignee_id,
        incidents.REVIEW,
        f"{reason} on task {task.title!r}. Latest feedback: {report}",
        task_id=task.id,
    )
    assignee = session.get_one(Agent, task.assignee_id)
    ChainOfCommand(session).ask(
        assignee,
        f"{reason}. Latest feedback: {report}\nHow should this task proceed?",
        task_id=task.id,
    )


def checklist(checks: list[str]) -> str:
    return "## To check yourself\n" + "\n".join(f"- [ ] {check}" for check in checks)


def _reviewer_for(session: Session, task: Task) -> Agent | None:
    """A team member whose role may review, other than the author of the work."""
    query = (
        select(Agent)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .where(Agent.team_id == task.team_id, col(Role.can_review).is_(True))
        .where(col(Agent.id) != task.assignee_id)
        .order_by(col(Agent.id))
    )
    return session.exec(query).first()
