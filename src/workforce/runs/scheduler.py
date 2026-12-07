"""Deciding what runs next. Plain arithmetic: no model is ever asked.

Three sizes of run. Quick ones (tests, and anything of a couple of minutes) have a lane
of their own, so they never wait behind an experiment. Medium and long ones share the
rest of the machine in strict order, and only one long run goes at a time.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import median

from workforce.machine import Allowance, Machine
from workforce.models import RunJob

QUICK, MEDIUM, LONG = "quick", "medium", "long"
QUICK_SECONDS, MEDIUM_SECONDS, LONG_SECONDS = 120, 15 * 60, 4 * 3600
_MIN_LIMIT_SECONDS = 60
_HISTORY = 5  # how many earlier runs an estimate is taken from
_HEADROOM = 1.2  # an estimate from history is a little above what was measured


def size_of(estimate_seconds: int) -> str:
    if estimate_seconds <= QUICK_SECONDS:
        return QUICK
    return MEDIUM if estimate_seconds <= MEDIUM_SECONDS else LONG


def limit_for(estimate_seconds: int, ceiling: int) -> int:
    """A run is stopped at twice its estimate, and never past the ceiling given.

    Checks are held to the owner's ``check_timeout_seconds``, so one that cannot finish
    says so instead of asking for ever longer runs the sandbox would refuse outright.
    """
    return min(max(_MIN_LIMIT_SECONDS, 2 * estimate_seconds), ceiling)


def heavy_cores(allowed: Allowance) -> int:
    """Cores that medium and long runs may hold between them: one is kept for the quick
    lane whenever there is more than one."""
    return max(1, allowed.cores - 1)


@dataclass(frozen=True)
class Estimate:
    seconds: int
    memory_gb: float
    guessed: bool  # no earlier run to go by


def did_the_work(job: RunJob) -> bool:
    """The command itself ran and gave its own verdict, so its time means something.

    A shell reports anything from 124 up when the command never really ran: stopped at a
    time limit (124), not executable (126), missing (127), killed by a signal (128 up).
    Those finish in no time and would otherwise teach the estimate that the work is
    instant, which is how a check that failed before its tools were installed can leave
    every later run of it with too little time.
    """
    return job.seconds > 0 and job.exit_code is not None and 0 <= job.exit_code < 124


OUT_OF_TIME, OUT_OF_MEMORY = 124, 137  # what the sandbox reports when it stops a run


def estimate(earlier: Sequence[RunJob], guess_seconds: int, guess_memory_gb: float) -> Estimate:
    """What a run will need: measured from its last few runs if there are any.

    A run stopped at its limit says only that the work needs more than it was given, so
    it raises the next estimate instead of being read as a measurement.
    """
    recent = list(earlier)[-_HISTORY:]
    measured = [job for job in recent if did_the_work(job)]
    out_of_time = [job for job in recent if job.exit_code == OUT_OF_TIME]
    out_of_memory = [job for job in recent if job.exit_code == OUT_OF_MEMORY]
    least_seconds = 2 * max((round(job.seconds) for job in out_of_time), default=0)
    least_memory = 2 * max((job.memory_gb for job in out_of_memory), default=0.0)
    if not measured:
        memory = max(guess_memory_gb, least_memory)
        return Estimate(max(guess_seconds, least_seconds), round(memory, 2), guessed=True)
    took = median(job.seconds for job in measured) * _HEADROOM
    memory = max(job.peak_memory_gb for job in measured) * _HEADROOM
    return Estimate(
        max(1, round(took), least_seconds),
        max(0.25, round(memory, 2), least_memory),
        guessed=False,
    )


def why_it_cannot_fit(
    *, seconds: int, cores: int, memory_gb: float, quick: bool, machine: Machine, allowed: Allowance
) -> str | None:
    """Why a run could never start on this machine, however long it waited, or ``None``."""
    most_cores = allowed.cores if quick else heavy_cores(allowed)
    if cores > most_cores:
        return (
            f"it asks for {cores} cores and a run here may use at most {most_cores} "
            f"(the machine has {machine.cores}; the owner allows {allowed.share:.0%} of it)"
        )
    if memory_gb > allowed.memory_gb:
        return (
            f"it asks for {memory_gb:g} GB of memory and runs here share {allowed.memory_gb:g} GB "
            f"(the machine has {machine.memory_gb:g} GB; the owner allows {allowed.share:.0%})"
        )
    if seconds > LONG_SECONDS:
        return f"it would take over {LONG_SECONDS // 3600} hours, the longest a run here may be"
    return None


def in_order(jobs: Iterable[RunJob]) -> list[RunJob]:
    """Urgent first, then what the owner moved up, then first come first served."""
    return sorted(jobs, key=lambda job: (not job.urgent, -job.priority, job.id or 0))


def pick(queued: Iterable[RunJob], running: Iterable[RunJob], allowed: Allowance) -> list[RunJob]:
    """The queued runs to start now, given what is running and what the machine allows."""
    running = list(running)
    cores = sum(job.cores for job in running)
    memory = sum(job.memory_gb for job in running)
    heavy = sum(job.cores for job in running if job.size != QUICK)
    long_going = any(job.size == LONG for job in running)
    start: list[RunJob] = []
    heavy_lane_waiting = False
    for job in in_order(queued):
        quick = job.size == QUICK
        if not quick and heavy_lane_waiting:
            continue  # nobody overtakes in the heavy lane, or a big run would wait for ever
        fits = cores + job.cores <= allowed.cores and memory + job.memory_gb <= allowed.memory_gb
        if not quick:
            fits = fits and heavy + job.cores <= heavy_cores(allowed)
            fits = fits and not (job.size == LONG and long_going)
        if not fits:
            heavy_lane_waiting = heavy_lane_waiting or not quick
            continue
        start.append(job)
        cores, memory = cores + job.cores, memory + job.memory_gb
        if not quick:
            heavy += job.cores
            long_going = long_going or job.size == LONG
    return start
