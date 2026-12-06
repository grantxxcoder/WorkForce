"""The life of a package request: asked, decided, added by the Configurator, installed."""

from sqlmodel import Session, col, select

from workforce.board.service import Board, BoardError, NotFoundError
from workforce.chain import ChainOfCommand
from workforce.models import (
    Agent,
    PackageRequest,
    PackageStatus,
    Question,
    QuestionStatus,
    Role,
    Task,
    TaskStatus,
    Team,
    pk,
)
from workforce.packages import registry


class PackageError(BoardError):
    """A package request that cannot be carried out; the text says why."""


def spec(request: PackageRequest) -> str:
    return registry.ecosystem(request.ecosystem).spec(request.name, request.version)


def open_request(
    session: Session,
    asker: Agent,
    task: Task,
    *,
    name: str,
    version: str,
    reason: str,
    dev: bool,
    facts: str,
    ecosystem: str = registry.NPM.key,
) -> PackageRequest:
    """File the request and ask the asker's superior to decide on it."""
    kind = " (development only)" if dev else ""
    source = registry.ecosystem(ecosystem)
    text = (
        f"PACKAGE REQUEST: add {source.spec(name, version)}{kind}.\nWhy: {reason}\n\n"
        f"What {source.label} and the vulnerability database say:\n{facts}"
    )
    question = ChainOfCommand(session).ask(asker, text, task_id=task.id)
    request = PackageRequest(
        question_id=pk(question),
        task_id=pk(task),
        project_id=task.project_id,
        name=name,
        version=version,
        reason=reason,
        dev=dev,
        facts=facts,
        ecosystem=ecosystem,
    )
    session.add(request)
    session.flush()
    return request


def get(session: Session, request_id: int) -> PackageRequest:
    request = session.get(PackageRequest, request_id)
    if request is None:
        raise NotFoundError(f"Package request {request_id} does not exist")
    return request


def pending_for(session: Session, question: Question) -> PackageRequest | None:
    """The undecided request a question (at any level of escalation) is about."""
    root = ChainOfCommand(session).subject_of(question)
    return session.exec(
        select(PackageRequest).where(
            PackageRequest.question_id == root.id,
            PackageRequest.status == PackageStatus.PENDING,
        )
    ).first()


def for_install_task(session: Session, task_id: int) -> PackageRequest | None:
    """The approved request a Configurator's task is there to carry out."""
    return session.exec(
        select(PackageRequest).where(
            PackageRequest.install_task_id == task_id,
            PackageRequest.status == PackageStatus.APPROVED,
        )
    ).first()


def approve(session: Session, request: PackageRequest, *, decided_by: str, note: str) -> Task:
    """Allow the package: the Configurator gets a task to add it, and the asker waits."""
    if request.status is not PackageStatus.PENDING:
        raise PackageError(f"Package request {request.id} is already {request.status.value}")
    configurator = _configurator_for(session, request)
    if configurator is None or configurator.team_id is None:
        raise PackageError("no team on this project has a Configurator to add it")
    board = Board(session)
    original = board.get_task(request.task_id)
    same_team = configurator.team_id == original.team_id
    kind = " as a development dependency" if request.dev else ""
    task = board.create_task(
        team_id=configurator.team_id,
        title=f"Add package {spec(request)}",
        description=(
            f"Package request {request.id}, approved by {decided_by}: add {spec(request)}{kind}. "
            f"It is needed for task #{original.id} ({original.title}).\n"
            "Call the add_package tool once. It adds exactly this package to "
            f"{registry.ecosystem(request.ecosystem).files}. Do not edit those files by hand "
            "and change nothing else."
        ),
        created_by=decided_by,
        brief_id=original.brief_id if same_team else None,
        urgent=original.urgent,
    )
    board.assign(pk(task), pk(configurator), actor=decided_by)
    board.transition(pk(task), TaskStatus.READY, actor=decided_by)
    request.status = PackageStatus.APPROVED
    request.decided_by, request.note, request.install_task_id = decided_by, note, task.id
    session.add(request)
    tip = ChainOfCommand(session).tip_of(session.get_one(Question, request.question_id))
    tip.status = QuestionStatus.ON_HOLD  # answered once the package is really there
    session.add(tip)
    return task


SYSTEM = "The system"
_UNCHECKED = "could not be checked"
_NO_VULNERABILITIES = "No known vulnerabilities"


def is_clean(facts: str) -> bool:
    """Whether everything about a package was checked and nothing gave cause for doubt."""
    return _NO_VULNERABILITIES in facts and "WARNING" not in facts and _UNCHECKED not in facts


def approve_if_clean(session: Session, request: PackageRequest) -> bool:
    """Approve a request no one needs to think about. Anything doubtful is left to the
    Lead, exactly as before. Returns whether it was approved here."""
    if not is_clean(request.facts):
        return False
    try:
        approve(
            session,
            request,
            decided_by=SYSTEM,
            note="Every check came back clean, with no warnings, so no one was asked.",
        )
    except PackageError:
        return False  # nobody can add it: a person must decide what happens instead
    return True


def reject(session: Session, request: PackageRequest, *, decided_by: str, note: str) -> None:
    """Refuse the package and tell the asker why, so its task can go on without it."""
    if request.status is not PackageStatus.PENDING:
        raise PackageError(f"Package request {request.id} is already {request.status.value}")
    _close(session, request, PackageStatus.REJECTED, decided_by, note)
    _tell_asker(
        session,
        request,
        f"Package {spec(request)} was refused by {decided_by}: {note} Do not use it.",
        decided_by,
    )


def installed(session: Session, request: PackageRequest) -> None:
    request.status = PackageStatus.INSTALLED
    session.add(request)
    _tell_asker(
        session,
        request,
        f"Package {spec(request)} was approved by {request.decided_by} and is now part of "
        "the project. Continue the task and use it.",
        request.decided_by,
    )


def failed(session: Session, request: PackageRequest, why: str) -> None:
    request.status, request.note = PackageStatus.FAILED, why[:500]
    session.add(request)


def retry(session: Session, request: PackageRequest) -> None:
    if request.status is not PackageStatus.FAILED:
        raise PackageError(f"Package request {request.id} did not fail; it is {request.status}")
    request.status = PackageStatus.APPROVED
    session.add(request)


def tidy(session: Session) -> int:
    """Close requests that were settled another way. Returns how many were closed.

    The owner may answer a request in his own words, or cancel either task involved.
    """
    stale = settled_elsewhere(session)
    for request in stale:
        question = session.get_one(Question, request.question_id)
        if question.status is QuestionStatus.ANSWERED:
            by, note = question.answered_by or "", question.answer or ""
            _close(session, request, PackageStatus.REJECTED, by, note)
            continue
        note = "The task to add it was cancelled."
        _close(session, request, PackageStatus.REJECTED, request.decided_by, note)
        text = f"Package {spec(request)} was not added: {note} Do not use it."
        _tell_asker(session, request, text, request.decided_by)
    return len(stale)


def settled_elsewhere(session: Session) -> list[PackageRequest]:
    """Unfinished requests whose question was answered or whose install task was cancelled."""
    found: list[PackageRequest] = []
    for request in unfinished(session):
        question = session.get_one(Question, request.question_id)
        adding = session.get(Task, request.install_task_id) if request.install_task_id else None
        dropped = (
            request.status is PackageStatus.APPROVED
            and adding is not None
            and adding.status is TaskStatus.CANCELLED
        )
        if question.status is QuestionStatus.ANSWERED or dropped:
            found.append(request)
    return found


def unfinished(session: Session) -> list[PackageRequest]:
    waiting = (PackageStatus.PENDING, PackageStatus.APPROVED, PackageStatus.FAILED)
    query = select(PackageRequest).where(col(PackageRequest.status).in_(waiting))
    return list(session.exec(query.order_by(col(PackageRequest.id))))


def report(session: Session) -> str:
    """Every request that is not finished, then the latest finished ones, for the owner."""
    recent = session.exec(
        select(PackageRequest)
        .where(col(PackageRequest.status).in_((PackageStatus.INSTALLED, PackageStatus.REJECTED)))
        .order_by(col(PackageRequest.id).desc())
        .limit(5)
    )
    lines = [_line(request) for request in [*unfinished(session), *recent]]
    return "\n".join(lines) or "No package has been asked for yet."


def _line(request: PackageRequest) -> str:
    by = f" by {request.decided_by}" if request.decided_by else ""
    note = f": {request.note}" if request.note else ""
    return f"#{request.id} {spec(request)}, {request.status.value}{by}{note}"


def _close(
    session: Session, request: PackageRequest, status: PackageStatus, decided_by: str, note: str
) -> None:
    request.status, request.decided_by, request.note = status, decided_by, note
    session.add(request)


def _tell_asker(session: Session, request: PackageRequest, text: str, answered_by: str) -> None:
    chain = ChainOfCommand(session)
    tip = chain.tip_of(session.get_one(Question, request.question_id))
    if tip.status is not QuestionStatus.ANSWERED:
        chain.answer(pk(tip), text, answered_by=answered_by)


def _configurator_for(session: Session, request: PackageRequest) -> Agent | None:
    """A Configurator on the asker's team if there is one, else on the same project."""
    own_team = session.get_one(Task, request.task_id).team_id
    candidates = session.exec(
        select(Agent)
        .join(Role, col(Role.id) == col(Agent.role_id))
        .join(Team, col(Team.id) == col(Agent.team_id))
        .where(col(Role.config_editor).is_(True), Team.project_id == request.project_id)
        .order_by(col(Agent.id))
    ).all()
    return next((a for a in candidates if a.team_id == own_team), next(iter(candidates), None))
