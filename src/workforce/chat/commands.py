"""What the owner can say to the bot, and what each message does.

Nothing here knows which chat app is in use.
"""

import re
from collections.abc import Callable

from sqlmodel import Session, col, select

from workforce import flow, machine, scorecard, stop, teams, workspaces
from workforce import inbox as inbox_items
from workforce.board.service import Board, BoardError
from workforce.chain import OWNER
from workforce.github.client import GitHubClient, GitHubError
from workforce.labels import agent_label, one_agent
from workforce.models import Agent, AgentKind, ChatMessage, Task, TaskStatus, Team
from workforce.owner import OwnerDesk
from workforce.packages import service as packages
from workforce.reports import signoff_reports, task_report
from workforce.runs import service as runs
from workforce.status import status_report
from workforce.style import owner_style, set_owner_style
from workforce.teams import active_teams
from workforce.training import admin, incidents
from workforce.workflows import binder, designing
from workforce.workflows.morning import ask_for_one_now

HELP = """\
Just talk. The Captain replies, starts work when you ask for it, and asks if unsure.
Start with a Team Lead's name to talk to that Lead. Reply to a question to answer it.
The commands below are shortcuts.

/status - teams, agents and unfinished tasks
/workspace - which workspace this is, its key, and what it has spent against its caps
/inbox - what is waiting on you
/leads - who the Team Leads are, and the Architect
/architect [new | <message>] - the Architect: thinks a whole project through with you,
  reads everything, changes nothing; "new" starts a fresh conversation
/request <what you want done> - straight to the Captain's planning, no conversation
/morning - make the morning brief now
/binder - the Archivist brings the binder up to date now
/answer <question id> <answer>
/approve <task id> - merge its pull request and mark it done
/reject <task id> <what to change>
/report [task id] - what changed and what to check yourself
/error <error message> - have the Captain get an error fixed, ahead of other waiting work
/training - incidents, new drills and how retraining went
/train - have the Coach take the mistakes agents made on real work (they wait until you ask)
/incident <agent name>: <what went wrong> - have the Coach write a drill for it
/standard <rule> - a lasting rule for how agents work or write; everyone it covers retrains
/retrain <agent name> <drill> [condition] - have an agent retake a drill
/lessons - every rule added to a role; /lesson-remove <number> takes one out
/lesson-add <role>: <rule> - add a rule to a role yourself
/style [new text | reset] - show or change how agents write to you
/machine [80% | 6 cores | 8 GB | 6 cores 8 GB] - this machine, and what agents may use
/scorecard - first-time pass rate, cost per merged change and what needed you,
  this week against last week, by team
/runs - what is running and waiting in the factory, with time and resource estimates
/run cancel|first <number> - take a waiting run out, or put it at the front
/packages - packages agents asked for and where each request stands
/package approve|reject|retry <number> [reason] - decide a package request yourself
/retry <task id> - send a blocked task back to the stage that failed
/cancel <task id> [reason]
/dropblocked - list the blocked tasks; /dropblocked confirm cancels them all
/replan <request id> - try again to plan a request that failed
/plan-ok <plan number> - yes to a Lead's plan that waits for you (e.g. 12.1): its tasks start
/plan-redo <plan number> <what to change> - the Lead plans it again with what you said
/withdraw <request id> - take back a request that has not become work yet
/reassign <task id> <agent name>
/task <agent name>: <title> - create a task for one worker yourself
/brief <team name>: <what to deliver> - brief a Team Lead directly
/flow <team name> - how work travels through a team, step by step
/stop [why] - the kill switch: nothing new starts in any workspace; /go starts it again
/pause <team name|all> and /resume <team name|all>
/retire <team name> - a team you no longer need: no more work, gone from the office,
  history kept; /restore <team name> brings it back
/rename <room's name now>: <new name> - call a team's room something else

Nothing spends tokens by itself. The daily brief, the daily binder sweep and training
from agents' own mistakes are off: /morning, /binder and /train each run once, when you
ask. To have one run by itself, set WORKFORCE_BRIEF_DAILY=true, WORKFORCE_BINDER_DAILY=true
or WORKFORCE_TRAINING_AUTO=true in workforce.env."""


class CommandError(ValueError):
    """The owner's message could not be carried out; the text is shown to them."""


_SHORT = 16  # words; a longer message is a conversation, not an order to drop something
_DROP = re.compile(r"\b(drop|cancel|disregard|scrap|abandon|forget about|get rid of)\b", re.I)
_NOT = re.compile(r"\b(not|don't|dont|never|should i|shall i|can you|could)\b|\?", re.I)
_TASK_NUMBER = re.compile(r"\btask\s*#?(\d+)\b", re.I)
_IT = re.compile(r"\b(it|that|this|the task|that task|this task)\b", re.I)


class OwnerCommands:
    def __init__(
        self, session: Session, github: GitHubClient, person_id: int | None = None
    ) -> None:
        """``person_id`` is the workspace the message was sent in; None is the main one."""
        self._session = session
        self._github = github
        self._person = person_id
        self._desk = OwnerDesk(session, person_id)
        self._board = Board(session)

    def handle(self, text: str, *, answering_question: int | None = None) -> str:
        """Carry out one message from the owner and return the reply to show them."""
        text = text.strip()
        try:
            if answering_question is not None and not text.startswith("/"):
                return self._answer(f"{answering_question} {text}")
            if not text.startswith("/"):
                direct = self._brief_named_team(text) or self._drop_named_task(text)
                if direct:
                    return direct
                # Ordinary speech: whoever he is talking to replies, in their own time.
                halted = stop.stopped(self._session)
                if halted:
                    return f"{stop.describe(halted)} Nobody can answer until you say /go."
                self._session.add(
                    ChatMessage(
                        text=text, agent_id=self._lead_addressed(text), person_id=self._person
                    )
                )
                return ""
            name, _, argument = text.partition(" ")
            handler = self._handlers().get(name.split("@")[0].lower())
            if handler is None:
                return f"Unknown command {name}.\n\n{HELP}"
            return handler(argument.strip())
        except (CommandError, BoardError, GitHubError) as exc:
            return f"Not done: {exc}"

    def _drop_named_task(self, text: str) -> str:
        """ "Drop task 15", or "just drop it" when only one task is stuck: done by code.

        No agent is asked, so it costs nothing and cannot be turned into more work.
        Anything less clear goes to the conversation, where the agent may ask which task.
        """
        if len(text.split()) > _SHORT or not _DROP.search(text) or _NOT.search(text):
            return ""
        numbered = _TASK_NUMBER.search(text)
        blocked = self._desk.inbox().blocked
        if numbered:
            task_id = int(numbered.group(1))
        elif len(blocked) == 1 and _IT.search(text):
            task_id = _pk(blocked[0])
        else:
            return ""
        task = self._desk.cancel(task_id, "Dropped by the owner")
        return f"Dropped task {task_id}: {task.title}. Nothing is left waiting on it."

    def _handlers(self) -> dict[str, Callable[[str], str]]:
        return {
            "/start": lambda _: HELP,
            "/help": lambda _: HELP,
            "/status": lambda _: status_report(self._session, self._person),
            "/workspace": lambda _: self._workspace(),
            "/inbox": lambda _: self._inbox(),
            "/ask": self._ask,
            "/answer": self._answer,
            "/approve": self._approve,
            "/reject": self._reject,
            "/retry": self._retry,
            "/training": lambda _: admin.training_report(self._session),
            "/architect": self._architect,
            "/train": self._train,
            "/incident": self._incident,
            "/standard": self._standard,
            "/retrain": self._retrain,
            "/style": self._style,
            "/machine": self._machine,
            "/leads": self._list_leads,
            "/request": self._request,
            "/morning": self._morning,
            "/runs": lambda _: runs.report(self._session),
            "/scorecard": lambda _: scorecard.report(
                scorecard.scorecard(self._session, person_id=self._person, weeks=2)
            ),
            "/run": self._run,
            "/lessons": lambda _: admin.lessons_report(self._session),
            "/lesson-remove": self._lesson_remove,
            "/lesson-add": self._lesson_add,
            "/packages": lambda _: packages.report(self._session),
            "/package": self._package,
            "/report": self._report,
            "/error": self._error,
            "/cancel": self._cancel,
            "/dropblocked": self._drop_blocked,
            "/replan": self._replan,
            "/plan-ok": self._plan_ok,
            "/plan-redo": self._plan_redo,
            "/withdraw": self._withdraw,
            "/reassign": self._reassign,
            "/task": self._task,
            "/brief": self._brief,
            "/binder": self._binder,
            "/flow": self._flow,
            "/stop": self._stop,
            "/go": self._go,
            "/pause": lambda argument: self._set_paused(argument, True),
            "/resume": lambda argument: self._set_paused(argument, False),
            "/retire": self._retire,
            "/restore": self._restore,
            "/rename": self._rename,
        }

    def _inbox(self) -> str:
        inbox = self._desk.inbox()
        stuck = inbox_items.stuck_in_training(self._session)
        if inbox.is_empty and not stuck:
            return "Nothing needs you right now."
        lines: list[str] = []
        for question in inbox.questions:
            asker = agent_label(self._session, question.asker_id)
            lines.append(f"Question {question.id} from {asker}: {question.text}")
        lines += [
            f"Sign-off: task {task.id}, {task.title}: {task.pr_url}"
            for task in inbox.awaiting_signoff
        ]
        lines += [
            f"Blocked: task {task.id}, {task.title}: {task.blocked_reason}"
            for task in inbox.blocked
        ]
        lines += [f"Failed request {d.id}: {d.detail}" for d in inbox.failed_directives]
        lines += [f"Failed brief {b.id}: {b.detail}" for b in inbox.failed_briefs]
        lines += [
            f"Plan for brief {b.id} waits for your yes ({b.detail}): /plan-ok {b.id}.{b.plan_round}"
            f" or /plan-redo {b.id}.{b.plan_round} <what to change>"
            for b in inbox.plans_waiting
        ]
        lines += stuck  # the same list the office counts and shows
        return "\n\n".join(lines)

    def _ask(self, argument: str) -> str:
        if not argument:
            raise CommandError("Say what to ask: /ask <question>")
        self._session.add(ChatMessage(text=argument, person_id=self._person))
        return ""

    def _request(self, argument: str) -> str:
        """Straight to the Captain's planning, with no conversation first."""
        if not argument:
            raise CommandError("/request <what you want done>")
        return f"Sent to the Captain as request {self._desk.direct(argument).id}."

    def _binder(self, _: str) -> str:
        binder.ask_for_one_now(self._session)
        return "The Archivist will sweep the binder now; I'll tell you when it's done."

    def _morning(self, _: str) -> str:
        ask_for_one_now(self._session)
        return "One brief coming up, covering everything since the last one."

    def _lead_addressed(self, text: str) -> int | None:
        """Whoever the message opens with the name of ("Lena, how is it going?"): a Team
        Lead, or the Architect."""
        opening = text.split(maxsplit=1)[0].strip(",:.!?").lower() if text.split() else ""
        architect = designing.architect_of(self._session)
        for lead in [*self._leads(), *([architect] if architect else [])]:
            if lead.name.lower() == opening:
                return lead.id
        return None

    def _leads(self) -> list[Agent]:
        """This workspace's Team Leads."""
        mine = {_pk(team) for team in self._teams()}
        query = select(Agent).where(Agent.kind == AgentKind.LEAD).order_by(col(Agent.id))
        return [lead for lead in self._session.exec(query) if lead.team_id in mine]

    def _teams(self) -> list[Team]:
        """This workspace's teams that are still in the office."""
        return [team for team in active_teams(self._session) if team.person_id == self._person]

    def _flow(self, argument: str) -> str:
        """How work travels through a team, in order."""
        if not argument:
            raise CommandError("/flow <team name>")
        team = self._team_named(argument)
        whose = "its own path" if flow.own_path(team) else "this workspace's path"
        return (
            f"{team.name}: how a task travels ({whose})\n"
            f"{flow.as_text(flow.team_path(self._session, team))}\n"
            "Change it in the office: menu, Flows."
        )

    def _stop(self, argument: str) -> str:
        """The kill switch: nothing new starts anywhere until /go."""
        state = stop.stop(self._session, by="the chat", why=argument)
        return (
            f"{stop.describe(state)} Nothing new starts in any workspace; anything already "
            "running finishes. /go starts everything again."
        )

    def _go(self, _: str) -> str:
        if not stop.go(self._session):
            return "Nothing was stopped."
        return "Everything is running again."

    def _workspace(self) -> str:
        """Which workspace this conversation is, and what it has spent."""
        row = next(r for r in workspaces.listing(self._session) if r["id"] == self._person)
        cap = f"${row['monthly_cap_usd']:.2f}" if row["monthly_cap_usd"] else "no cap"
        daily = f"${row['daily_cap_usd']:.2f}" if row["daily_cap_usd"] else "no cap"
        key = (
            f"key {workspaces.KEY_PREFIX}{row['credential']}"
            if row["credential"]
            else "the office login"
        )
        lines = [
            f"Workspace: {row['name']}, on {key}.",
            f"Spent today ${row['spent_today_usd']:.2f} ({daily}); this month "
            f"${row['spent_month_usd']:.2f} ({cap}).",
        ]
        if row["held"]:
            lines.append(f"Holding all new work: {row['held']}.")
        return "\n".join(lines)

    def _list_leads(self, _: str) -> str:
        lines = []
        for lead in self._leads():
            team = self._session.get(Team, lead.team_id)
            lines.append(f"{lead.name}: {team.name if team else 'no team'}")
        architect = designing.architect_of(self._session)
        if architect is not None:
            lines.append(f"{architect.name}: the Architect, for thinking a project through")
        return (
            "\n".join(lines) + "\nStart a message with a name to talk to them."
            if lines
            else ("There are no Team Leads yet.")
        )

    def _architect(self, argument: str) -> str:
        architect = designing.architect_of(self._session)
        if architect is None:
            raise CommandError(
                'There is no Architect. Add an agent with kind = "architect" to the seed file.'
            )
        if argument.lower() == "new":
            designing.start_afresh(self._session)
            return f"A fresh conversation with {architect.name}. The earlier one is set aside."
        if argument:
            # The same as opening a message with the Architect's name.
            self._session.add(
                ChatMessage(text=argument, agent_id=architect.id, person_id=self._person)
            )
            return ""
        spent = designing.spent(self._session)
        return (
            f"{architect.name} is the Architect: reads the whole project and its plans, "
            f"changes nothing, and hands a plan to the Captain when you say go.\n"
            f'Start a message with "{architect.name}," to talk. Name a project to switch to it.\n'
            f"This conversation has cost ${spent:.2f} so far. /architect new starts a fresh one."
        )

    def _answer(self, argument: str) -> str:
        question_id, text = _id_and_text(argument, "/answer <question id> <answer>")
        self._desk.answer(question_id, text)
        return f"Answered question {question_id}. The work resumes."

    def _approve(self, argument: str) -> str:
        task = self._desk.approve(_id_only(argument, "/approve <task id>"), self._github)
        return f"Merged and done: task {task.id}, {task.title}."

    def _reject(self, argument: str) -> str:
        task_id, feedback = _id_and_text(argument, "/reject <task id> <what to change>")
        self._desk.request_changes(task_id, feedback)
        return f"Task {task_id} sent back with your feedback."

    def _report(self, argument: str) -> str:
        if argument:
            task = self._board.get_task(_id_only(argument, "/report [task id]"))
            return task_report(self._session, task)
        return (
            "\n\n".join(signoff_reports(self._session, self._person))
            or "Nothing is waiting for sign-off."
        )

    def _error(self, argument: str) -> str:
        directive = self._desk.report_error(argument)
        return f"Error report {directive.id} sent to the Captain, marked urgent."

    def _train(self, _: str) -> str:
        held = incidents.ask_for_training(self._session)
        if not held:
            return "Nothing is waiting: no agent has a mistake the Coach has not taken."
        return f"The Coach will take the {held} mistake(s) waiting and retrain who needs it."

    def _incident(self, argument: str) -> str:
        name, _, what = argument.partition(":")
        filed = admin.report_incident(self._session, name, what)
        return f"Incident {filed.id} filed for {filed.agent_label}; the Coach has it."

    def _standard(self, argument: str) -> str:
        filed = admin.set_standard(self._session, argument)
        return f"Standard {filed.id} passed to the Coach. /training shows how it goes."

    def _lesson_add(self, argument: str) -> str:
        role_name, _, rule = argument.partition(":")
        role = admin.add_owner_lesson(self._session, role_name, rule)
        return f"Added to {role.name}. It applies from their next piece of work."

    def _lesson_remove(self, argument: str) -> str:
        number = argument.strip().lstrip("#")
        removed = admin.remove_lesson(self._session, _id_only(number, "/lesson-remove <number>"))
        return f"Removed: {removed.text}"

    def _machine(self, argument: str) -> str:
        if argument:
            try:
                machine.set_share(self._session, argument.removeprefix("use").strip())
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
        return machine.describe(
            machine.profile(), machine.share(self._session), machine.walls(self._session)
        )

    def _run(self, argument: str) -> str:
        usage = "/run cancel|first <number>"
        action, number = [*argument.split(maxsplit=1), "", ""][:2]
        job_id = _id_only(number.lstrip("#"), usage)
        if action == "cancel":
            job = runs.cancel(self._session, job_id)
            return f"Run {job.id} ({job.name}) is cancelled. The agent who asked has been told."
        if action == "first":
            job = runs.move_first(self._session, job_id)
            return f"Run {job.id} ({job.name}) goes next in its lane."
        raise CommandError(usage)

    def _style(self, argument: str) -> str:
        if not argument:
            return f"How agents write to you:\n{owner_style(self._session)}"
        try:
            set_owner_style(self._session, argument)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        return "Done. Every agent follows it from their next piece of work."

    def _package(self, argument: str) -> str:
        usage = "/package approve|reject|retry <number> [reason]"
        action, number, note = [*argument.split(maxsplit=2), "", "", ""][:3]
        request = packages.get(self._session, _id_only(number.lstrip("#"), usage))
        name = packages.spec(request)
        if action == "approve":
            task = packages.approve(self._session, request, decided_by=OWNER, note=note)
            return f"Approved {name}. Task {task.id} adds it; you sign that off as usual."
        if action == "reject":
            if not note:
                raise CommandError("Say why, or what to use instead: the agent is told")
            packages.reject(self._session, request, decided_by=OWNER, note=note)
            return f"Refused {name}. The agent is told and its task resumes without it."
        if action == "retry":
            packages.retry(self._session, request)
            return f"Trying again to install {name}."
        raise CommandError(f"Usage: {usage}")

    def _retrain(self, argument: str) -> str:
        words = argument.split()
        # A role can be several words ("Software Engineer 2"): the drill's key ends the name.
        at = next(
            (i for i, word in enumerate(words) if i and admin.is_drill(self._session, word)), 1
        )
        name, drill = " ".join(words[:at]), " ".join(words[at : at + 1])
        condition = " ".join(words[at + 1 :])
        if not drill:
            raise CommandError("Use: /retrain <agent name or role> <drill> [condition]")
        admin.retrain(self._session, name, drill, condition)
        return f"{name} will take {drill} at their next free moment."

    def _retry(self, argument: str) -> str:
        task = self._board.retry(_id_only(argument, "/retry <task id>"), actor=OWNER)
        return f"Task {task.id} is back in {task.status.value}."

    def _cancel(self, argument: str) -> str:
        head, _, reason = argument.partition(" ")
        task_id = _id_only(head, "/cancel <task id> [reason]")
        self._desk.cancel(task_id, reason.strip())
        return f"Task {task_id} cancelled."

    def _drop_blocked(self, argument: str) -> str:
        if argument not in ("", "confirm"):
            raise CommandError("Use: /dropblocked [confirm]")
        blocked = self._desk.inbox().blocked
        if not blocked:
            return "Nothing is blocked."
        if not argument:
            lines = [
                f"Blocked: task {_pk(task)}, {task.title}: {task.blocked_reason}"
                for task in blocked
            ]
            lines.append("To cancel all of them, send /dropblocked confirm")
            return "\n\n".join(lines)
        dropped: list[str] = []
        failed: list[str] = []
        for task in blocked:
            task_id, title = _pk(task), task.title
            try:
                self._desk.cancel(task_id, "Dropped by the owner")
            except BoardError as exc:
                failed.append(f"Not dropped: task {task_id}, {title}: {exc}")
            else:
                dropped.append(f"Dropped task {task_id}: {title}")
        return "\n".join(dropped + failed)

    def _replan(self, argument: str) -> str:
        request_id = _id_only(argument, "/replan <request id>")
        self._desk.replan(request_id)
        return f"Request {request_id} will be planned again."

    def _plan_ok(self, argument: str) -> str:
        brief_id, plan_round = _plan_ref(argument.strip(), "/plan-ok <plan number>")
        tasks = self._desk.approve_plan(brief_id, plan_round)
        return f"Plan for brief {brief_id} approved: {len(tasks)} task(s) start."

    def _plan_redo(self, argument: str) -> str:
        ref, _, feedback = argument.strip().partition(" ")
        brief_id, plan_round = _plan_ref(ref, "/plan-redo <plan number> <what to change>")
        if not feedback.strip():
            raise CommandError("/plan-redo <plan number> <what to change>")
        self._desk.redo_plan(brief_id, feedback, plan_round)
        return f"Brief {brief_id} goes back to the Lead to plan again with what you said."

    def _withdraw(self, argument: str) -> str:
        request_id = _id_only(argument, "/withdraw <request id>")
        self._desk.withdraw(request_id)
        return f"Request {request_id} withdrawn."

    def _reassign(self, argument: str) -> str:
        task_id, name = _id_and_text(argument, "/reassign <task id> <agent name>")
        agent = self._agent_named(name, self._board.get_task(task_id).team_id)
        self._board.assign(task_id, _pk(agent), actor=OWNER)
        return f"Task {task_id} is now assigned to {agent_label(self._session, agent.id)}."

    def _task(self, argument: str) -> str:
        name, title = _name_and_text(argument, "/task <agent name>: <title>")
        agent = self._agent_named(name)
        if agent.kind is not AgentKind.WORKER or agent.team_id is None:
            raise CommandError(f"{name} is not a worker; tasks go to workers")
        task = self._board.create_task(team_id=agent.team_id, title=title, created_by=OWNER)
        self._board.assign(_pk(task), _pk(agent), actor=OWNER)
        self._board.transition(_pk(task), TaskStatus.READY, actor=OWNER)
        return f"Created task {task.id} for {agent_label(self._session, agent.id)}."

    def _brief(self, argument: str) -> str:
        name, text = _name_and_text(argument, "/brief <team name>: <what to deliver>")
        brief = self._desk.brief_team(_pk(self._team_named(name)), text)
        return f"Brief {brief.id} sent to the Lead of {name}."

    def _set_paused(self, argument: str, paused: bool) -> str:
        if not argument:
            raise CommandError("Name a team, or say all")
        chosen = self._teams() if argument.lower() == "all" else [self._team_named(argument)]
        for team in chosen:
            team.paused = paused
            self._session.add(team)
        names = ", ".join(team.name for team in chosen)
        if paused:
            return f"Paused: {names}. Jobs already running will finish; nothing new starts."
        return f"Resumed: {names}."

    def _brief_named_team(self, text: str) -> str | None:
        """A message of the form "Team name: what to do" is a brief; it needs no planning."""
        name, colon, request = text.partition(":")
        if not colon or not request.strip():
            return None
        wanted = name.strip().lower()
        named = [team for team in self._teams() if team.name.lower() == wanted]
        return self._brief(f"{named[0].name}: {request.strip()}") if named else None

    def _retire(self, argument: str) -> str:
        if not argument:
            raise CommandError("/retire <team name>")
        team, cancelled = teams.retire(self._session, argument)
        dropped = f" {cancelled} unfinished task(s) were cancelled." if cancelled else ""
        return (
            f"Retired {team.name}: it gets no more work and has left the office.{dropped} "
            f"Its history is kept; /restore {team.name} brings it back."
        )

    def _restore(self, argument: str) -> str:
        if not argument:
            raise CommandError("/restore <team name>")
        return f"{teams.restore(self._session, argument).name} is back."

    def _rename(self, argument: str) -> str:
        old, _, new = argument.partition(":")
        if not new.strip():
            raise CommandError("/rename <room's name now>: <new name>")
        team = self._team_named(old)
        was = team.name
        teams.rename(self._session, _pk(team), new)
        return f"{was} is now called {team.name}."

    def _agent_named(self, name: str, team_id: int | None = None) -> Agent:
        return one_agent(self._session, name, team_id)

    def _team_named(self, name: str) -> Team:
        """One of this workspace's teams, by name."""
        wanted = name.strip().lower()
        team = next((t for t in self._teams() if t.name.lower() == wanted), None)
        if team is None:
            known = ", ".join(t.name for t in self._teams())
            raise CommandError(f"There is no team called {name.strip()!r}. Teams: {known}")
        return team


def _pk(row: Agent | Task | Team) -> int:
    assert row.id is not None
    return row.id


def _id_only(argument: str, usage: str) -> int:
    if not argument.strip().isdigit():
        raise CommandError(f"Usage: {usage}")
    return int(argument.strip())


def _id_and_text(argument: str, usage: str) -> tuple[int, str]:
    head, _, text = argument.partition(" ")
    if not head.isdigit() or not text.strip():
        raise CommandError(f"Usage: {usage}")
    return int(head), text.strip()


def _name_and_text(argument: str, usage: str) -> tuple[str, str]:
    name, separator, text = argument.partition(":")
    if not separator or not name.strip() or not text.strip():
        raise CommandError(f"Usage: {usage}")
    return name.strip(), text.strip()


def _plan_ref(text: str, usage: str) -> tuple[int, int | None]:
    """A plan as the owner writes it: "12.2" (brief 12, its second plan), or just "12"."""
    brief, _, plan_round = text.partition(".")
    if not brief.isdigit() or (plan_round and not plan_round.isdigit()):
        raise CommandError(usage)
    return int(brief), int(plan_round) if plan_round else None
