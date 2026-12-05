"""Deterministic limits on what an agent may touch. Prompts ask; this enforces."""

from fnmatch import fnmatch
from pathlib import Path
from typing import Any

READ_TOOLS = frozenset({"Read", "Glob", "Grep"})
WRITE_TOOLS = frozenset({"Write", "Edit"})
RUN_TOOL = "Run"
"""Runs one of the project's checks, chosen by name from a list the owner wrote, inside
the sandbox. The agent supplies no command and no path, so there is nothing to bypass."""
RUN_TOOL_CALL = "mcp__workforce__run_check"  # the name the runtime gives our Run tool

SUPPORTED_TOOLS = READ_TOOLS | WRITE_TOOLS | {RUN_TOOL}
"""Tools whose every path argument is checked below. Anything else is refused,
because a tool we cannot inspect (a shell, for example) could bypass the scope."""

REPLY_TOOL = "StructuredOutput"
"""The runtime's own tool for returning the reply in its required schema. It touches no
files, every agent needs it, and it is not something a role grants or withholds."""

_PATH_KEYS = ("file_path", "path")


def unsupported_tools(tools: list[str]) -> list[str]:
    return sorted(set(tools) - SUPPORTED_TOOLS)


def in_scope(relative_path: str, write_scope: list[str]) -> bool:
    """Match against shell-style globs. ``*`` also crosses directory separators."""
    return any(fnmatch(relative_path, pattern) for pattern in write_scope)


def out_of_scope(paths: list[str], write_scope: list[str]) -> list[str]:
    return [path for path in paths if not in_scope(path, write_scope)]


def check_tool_call(
    tool_name: str,
    tool_input: dict[str, Any],
    *,
    worktree: Path,
    write_scope: list[str],
    can_run: bool = False,
) -> str | None:
    """Return why a tool call is refused, or ``None`` if it is allowed."""
    if tool_name == REPLY_TOOL or (tool_name == RUN_TOOL_CALL and can_run):
        return None
    if tool_name not in SUPPORTED_TOOLS:
        return f"The tool {tool_name} is not permitted for this role."
    root = worktree.resolve()
    for key in _PATH_KEYS:
        value = tool_input.get(key)
        if not isinstance(value, str) or not value:
            continue
        candidate = Path(value)
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        if not resolved.is_relative_to(root):
            return f"{value} is outside your workspace."
        relative = resolved.relative_to(root).as_posix()
        if relative == ".git" or relative.startswith(".git/"):
            return "The .git directory is off limits."
        if tool_name in WRITE_TOOLS and not in_scope(relative, write_scope):
            return f"{relative} is outside your write scope ({', '.join(write_scope)})."
    return None
