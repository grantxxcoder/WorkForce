"""Prompt assembly. Kept short on purpose: every token here is paid on every task."""

from workforce.models import Agent, Role, Task

QUESTION_PREFIX = "QUESTION:"

_STANDING_RULES = f"""\
Standing rules:
- Do exactly the assigned task and nothing more. You have no authority to change its scope.
- If anything is ambiguous, do not guess. Stop and reply with one line starting
  "{QUESTION_PREFIX}" followed by your question. Your lead will answer.
- Spend as few tokens as possible: read only what you need and keep replies short.
- When finished, reply with a short summary of what you changed and why."""


def build_system_prompt(agent: Agent, role: Role) -> str:
    sections = [
        f"You are {agent.name}, a {role.name}. {agent.personality}".strip(),
        f"Purpose: {role.purpose}",
        role.instructions,
        f"What you must hand back: {role.output_contract}" if role.output_contract else "",
        f"Escalate instead of assuming when: {role.escalation_rules}"
        if role.escalation_rules
        else "",
        f"You may only modify files matching: {', '.join(role.write_scope)}",
        _STANDING_RULES,
    ]
    return "\n\n".join(section for section in sections if section)


def build_task_prompt(task: Task) -> str:
    return f"Task #{task.id}: {task.title}\n\n{task.description}".strip()
