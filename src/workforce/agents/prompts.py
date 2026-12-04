"""Prompt assembly. Kept short on purpose: every token here is paid on every run."""

from workforce.agents.protocol import (
    ANSWER_PREFIX,
    APPROVE,
    CHANGES_PREFIX,
    ESCALATE_PREFIX,
    NOTE_PREFIX,
    QUESTION_PREFIX,
    TEAM_NOTE_PREFIX,
)
from workforce.models import Agent, Role, Task

_STANDING_RULES = f"""\
Standing rules:
- Act only on what you were asked. You have no authority to widen the scope.
- Report only what is written in this conversation or what you read with your own tools
  during it. Never describe a check, command, file, commit or result that you did not
  actually perform or see. If you cannot verify something, say that you cannot.
- If something is ambiguous, do not guess. Ask one level up, in the way your task explains.
- Spend as few tokens as possible: read only what you need and keep replies short.
- Memory: to keep a durable fact for future work, add a line starting "{NOTE_PREFIX}" (for
  yourself) or "{TEAM_NOTE_PREFIX}" (for your whole team). At most two, and only when the
  fact will matter again."""

_OPERATING_MODEL = """\
How this workplace runs (true for everyone; plan, ask and answer accordingly):
- Workers change files only with their file tools, inside a private checkout of the
  repository. Nobody has a shell or git, and nobody can run code or tests yet.
- The system does the rest automatically for every task: it creates the branch, commits
  the worker's changes, pushes, and opens one pull request, using the worker's final
  summary as the description.
- Every finished task is then reviewed automatically: first by the team's QA reviewer,
  then by the Team Lead. Nobody creates or assigns review tasks.
- So never ask anyone to run commands, create branches, commit, push or open pull
  requests, and never wait for access to do so. A worker's job is done when the files
  are edited and the summary is written."""

Clarifications = list[tuple[str, str]]


def build_system_prompt(agent: Agent, role: Role, *, agent_notes: str, team_notes: str) -> str:
    sections = [
        f"You are {agent.name}, a {role.name}. {agent.personality}".strip(),
        f"Purpose: {role.purpose}",
        role.instructions,
        f"What you must hand back: {role.output_contract}" if role.output_contract else "",
        f"Escalate instead of assuming when: {role.escalation_rules}"
        if role.escalation_rules
        else "",
        f"You may only modify files matching: {', '.join(role.write_scope)}"
        if role.write_scope
        else "",
        _describe_tools(role),
        _OPERATING_MODEL,
        _STANDING_RULES,
        f"Your notes:\n{agent_notes}" if agent_notes else "",
        f"Your team's notes:\n{team_notes}" if team_notes else "",
    ]
    return "\n\n".join(section for section in sections if section)


def _describe_tools(role: Role) -> str:
    if not role.allowed_tools:
        return (
            "You have no tools. You cannot open files, inspect repositories or run anything; "
            "you know only what is written in this conversation."
        )
    return (
        f"Your only tools are: {', '.join(role.allowed_tools)}. They work on files inside "
        "your checkout and nothing else."
    )


def _qa(clarifications: Clarifications) -> str:
    if not clarifications:
        return ""
    pairs = "\n".join(f"Q: {question}\nA: {answer}" for question, answer in clarifications)
    return f"Answers to earlier questions:\n{pairs}"


def _join(*sections: str) -> str:
    return "\n\n".join(section for section in sections if section)


def task_prompt(task: Task, clarifications: Clarifications, feedback: list[str]) -> str:
    return _join(
        f"Task #{task.id}: {task.title}\n\n{task.description}".strip(),
        _qa(clarifications),
        "Your previous attempt is on this branch. Reviewers asked for these changes:\n"
        + "\n".join(f"- {item}" for item in feedback)
        if feedback
        else "",
        "When finished, reply with a short summary of what you changed and why. "
        f'If you cannot proceed without guessing, reply only with "{QUESTION_PREFIX}" '
        "followed by your question.",
    )


def qa_prompt(task: Task, diff: str) -> str:
    return _join(
        f"Review the work done for task #{task.id}: {task.title}\n\n{task.description}".strip(),
        f"The author's summary:\n{task.summary}",
        f"The change:\n{diff}",
        "Check that the change does what the task asks, is correct, and stays in scope. "
        "The checkout you can read is the author's branch.",
        f'Reply with "{APPROVE}" and a one-paragraph report, or "{CHANGES_PREFIX}" followed '
        "by a specific list of what must change.",
    )


def lead_review_prompt(task: Task, qa_report: str) -> str:
    return _join(
        f"Give final approval for task #{task.id}: {task.title}\n\n{task.description}".strip(),
        f"The author's summary:\n{task.summary}",
        f"QA report:\n{qa_report}" if qa_report else "No QA review was done.",
        "Rely on the reports; open files only if something looks wrong.",
        f'Reply with "{APPROVE}" and one sentence, or "{CHANGES_PREFIX}" followed by a '
        "specific list of what must change.",
    )


def answer_prompt(
    *, asker: str, question: str, context: str, clarifications: Clarifications
) -> str:
    return _join(
        f"{asker} reports to you and asks:\n{question}",
        f"It concerns:\n{context}",
        _qa(clarifications),
        "Answer only if you are sure from what is written here or what you can read "
        "yourself. Never guess.",
        f'Reply with "{ANSWER_PREFIX}" and the answer. If you cannot answer, reply with just '
        f'"{ESCALATE_PREFIX}": the question is then passed to your superior word for word. '
        f'You may add one short line after "{ESCALATE_PREFIX}:" stating a fact you know for '
        "certain that would help them; otherwise add nothing.",
    )


def captain_plan_prompt(directive: str, teams: str, clarifications: Clarifications) -> str:
    return _join(
        f"The owner asks:\n{directive}",
        _qa(clarifications),
        f"Your teams:\n{teams}",
        "Decide which teams this needs and write each a self-contained brief. Involve only "
        "the teams that are needed. If the request is unclear, ask the owner one question.",
        "Reply with JSON only, in one of these shapes:\n"
        '{"assignments": [{"team": "<team name>", "brief": "<what the team must deliver>"}]}\n'
        '{"question": "<one question for the owner>"}',
    )


def lead_plan_prompt(
    brief: str, roster: str, open_tasks: str, clarifications: Clarifications
) -> str:
    return _join(
        f"Your team has been asked to deliver:\n{brief}",
        _qa(clarifications),
        f"Your team:\n{roster}",
        f"Tasks already on the board:\n{open_tasks}" if open_tasks else "",
        "Break this into the fewest tasks that deliver it. Each task must be small enough "
        "for one pull request, self-contained, and assigned to one team member by name. "
        "Create only tasks that change files: reviewing happens automatically and reviewers "
        "take no tasks. Describe what the files must contain, not which commands to run. "
        "If the brief is unclear, ask one question instead.",
        "Reply with JSON only, in one of these shapes:\n"
        '{"tasks": [{"title": "<short>", "description": "<precise>", "assignee": "<name>"}]}\n'
        '{"question": "<one question for your superior>"}',
    )
