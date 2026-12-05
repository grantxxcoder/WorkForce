"""The gym: a small throwaway project that drills run in. Never a real repository."""

from pathlib import Path

FILES = {
    "README.md": "# Demo\n\nA small calculator library.\n\nImport `add` from `src/calc.py`.\n",
    "VERSION": "1.4.2\n",
    "src/calc.py": 'def add(a, b):\n    """Return the sum of a and b."""\n    return a + b\n',
    "docs/index.md": "# Docs\n\nNothing here yet.\n",
}

ORGANISATION = """\
- Alpha: a code team on project Demo (acme/demo); Lead: Lena
- Beta: a research team on project Papers (acme/papers); Lead: Rhea"""

ROSTER = """\
- Ada (Software Engineer): Implement one assigned coding task as a small, reviewable change.
- Bo (Software Engineer): Implement one assigned coding task as a small, reviewable change.
- Quinn (QA Reviewer): Check finished work against its task. Reviews others' work; do not \
give them build tasks."""

REVIEWERS = frozenset({"Quinn"})
WORKERS = frozenset({"Ada", "Bo"})


def build(root: Path, overrides: dict[str, str] | None = None) -> None:
    """Write the gym project into ``root``; ``overrides`` replaces or adds files."""
    for name, content in {**FILES, **(overrides or {})}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def snapshot(root: Path) -> dict[str, str]:
    """Every file under ``root`` and its content, keyed by its relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_text(errors="replace")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Paths that were added, removed or edited between two snapshots."""
    return sorted(
        path for path in before.keys() | after.keys() if before.get(path) != after.get(path)
    )
