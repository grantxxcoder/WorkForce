"""Runs one agent on one task. The interface is small so tests can substitute a fake."""

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from claude_agent_sdk import (
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    create_sdk_mcp_server,
    query,
    tool,
)
from claude_agent_sdk.types import HookContext, HookInput, SyncHookJSONOutput
from pydantic import BaseModel

from workforce.agents.policy import (
    ADD_PACKAGE_CALL,
    REPLY_TOOL,
    RUN_TOOL,
    RUN_TOOL_CALL,
    WEB_FETCH_TOOL,
    WEB_TOOL,
    check_tool_call,
    unsupported_tools,
)
from workforce.agents.protocol import schema_for
from workforce.packages import registry
from workforce.packages.installer import Installer, InstallerError, PackageSpec
from workforce.sandbox.client import Checks, Sandbox, SandboxError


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
    reply_model: type[BaseModel]
    checks: Checks = field(default_factory=Checks)
    protected: tuple[str, ...] = ()  # project files this agent may not change
    owner_only: tuple[str, ...] = ()  # the ones among them no agent may change
    add_package: PackageSpec | None = None  # the approved package this task is to add
    web_search: bool = False  # for deciding on a package request only
    web: bool = False  # the role may search the web and read pages
    web_domains: tuple[str, ...] = ()  # if any: the only sites whose pages it may read
    agent: str = ""  # the agent's internal name, for logs; never shown to the model
    # What the agent's process runs with: its workspace's key, if not the office's login.
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentOutcome:
    ok: bool
    summary: str
    cost_usd: float = 0.0
    turns: int = 0
    structured: dict[str, Any] | None = None


class AgentRunner(Protocol):
    def run(self, request: AgentRequest) -> AgentOutcome: ...


class ClaudeAgentRunner:
    """Runs the agent through the Claude Agent SDK with tools and paths locked down."""

    def __init__(self, sandbox: Sandbox | None = None, installer: Installer | None = None) -> None:
        self._sandbox = sandbox
        self._installer = installer

    def run(self, request: AgentRequest) -> AgentOutcome:
        refused = unsupported_tools(request.allowed_tools)
        if refused:
            raise ValueError(f"Role grants tools that cannot be governed: {', '.join(refused)}")
        return asyncio.run(self._run(request))

    async def _run(self, request: AgentRequest) -> AgentOutcome:
        builtin = [name for name in request.allowed_tools if name != RUN_TOOL]
        own_tools: list[Any] = []
        granted: list[str] = []
        can_run = can_run_checks(request, self._sandbox)
        if can_run and self._sandbox is not None:
            handler = run_check_handler(request.worktree, request.checks, self._sandbox)
            own_tools.append(
                tool("run_check", describe_checks(request.checks), {"name": str})(handler)
            )
        if request.add_package is not None and self._installer is not None:
            adder = add_package_handler(request.worktree, request.add_package, self._installer)
            files = registry.ecosystem(request.add_package.ecosystem).files
            describe = f"Add {request.add_package} to {files}."
            own_tools.append(tool("add_package", describe, {})(adder))
            granted.append(ADD_PACKAGE_CALL)
        if request.web_search or request.web:
            builtin.append(WEB_TOOL)
            granted.append(WEB_TOOL)
        if request.web:
            builtin.append(WEB_FETCH_TOOL)
            granted.append(WEB_FETCH_TOOL)
        allowed = [*builtin, REPLY_TOOL, *([RUN_TOOL_CALL] if can_run else [])]
        allowed += [name for name in granted if name not in allowed]
        servers: dict[str, Any] = {}
        if own_tools:
            servers["workforce"] = create_sdk_mcp_server("workforce", tools=own_tools)
        options = ClaudeAgentOptions(
            system_prompt=request.system_prompt,
            cwd=request.worktree,
            model=request.model,
            tools=builtin,
            allowed_tools=allowed,
            mcp_servers=servers,
            env=request.env,
            permission_mode="dontAsk",  # anything not explicitly allowed is denied
            setting_sources=[],  # ignore settings files in the repo or on the host
            max_turns=request.max_turns,
            max_budget_usd=request.budget_usd,
            hooks={
                "PreToolUse": [HookMatcher(hooks=[_path_guard(request, can_run, tuple(granted))])]
            },
            # The reply must match the schema for this kind of job.
            output_format={"type": "json_schema", "schema": schema_for(request.reply_model)},
        )
        outcome = AgentOutcome(ok=False, summary="The agent ended without reporting a result.")
        async for message in query(prompt=request.prompt, options=options):
            if isinstance(message, ResultMessage):
                structured = message.structured_output
                as_text = json.dumps(structured) if isinstance(structured, dict) else None
                outcome = AgentOutcome(
                    ok=not message.is_error,
                    summary=message.result or as_text or f"Stopped: {message.subtype}",
                    cost_usd=message.total_cost_usd or 0.0,
                    turns=message.num_turns,
                    structured=structured if isinstance(structured, dict) else None,
                )
        return outcome


def can_run_checks(request: AgentRequest, sandbox: Sandbox | None) -> bool:
    allowed = RUN_TOOL in request.allowed_tools
    return sandbox is not None and allowed and bool(request.checks.plain)


def describe_checks(checks: Checks) -> str:
    names = ", ".join(sorted(checks.plain))
    return (
        f"Run one of this project's checks in your checkout, by name. Available: {names}. "
        "Returns the exit code (0 means it passed) and the end of the output."
    )


def run_check_handler(worktree: Path, checks: Checks, sandbox: Sandbox) -> Any:
    """The Run tool: the agent names a check; the owner's command for it runs sealed off."""

    async def run_check(args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name", "")).strip()
        command = checks.plain.get(name)
        if command is None:
            known = ", ".join(sorted(checks.plain))
            return _tool_text(f"There is no check called {name!r}. Available: {known}.", True)
        try:
            result = await asyncio.to_thread(sandbox.run, worktree, command, checks)
        except SandboxError as exc:
            return _tool_text(f"The check could not be run: {exc}", True)
        verdict = "PASSED" if result.exit_code == 0 else f"FAILED (exit code {result.exit_code})"
        return _tool_text(f"{name}: {verdict}\n{result.output}".strip(), False)

    return run_check


def add_package_handler(worktree: Path, package: PackageSpec, installer: Installer) -> Any:
    """The Configurator's tool: no arguments, so only the approved package can be added."""

    async def add_package(_args: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(installer.add, worktree, package)
        except InstallerError as exc:
            return _tool_text(f"{package} could not be added: {exc}", True)
        if result.exit_code != 0:
            return _tool_text(f"Adding {package} failed.\n{result.output}".strip(), True)
        files = registry.ecosystem(package.ecosystem).files
        return _tool_text(f"Added {package} to {files}.", False)

    return add_package


def _tool_text(text: str, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": is_error}


def _path_guard(request: AgentRequest, can_run: bool = False, granted: tuple[str, ...] = ()) -> Any:
    async def guard(
        hook_input: HookInput, _tool_use_id: str | None, _context: HookContext
    ) -> SyncHookJSONOutput:
        data: dict[str, Any] = dict(hook_input)
        reason = check_tool_call(
            str(data.get("tool_name", "")),
            dict(data.get("tool_input") or {}),
            worktree=request.worktree,
            write_scope=request.write_scope,
            can_run=can_run,
            protected=request.protected,
            owner_only=request.owner_only,
            granted=granted,
            web_domains=request.web_domains,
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
