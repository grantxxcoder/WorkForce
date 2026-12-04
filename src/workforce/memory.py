"""Notes files: what each agent and team remembers between runs.

When a file outgrows its limit, the whole file is first copied to a dated archive
(never deleted, so a "brain" can be reloaded) and only the most recent notes are kept.
"""

import re
import threading
from datetime import UTC, datetime
from pathlib import Path


class MemoryStore:
    def __init__(self, root: Path, *, max_chars: int = 6000) -> None:
        self._root = root
        self._max_chars = max_chars
        self._lock = threading.Lock()

    def agent_notes(self, agent_name: str) -> str:
        return self._read(self._path("agents", agent_name))

    def team_notes(self, team_name: str) -> str:
        return self._read(self._path("teams", team_name))

    def remember_for_agent(self, agent_name: str, notes: list[str]) -> None:
        self._append(self._path("agents", agent_name), notes)

    def remember_for_team(self, team_name: str, notes: list[str]) -> None:
        self._append(self._path("teams", team_name), notes)

    def _path(self, group: str, name: str) -> Path:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "x"
        return self._root / group / slug / "notes.md"

    def _read(self, path: Path) -> str:
        return path.read_text() if path.exists() else ""

    def _append(self, path: Path, notes: list[str]) -> None:
        notes = [note for note in notes if note]
        if not notes:
            return
        today = datetime.now(UTC).date().isoformat()
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            content = self._read(path) + "".join(f"- {today}: {note}\n" for note in notes)
            if len(content) > self._max_chars:
                content = self._archive_and_trim(path, content)
            path.write_text(content)

    def _archive_and_trim(self, path: Path, content: str) -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        archive = path.parent / "archive" / f"{stamp}.md"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(content)
        lines = content.splitlines(keepends=True)
        kept: list[str] = []
        budget = self._max_chars // 2
        for line in reversed(lines):
            if budget - len(line) < 0:
                break
            kept.append(line)
            budget -= len(line)
        header = f"(Older notes archived in archive/{archive.name})\n"
        return header + "".join(reversed(kept))
