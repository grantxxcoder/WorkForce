"""Notes files: what each agent and team remembers between runs.

When a file outgrows its limit, the whole file is first copied to a dated archive
(never deleted, so a "brain" can be reloaded) and only the most recent notes are kept.
"""

import re
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path

_MAX_NOTES_PER_RUN = 2
_MAX_NOTE_CHARS = 300


class MemoryStore:
    def __init__(self, root: Path, *, max_chars: int = 6000) -> None:
        self._root = root
        self._max_chars = max_chars
        self._lock = threading.Lock()

    def agent_notes(self, agent_name: str) -> str:
        return self._read(self._path("agents", agent_name))

    def team_notes(self, team_name: str) -> str:
        return self._read(self._path("teams", team_name))

    def remember_for_agent(self, agent_name: str, notes: list[str], *, source: str) -> None:
        self._append(self._path("agents", agent_name), notes, source)

    def remember_for_team(self, team_name: str, notes: list[str], *, source: str) -> None:
        self._append(self._path("teams", team_name), notes, source)

    def files(self) -> list[tuple[str, str, int]]:
        """Every notes file as (group, name, size in characters), for the owner to review."""
        return [
            (path.parent.parent.name, path.parent.name, len(path.read_text()))
            for path in sorted(self._root.glob("*/*/notes.md"))
        ]

    def show(self, group: str, name: str) -> str:
        return self._read(self._path(group, name))

    def clear(self, group: str, name: str) -> bool:
        """Empty a notes file, archiving it first. Returns whether there was anything."""
        path = self._path(group, name)
        with self._lock:
            content = self._read(path)
            if not content:
                return False
            self._archive(path, content)
            path.write_text("")
        return True

    def forget(self, group: str, name: str) -> bool:
        """Delete a notes file and its archives for good. Only for a deleted agent or team."""
        folder = self._path(group, name).parent
        with self._lock:
            if not folder.exists():
                return False
            shutil.rmtree(folder)
        return True

    def _path(self, group: str, name: str) -> Path:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "x"
        return self._root / group / slug / "notes.md"

    def _read(self, path: Path) -> str:
        return path.read_text() if path.exists() else ""

    def _append(self, path: Path, notes: list[str], source: str) -> None:
        # At most a couple of short notes per run, whatever the agent sends.
        notes = [" ".join(note.split())[:_MAX_NOTE_CHARS] for note in notes if note.strip()]
        notes = notes[:_MAX_NOTES_PER_RUN]
        if not notes:
            return
        today = datetime.now(UTC).date().isoformat()
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            added = "".join(f"- {today} (from {source}): {note}\n" for note in notes)
            content = self._read(path) + added
            if len(content) > self._max_chars:
                content = self._archive_and_trim(path, content)
            path.write_text(content)

    def _archive(self, path: Path, content: str) -> Path:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        archive = path.parent / "archive" / f"{stamp}.md"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(content)
        return archive

    def _archive_and_trim(self, path: Path, content: str) -> str:
        archive = self._archive(path, content)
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
