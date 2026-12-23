"""How each role looks in the office, per workspace: what the Studio changes.

What a workspace has not changed is worked out in the office from the role's name, the
same everywhere (see office_static/looks.js). Only the changes are kept here.
"""

import json
import re
from typing import Any

from sqlmodel import Session, select

from workforce.board.service import BoardError
from workforce.models import Role, Setting

HAIR_STYLES = ("short", "parting", "bun", "long", "spiky")
HATS = ("none", "cap", "beanie", "headset")
_COLOUR = re.compile(r"#[0-9a-f]{6}")
_FIELDS = {"shirt", "hair", "skin", "style", "hat", "glasses"}


def _key(workspace_id: int | None) -> str:
    return f"looks:{workspace_id if workspace_id is not None else 'main'}"


def looks(session: Session, workspace_id: int | None) -> dict[str, dict[str, Any]]:
    """Role name -> the parts of its look this workspace has changed."""
    row = session.get(Setting, _key(workspace_id))
    if row is None:
        return {}
    try:
        found: dict[str, dict[str, Any]] = json.loads(row.value)
    except ValueError:
        return {}
    return found


def set_look(
    session: Session, workspace_id: int | None, role: str, look: dict[str, Any]
) -> dict[str, Any]:
    """Change how everyone with ``role`` looks in this workspace. An empty look puts the
    role back to how it looks by default."""
    if session.exec(select(Role).where(Role.name == role)).first() is None:
        raise BoardError(f"There is no role called {role!r}.")
    unknown = set(look) - _FIELDS
    if unknown:
        raise BoardError(f"A look has no {', '.join(sorted(unknown))}.")
    clean: dict[str, Any] = {}
    for field in ("shirt", "hair", "skin"):
        if field in look:
            colour = str(look[field]).lower()
            if not _COLOUR.fullmatch(colour):
                raise BoardError(f"A {field} colour is written like #4dabf7.")
            clean[field] = colour
    if "style" in look:
        if look["style"] not in HAIR_STYLES:
            raise BoardError(f"Hair is one of: {', '.join(HAIR_STYLES)}.")
        clean["style"] = look["style"]
    if "hat" in look:
        if look["hat"] not in HATS:
            raise BoardError(f"A hat is one of: {', '.join(HATS)}.")
        clean["hat"] = look["hat"]
    if "glasses" in look:
        clean["glasses"] = bool(look["glasses"])
    every = looks(session, workspace_id)
    if clean:
        every[role] = clean
    else:
        every.pop(role, None)
    session.merge(Setting(key=_key(workspace_id), value=json.dumps(every)))
    return clean
