"""What is publicly known about a package, gathered without running any of it.

Two kinds of project are understood: JavaScript ones that take packages from npm, and
Python ones that take them from PyPI and are managed with uv. The facts go to whoever
decides on a request. Anything that cannot be checked is said to be unchecked, never
assumed to be fine.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx


@dataclass(frozen=True)
class Ecosystem:
    """Where a project's packages come from and the two files that record them."""

    key: str
    label: str
    manifest: str
    lock: str
    name_rule: re.Pattern[str]
    version_rule: re.Pattern[str]
    example_version: str
    pin: str  # what joins a name to its version

    def spec(self, name: str, version: str) -> str:
        return f"{name}{self.pin}{version}"

    @property
    def files(self) -> str:
        return f"{self.manifest} and {self.lock}"


NPM = Ecosystem(
    key="npm",
    label="npm",
    manifest="package.json",
    lock="package-lock.json",
    name_rule=re.compile(r"^(@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*$"),
    version_rule=re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$"),
    example_version="4.17.21",
    pin="@",
)
PYPI = Ecosystem(
    key="pypi",
    label="PyPI",
    manifest="pyproject.toml",
    lock="uv.lock",
    name_rule=re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$"),
    version_rule=re.compile(r"^\d+(\.\d+){0,3}((a|b|rc)\d+)?(\.post\d+)?$"),
    example_version="2.32.3",
    pin="==",
)
ECOSYSTEMS = {NPM.key: NPM, PYPI.key: PYPI}


def ecosystem(key: str) -> Ecosystem:
    return ECOSYSTEMS.get(key, NPM)


def ecosystem_of(checkout: Path) -> Ecosystem | None:
    """Which kind of project a checkout is, from the file that lists its packages."""
    for candidate in (NPM, PYPI):
        if (checkout / candidate.manifest).is_file():
            return candidate
    return None


_REGISTRY = "https://registry.npmjs.org"
_PYPI = "https://pypi.org/pypi"
_PYPI_DOWNLOADS = "https://pypistats.org/api/packages"
_DOWNLOADS = "https://api.npmjs.org/downloads/point/last-week"
_OSV = "https://api.osv.dev/v1/query"
_SCRIPTS = ("preinstall", "install", "postinstall")
# Well-known names that copycat packages imitate. A near miss is worth a second look.
_POPULAR = (
    "react", "react-dom", "lodash", "express", "axios", "chalk", "commander", "typescript",
    "webpack", "vite", "eslint", "prettier", "moment", "dayjs", "next", "vue", "jquery",
    "underscore", "request", "debug", "uuid", "zod", "tailwindcss", "date-fns", "rxjs",
)  # fmt: skip
_POPULAR_PYTHON = (
    "numpy", "pandas", "requests", "scipy", "torch", "torchaudio", "tensorflow", "matplotlib",
    "scikit-learn", "pytest", "flask", "django", "fastapi", "pydantic", "pillow", "boto3",
    "urllib3", "setuptools", "transformers", "librosa", "soundfile", "tqdm", "pyyaml", "jinja2",
)  # fmt: skip


def valid(name: str, version: str, kind: str = NPM.key) -> str | None:
    """Why a request cannot be considered at all, or ``None``."""
    where = ecosystem(kind)
    if not where.name_rule.fullmatch(name) or len(name) > 214:
        return f"{name!r} is not a valid {where.label} package name"
    if not where.version_rule.fullmatch(version):
        return f"{version!r} is not an exact version such as {where.example_version}"
    return None


def valid_somewhere(name: str, version: str) -> str | None:
    """Why no kind of project could take this request, or ``None``."""
    problems = [valid(name, version, kind) for kind in ECOSYSTEMS]
    return None if None in problems else problems[0]


def describe(http: httpx.Client, name: str, version: str, kind: str = NPM.key) -> str:
    """Plain lines of fact about one version of a package."""
    if kind == PYPI.key:
        lines = [
            *_from_pypi(http, name, version),
            _pypi_downloads(http, name),
            *_advisories(http, name, version, "PyPI"),
        ]
    else:
        lines = [
            *_from_registry(http, name, version),
            _downloads(http, name),
            *_advisories(http, name, version, "npm"),
        ]
    lookalike = _lookalike(name, _POPULAR_PYTHON if kind == PYPI.key else _POPULAR)
    if lookalike:
        lines.append(f"WARNING: the name is one slip away from the popular {lookalike!r}.")
    return "\n".join(f"- {line}" for line in lines if line)


def _get(http: httpx.Client, url: str) -> Any:
    response = http.get(url, timeout=10)
    response.raise_for_status()
    return response.json()


def _from_registry(http: httpx.Client, name: str, version: str) -> list[str]:
    try:
        data = _get(http, f"{_REGISTRY}/{quote(name, safe='@')}")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return ["WARNING: npm has no package by this name."]
        return [f"The npm registry could not be checked (HTTP {exc.response.status_code})."]
    except (httpx.HTTPError, ValueError):
        return ["The npm registry could not be checked."]
    release = (data.get("versions") or {}).get(version)
    if release is None:
        latest = (data.get("dist-tags") or {}).get("latest", "unknown")
        return [f"WARNING: version {version} does not exist. The latest is {latest}."]
    times = data.get("time") or {}
    lines = [
        f"Latest version: {(data.get('dist-tags') or {}).get('latest', 'unknown')}.",
        f"First published {_age(times.get('created'))}; this version {_age(times.get(version))}.",
        f"Licence: {release.get('license') or 'not stated'}.",
        f"Maintainers: {_names(data.get('maintainers'))}.",
    ]
    if release.get("deprecated"):
        lines.append(f"WARNING: this version is deprecated: {release['deprecated']}")
    scripts = [key for key in _SCRIPTS if key in (release.get("scripts") or {})]
    if scripts:
        lines.append(f"WARNING: it runs its own code when installed ({', '.join(scripts)}).")
    count = len(release.get("dependencies") or {})
    lines.append(f"It brings in {count} direct dependenc{'y' if count == 1 else 'ies'} of its own.")
    return lines


def _downloads(http: httpx.Client, name: str) -> str:
    try:
        weekly = int(_get(http, f"{_DOWNLOADS}/{quote(name, safe='@')}")["downloads"])
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return "Weekly downloads could not be checked."
    note = " WARNING: very few people use it." if weekly < 1000 else ""
    return f"Downloads last week: {weekly:,}.{note}"


def _from_pypi(http: httpx.Client, name: str, version: str) -> list[str]:
    try:
        data = _get(http, f"{_PYPI}/{quote(name)}/json")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return ["WARNING: PyPI has no package by this name."]
        return [f"PyPI could not be checked (HTTP {exc.response.status_code})."]
    except (httpx.HTTPError, ValueError):
        return ["PyPI could not be checked."]
    info, releases = data.get("info") or {}, data.get("releases") or {}
    files = releases.get(version)
    if not files:
        return [
            f"WARNING: version {version} does not exist. "
            f"The latest is {info.get('version', 'unknown')}."
        ]
    uploads = sorted(f["upload_time_iso_8601"] for fs in releases.values() for f in fs or [])
    this = min(f["upload_time_iso_8601"] for f in files)
    lines = [
        f"Latest version: {info.get('version', 'unknown')}.",
        f"First published {_age(uploads[0])}; this version {_age(this)}.",
        f"Licence: {_licence(info)}.",
        f"Maintainers: {_people(info)}.",
    ]
    if any(f.get("yanked") for f in files):
        lines.append("WARNING: this version was withdrawn (yanked) by its publisher.")
    if not any(f.get("packagetype") == "bdist_wheel" for f in files):
        lines.append(
            "WARNING: it has no ready-built file, so installing it runs its own build code. "
            "It cannot be added automatically."
        )
    # The list of what it needs belongs to the latest version; close enough to judge by.
    count = len([need for need in info.get("requires_dist") or [] if "extra ==" not in need])
    lines.append(f"It brings in {count} direct dependenc{'y' if count == 1 else 'ies'} of its own.")
    return lines


def _people(info: dict[str, Any]) -> str:
    named = info.get("maintainer") or info.get("author") or info.get("author_email") or ""
    return str(named).strip().rstrip(".")[:80] or "none listed"


def _licence(info: dict[str, Any]) -> str:
    stated = info.get("license_expression") or info.get("license") or ""
    return stated.splitlines()[0][:80] if stated.strip() else "not stated"


def _pypi_downloads(http: httpx.Client, name: str) -> str:
    try:
        recent = _get(http, f"{_PYPI_DOWNLOADS}/{quote(name.lower())}/recent")
        weekly = int(recent["data"]["last_week"])
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return "Weekly downloads could not be checked."
    note = " WARNING: very few people use it." if weekly < 1000 else ""
    return f"Downloads last week: {weekly:,}.{note}"


def _advisories(http: httpx.Client, name: str, version: str, source: str) -> list[str]:
    body = {"package": {"name": name, "ecosystem": source}, "version": version}
    try:
        response = http.post(_OSV, json=body, timeout=10)
        response.raise_for_status()
        found = response.json().get("vulns") or []
    except (httpx.HTTPError, ValueError):
        return ["Known vulnerabilities could not be checked."]
    if not found:
        return ["No known vulnerabilities are recorded for this version."]
    listed = [f"{item.get('id', '?')}: {item.get('summary', 'no summary')}" for item in found[:5]]
    return [
        f"WARNING: {len(found)} known vulnerabilit{'y' if len(found) == 1 else 'ies'}:",
        *listed,
    ]


def _age(stamp: str | None) -> str:
    if not stamp:
        return "at an unknown date"
    try:
        then = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return "at an unknown date"
    days = (datetime.now(UTC) - then).days
    if days < 30:
        return f"{days} days ago (WARNING: very new)"
    return f"{days // 365} years ago" if days >= 730 else f"{days // 30} months ago"


def _names(maintainers: Any) -> str:
    names = [str(m.get("name", "?")) for m in maintainers or [] if isinstance(m, dict)]
    if not names:
        return "none listed"
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def _lookalike(name: str, well_known: tuple[str, ...]) -> str | None:
    bare = name.rsplit("/", 1)[-1].lower()
    for popular in well_known:
        if bare != popular and _distance_is_one(bare, popular):
            return popular
    return None


def _distance_is_one(left: str, right: str) -> bool:
    """True when one letter was added, dropped, changed or swapped with its neighbour."""
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        differ = [i for i, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
        swapped = (
            len(differ) == 2
            and differ[1] == differ[0] + 1
            and left[differ[0]] == right[differ[1]]
            and left[differ[1]] == right[differ[0]]
        )
        return len(differ) == 1 or swapped
    longer, shorter = (left, right) if len(left) > len(right) else (right, left)
    return any(longer[:cut] + longer[cut + 1 :] == shorter for cut in range(len(longer)))
