"""Runs one agent on one task. The interface is small so tests can substitute a fake."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, ResultMessage, query
from claude_agent_sdk.types import HookContext, HookInput, SyncHookJSONOutput

from workforce.agents.policy import check_tool_call, unsupported_tools


@dataclass(frozen=True)
class AgentRequest:
    system_prompt: str
    prompt: str
    worktree: Path
    allowed_tools: list[str]
    write_scope: list[str]
    model: str
    max_turns: int
    budget_usd: float


@dataclass(frozen=True)
class AgentOutcome:
    ok: bool
    summary: str
    cost_usd: float = 0.0
    turns: int = 0


class AgentRunner(Protocol):
    def run(self, request: AgentRequest) -> AgentOutcome: ...


class ClaudeAgentRunner:
    """Runs the agent through the Claude Agent SDK with tools and paths locked down."""

    def run(self, request: AgentRequest) -> AgentOutcome:
        refused = unsupported_tools(request.allowed_tools)
        if refused:
            raise ValueError(f"Role grants tools that cannot be governed: {', '.join(refused)}")
        return asyncio.run(self._run(request))

    async def _run(self, request: AgentRequest) -> AgentOutcome:
        options = ClaudeAgentOptions(
            system_prompt=request.system_prompt,
            cwd=request.worktree,
            model=request.model,
            tools=request.allowed_tools,
            allowed_tools=request.allowed_tools,
            permission_mode="dontAsk",  # anything not explicitly allowed is denied
            setting_sources=[],  # ignore settings files in the repo or on the host
            max_turns=request.max_turns,
            max_budget_usd=request.budget_usd,
            hooks={"PreToolUse": [HookMatcher(hooks=[_path_guard(request)])]},
        )
        outcome = AgentOutcome(ok=False, summary="The agent ended without reporting a result.")
        async for message in query(prompt=request.prompt, options=options):
            if isinstance(message, ResultMessage):
                outcome = AgentOutcome(
                    ok=not message.is_error,
                    summary=message.result or f"Stopped: {message.subtype}",
                    cost_usd=message.total_cost_usd or 0.0,
                    turns=message.num_turns,
                )
        return outcome


def _path_guard(request: AgentRequest) -> Any:
    async def guard(
        hook_input: HookInput, _tool_use_id: str | None, _context: HookContext
    ) -> SyncHookJSONOutput:
        data: dict[str, Any] = dict(hook_input)
        reason = check_tool_call(
            str(data.get("tool_name", "")),
            dict(data.get("tool_input") or {}),
            worktree=request.worktree,
            write_scope=request.write_scope,
        )
        if reason is None:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    return guard
