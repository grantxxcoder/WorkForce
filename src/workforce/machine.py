"""The machine WorkForce runs on, and how much of it agents' work may use.

Nothing here is assumed: cores, memory, GPU and disk are read from the machine at start,
so the same code makes full use of a bigger server. The owner can correct any detected
value in the settings file, and decides what share of the machine WorkForce may take.
"""

import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlmodel import Session

from workforce.config import Settings, get_settings
from workforce.models import Setting

_SHARE_KEY = "machine_share"
_WALLS_KEY = "sandbox_walls"
_EXACT_KEY = "machine_exact"
MIN_SHARE, MAX_SHARE = 0.1, 1.0
_NO_GPU = "none"


@dataclass(frozen=True)
class Machine:
    cores: int
    memory_gb: float
    gpu: str  # its name, or "" when there is none
    gpu_memory_gb: float
    disk_free_gb: float


@dataclass(frozen=True)
class Allowance:
    """What agents' runs may use, all together, at any one moment."""

    cores: int
    memory_gb: float
    share: float


def detect(data_dir: Path) -> Machine:
    gpu, gpu_memory = _detect_gpu()
    return Machine(
        cores=os.cpu_count() or 1,
        memory_gb=_detect_memory_gb(),
        gpu=gpu,
        gpu_memory_gb=gpu_memory,
        disk_free_gb=_detect_disk_gb(data_dir),
    )


def _detect_memory_gb() -> float:
    try:
        text = Path("/proc/meminfo").read_text()
        found = re.search(r"^MemTotal:\s+(\d+) kB", text, re.MULTILINE)
        kilobytes = int(found.group(1)) if found else 0
    except OSError:
        kilobytes = 0
    return round(kilobytes / 1024**2, 1)


def _detect_disk_gb(data_dir: Path) -> float:
    try:
        return round(shutil.disk_usage(data_dir).free / 1024**3, 1)
    except OSError:
        return 0.0


def _detect_gpu() -> tuple[str, float]:
    """The first NVIDIA GPU, if the machine has one and its tools are installed."""
    query = ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]
    try:
        done = subprocess.run(query, capture_output=True, text=True, timeout=10, check=True)
        name, megabytes = done.stdout.splitlines()[0].rsplit(",", 1)
        return name.strip(), round(float(megabytes) / 1024, 1)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return "", 0.0


def with_overrides(found: Machine, settings: Settings) -> Machine:
    """What was detected, corrected by anything the owner set himself."""
    gpu, gpu_memory = found.gpu, found.gpu_memory_gb
    if settings.machine_gpu.strip().lower() == _NO_GPU:
        gpu, gpu_memory = "", 0.0
    elif settings.machine_gpu.strip():
        gpu = settings.machine_gpu.strip()
        gpu_memory = settings.machine_gpu_memory_gb or found.gpu_memory_gb
    return Machine(
        cores=settings.machine_cores or found.cores,
        memory_gb=settings.machine_memory_gb or found.memory_gb,
        gpu=gpu,
        gpu_memory_gb=gpu_memory,
        disk_free_gb=found.disk_free_gb,
    )


@lru_cache
def profile() -> Machine:
    """This machine, read once per process."""
    settings = get_settings()
    return with_overrides(detect(settings.data_dir), settings)


def share(session: Session) -> float:
    """The part of the machine WorkForce may use: what the owner last chose in chat,
    else the settings file."""
    saved = session.get(Setting, _SHARE_KEY)
    chosen = float(saved.value) if saved else get_settings().machine_share
    return min(MAX_SHARE, max(MIN_SHARE, chosen))


_CORES = re.compile(r"(\d+)\s*(?:cores?|cpus?)\b", re.IGNORECASE)
_MEMORY = re.compile(r"(\d+(?:\.\d+)?)\s*(?:gb|g|gigs?|gigabytes?)\b", re.IGNORECASE)
_HOW = 'Give a share such as "80%", or exact amounts such as "6 cores", "8 GB" or both'


def set_share(session: Session, text: str) -> float:
    """Say what agents' runs may use: a share ("80%"), or exact amounts ("6 cores 8 GB").

    A share sets cores and memory together and clears any exact amounts. An exact amount
    sets only what it names and leaves the other as it was. Returns the share in force.
    """
    cores, memory = _CORES.search(text), _MEMORY.search(text)
    if cores or memory:
        if _CORES.sub("", _MEMORY.sub("", text)).strip(" ,and"):
            raise ValueError(_HOW)
        box, exact = profile(), _exact(session)
        wanted_cores = int(cores.group(1)) if cores else exact[0]
        wanted_memory = float(memory.group(1)) if memory else exact[1]
        if cores and not 1 <= wanted_cores <= box.cores:
            raise ValueError(f"This machine has {box.cores} cores; choose between 1 and that")
        if memory and not 0.5 <= wanted_memory <= box.memory_gb:
            raise ValueError(f"This machine has {box.memory_gb:g} GB; choose between 0.5 and that")
        session.merge(Setting(key=_EXACT_KEY, value=f"{wanted_cores} {wanted_memory}"))
        return share(session)
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(%?)\s*", text)
    if found is None:
        raise ValueError(_HOW)
    number = float(found.group(1))
    wanted = number / 100 if found.group(2) or number > 1 else number
    if not MIN_SHARE <= wanted <= MAX_SHARE:
        raise ValueError("The share must be between 10% and 100%")
    session.merge(Setting(key=_SHARE_KEY, value=str(wanted)))
    session.merge(Setting(key=_EXACT_KEY, value="0 0"))
    return wanted


def _exact(session: Session) -> tuple[int, float]:
    """The exact cores and memory the owner chose; zero where he chose a share instead."""
    saved = session.get(Setting, _EXACT_KEY)
    if saved is None:
        return 0, 0.0
    cores, memory = saved.value.split()
    return int(cores), float(memory)


@dataclass(frozen=True)
class Walls:
    """The sandbox container's own limits, whatever the owner chose, and any exact amounts
    he chose in place of a share. Zero: none."""

    cores: int = 0
    memory_gb: float = 0.0
    exact_cores: int = 0
    exact_memory_gb: float = 0.0


def remember_walls(session: Session, walls: Walls) -> None:
    """Record what the sandbox reported about itself, so every process sizes runs by it."""
    session.merge(Setting(key=_WALLS_KEY, value=f"{walls.cores} {walls.memory_gb}"))


def walls(session: Session) -> Walls:
    saved = session.get(Setting, _WALLS_KEY)
    cores, memory = saved.value.split() if saved else ("0", "0")
    exact_cores, exact_memory = _exact(session)
    return Walls(int(cores), float(memory), exact_cores, exact_memory)


def allowance(machine: Machine, part: float, within: Walls | None = None) -> Allowance:
    """What runs may use together: the owner's share of the machine, and never more than
    the sandbox container is itself allowed."""
    cores = max(1, math.floor(machine.cores * part))
    memory = round(machine.memory_gb * part, 1)
    if within and within.exact_cores:
        cores = min(machine.cores, within.exact_cores)
    if within and within.exact_memory_gb:
        memory = min(machine.memory_gb, within.exact_memory_gb)
    if within and within.cores:
        cores = max(1, min(cores, within.cores))
    if within and within.memory_gb:
        # Leave a little of the container for the sandbox's own process.
        memory = min(memory, round(max(0.25, within.memory_gb - 0.25), 1))
    return Allowance(cores=cores, memory_gb=memory, share=part)


def allowed(session: Session) -> Allowance:
    """The allowance in force right now."""
    return allowance(profile(), share(session), walls(session))


def _cores(count: int) -> str:
    return "1 core" if count == 1 else f"{count} cores"


def _gpu_words(machine: Machine) -> str:
    if not machine.gpu:
        return "no GPU"
    return f"GPU {machine.gpu} ({machine.gpu_memory_gb:g} GB)"


def describe(machine: Machine, part: float, within: Walls | None = None) -> str:
    """The machine and what is in force, for the owner."""
    allowed = allowance(machine, part, within)
    return (
        f"This machine: {machine.cores} cores, {machine.memory_gb:g} GB memory, "
        f"{_gpu_words(machine)}, {machine.disk_free_gb:g} GB disk free.\n"
        f"WorkForce may use {_chosen(part, within)}: {_cores(allowed.cores)} and "
        f"{allowed.memory_gb:g} GB memory for agents' runs."
        + (
            f"\nThe sandbox container itself is limited to {_cores(within.cores)} and "
            f"{within.memory_gb:g} GB (docker-compose.yml), which is what holds this down."
            if within and _held_down(machine, part, within)
            else ""
        )
    )


def _chosen(part: float, within: Walls | None) -> str:
    """How the owner put it: a share, exact amounts, or one of each."""
    cores = within.exact_cores if within else 0
    memory = within.exact_memory_gb if within else 0.0
    if cores and memory:
        return f"exactly what you set ({_cores(cores)}, {memory:g} GB)"
    if cores:
        return f"the {_cores(cores)} you set, and {part:.0%} of the memory"
    if memory:
        return f"the {memory:g} GB you set, and {part:.0%} of the cores"
    return f"{part:.0%}"


def _held_down(machine: Machine, part: float, within: Walls) -> bool:
    open_walls = Walls(0, 0.0, within.exact_cores, within.exact_memory_gb)
    return allowance(machine, part, within) != allowance(machine, part, open_walls)


def limits_for_agents(machine: Machine, part: float, within: Walls | None = None) -> str:
    """What an agent who runs things must know about the machine it is on."""
    allowed = allowance(machine, part, within)
    limits = (
        f"The machine you run on: {machine.cores} cores, {machine.memory_gb:g} GB memory, "
        f"{_gpu_words(machine)}. Everything agents run shares {_cores(allowed.cores)} and "
        f"{allowed.memory_gb:g} GB of memory. Size what you run to fit, and never plan work "
        "this machine cannot do."
    )
    if machine.gpu:
        return limits
    return (
        f"{limits} There is no GPU, so no model can be trained here. A small, quick smoke "
        "test of an idea is fine. If your task cannot be done within these limits, say so "
        "instead of trying."
    )
