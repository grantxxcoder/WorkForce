"""The kill switch: one switch that stops the whole workforce, in every workspace.

While it is on, nothing new starts: no agent run, no experiment, no check. What is
already running cannot be cut off half way without leaving work broken, so it finishes;
each agent run is short and capped in turns and dollars. Commands still work, so the
owner can look around and turn it off again.
"""

import json
from datetime import UTC, datetime
from typing import Any

from sqlmodel import Session

from workforce.models import Setting

_KEY = "kill_switch"


def stopped(session: Session) -> dict[str, Any] | None:
    """When and why everything was stopped, or None if it is running."""
    row = session.get(Setting, _KEY)
    if row is None or not row.value:
        return None
    try:
        found: dict[str, Any] = json.loads(row.value)
    except ValueError:
        return {"since": "", "why": "", "by": ""}
    return found


def stop(session: Session, *, by: str, why: str = "") -> dict[str, Any]:
    """Stop everything. Stopping again keeps the first time and reason."""
    already = stopped(session)
    if already is not None:
        return already
    state = {"since": datetime.now(UTC).isoformat(timespec="seconds"), "by": by, "why": why.strip()}
    session.merge(Setting(key=_KEY, value=json.dumps(state)))
    session.flush()
    return state


def go(session: Session) -> bool:
    """Start again. Returns whether it had been stopped."""
    row = session.get(Setting, _KEY)
    if row is None or not row.value:
        return False
    session.delete(row)
    session.flush()
    return True


def describe(state: dict[str, Any]) -> str:
    """How the stop is told: since when, by whom, and why."""
    since = state.get("since", "")
    when = since.replace("T", " ")[:16] + " UTC" if since else "a while ago"
    why = f" Why: {state['why']}." if state.get("why") else ""
    return f"Everything has been stopped since {when}, from {state.get('by') or 'the office'}.{why}"
