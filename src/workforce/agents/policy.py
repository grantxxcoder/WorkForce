"""Deterministic limits on what an agent may touch. Prompts ask; this enforces."""

import ipaddress
import socket
from collections.abc import Collection, Sequence
from fnmatch import fnmatch
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

READ_TOOLS = frozenset({"Read", "Glob", "Grep"})
WRITE_TOOLS = frozenset({"Write", "Edit"})
RUN_TOOL = "Run"
"""Runs one of the project's checks, chosen by name from a list the owner wrote, inside
the sandbox. The agent supplies no command and no path, so there is nothing to bypass."""
RUN_TOOL_CALL = "mcp__workforce__run_check"  # the name the runtime gives our Run tool
ADD_PACKAGE_CALL = "mcp__workforce__add_package"
"""Adds the one package a Configurator's task was created for. It takes no arguments."""
WEB_TOOL = "WebSearch"
"""Searching the web. Given for deciding on a package request, and to a role the owner
marked ``internet = true``. It is never listed among a role's tools."""
WEB_FETCH_TOOL = "WebFetch"
"""Reading one web page. Only for a role marked ``internet = true``, and every address
is checked by ``web_problem`` first."""
ANY_SITE = "*"
"""In a role's ``web_domains``: the owner's explicit choice to allow every public site."""
_PRIVATE_NAMES = ("localhost", ".local", ".internal", ".lan", ".home", ".corp", ".test")

SUPPORTED_TOOLS = READ_TOOLS | WRITE_TOOLS | {RUN_TOOL}
"""Tools whose every path argument is checked below. Anything else is refused,
because a tool we cannot inspect (a shell, for example) could bypass the scope."""

REPLY_TOOL = "StructuredOutput"
"""The runtime's own tool for returning the reply in its required schema. It touches no
files, every agent needs it, and it is not something a role grants or withholds."""

_PATH_KEYS = ("file_path", "path")


def unsupported_tools(tools: list[str]) -> list[str]:
    return sorted(set(tools) - SUPPORTED_TOOLS)


NEVER_WRITABLE = (
    ".env",
    ".env.local",
    ".env.production",
    "*.pem",
    "*.key",
)
"""Files that hold secrets. No role may write them, whatever its scope says."""


def _matches(relative_path: str, patterns: Sequence[str]) -> bool:
    """Match against shell-style globs. ``*`` also crosses directory separators."""
    name = relative_path.rsplit("/", 1)[-1]
    return any(fnmatch(relative_path, p) or fnmatch(name, p) for p in patterns)


def in_scope(relative_path: str, write_scope: list[str], protected: Sequence[str] = ()) -> bool:
    """Inside the role's write scope, not a secrets file, and not protected from this role.

    ``protected`` holds the project's protected patterns for a role that may not edit
    them, and is empty for one that may.
    """
    if _matches(relative_path, NEVER_WRITABLE) or _matches(relative_path, protected):
        return False
    return any(fnmatch(relative_path, pattern) for pattern in write_scope)


def out_of_scope(
    paths: list[str], write_scope: list[str], protected: Sequence[str] = ()
) -> list[str]:
    return [path for path in paths if not in_scope(path, write_scope, protected)]


def _addresses_of(host: str) -> list[str]:
    try:
        return sorted({str(found[4][0]) for found in socket.getaddrinfo(host, 443)})
    except OSError:
        return []  # it does not exist, so reading it will simply fail


def web_problem(url: str, domains: Sequence[str] = ()) -> str | None:
    """Why a web address may not be read, or ``None``.

    Only public sites over https. Nothing on this machine or its network can be reached,
    so a page cannot trick an agent into reading the workforce's own services. Only the
    sites the role lists, and their subdomains, are allowed; ``ANY_SITE`` allows all.
    """
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        return "That is not a web address."
    if parts.scheme != "https" or not host:
        return "Only https addresses can be read."
    if parts.username or parts.password or port not in (None, 443):
        return "Addresses with a login or an unusual port cannot be read."
    private = "This address is not on the public internet."
    try:
        ipaddress.ip_address(host)
        return "Read sites by name, not by number."
    except ValueError:
        pass
    if "." not in host or any(host == n.lstrip(".") or host.endswith(n) for n in _PRIVATE_NAMES):
        return private
    if any(not ipaddress.ip_address(found).is_global for found in _addresses_of(host)):
        return private
    # No list means no pages at all: reading everywhere has to be asked for by name.
    if ANY_SITE in domains:
        return None
    if not domains:
        return "This role has no sites it may read pages on."
    if not any(host == d or host.endswith(f".{d}") for d in domains):
        return f"{host} is not one of the sites this role may read: {', '.join(domains)}."
    return None


def check_tool_call(
    tool_name: str,
    tool_input: dict[str, Any],
    *,
    worktree: Path,
    write_scope: list[str],
    can_run: bool = False,
    protected: Sequence[str] = (),
    owner_only: Sequence[str] = (),
    granted: Collection[str] = (),
    web_domains: Sequence[str] = (),
) -> str | None:
    """Return why a tool call is refused, or ``None`` if it is allowed.

    ``granted`` names tools this one job was given on top of its role's, none of which
    takes a path.
    """
    if tool_name == REPLY_TOOL or (tool_name == RUN_TOOL_CALL and can_run):
        return None
    if tool_name == WEB_FETCH_TOOL and tool_name in granted:
        return web_problem(str(tool_input.get("url", "")), web_domains)
    if tool_name in granted:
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
        if tool_name in WRITE_TOOLS and _matches(relative, NEVER_WRITABLE):
            return f"{relative} may hold secrets. No agent may write it."
        if tool_name in WRITE_TOOLS and _matches(relative, owner_only):
            return f"{relative} may be changed only by the owner. No agent may write it."
        if tool_name in WRITE_TOOLS and _matches(relative, protected):
            return f"{relative} is a protected file. Only a Configurator may change it."
        if tool_name in WRITE_TOOLS and not in_scope(relative, write_scope):
            return f"{relative} is outside your write scope ({', '.join(write_scope)})."
    return None
