"""The run queue: sizing, order, limits, history, and experiments an agent's task waits on."""

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from sqlmodel import Session, select

from tests.conftest import fresh_seed, writes
from workforce import machine
from workforce.chat.commands import OwnerCommands
from workforce.github.client import GitHubClient
from workforce.machine import Allowance, Machine
from workforce.models import Question, Role, RunJob, RunStatus
from workforce.models import TaskStatus as S
from workforce.runs import scheduler
from workforce.runs import service as runs
from workforce.runs.queue import QueuedSandbox, RunQueue
from workforce.sandbox.client import Checks, Limits
from workforce.sandbox.server import MAX_SECONDS, RunResult, run_command
from workforce.seed import seed

LAPTOP = Machine(cores=4, memory_gb=16.0, gpu="", gpu_memory_gb=0.0, disk_free_gb=100.0)
HALF = Allowance(cores=2, memory_gb=8.0, share=0.5)
WHY = "Shows whether the loss falls"


@pytest.fixture(autouse=True)
def laptop(monkeypatch):
    monkeypatch.setattr(machine, "profile", lambda: LAPTOP)


def job(number: int, size: str = "quick", *, cores: int = 1, memory: float = 1.0, **more) -> RunJob:
    return RunJob(id=number, project_id=1, name="t", key="k", command="c", size=size,
                  cores=cores, memory_gb=memory, **more)  # fmt: skip


def started(jobs: list[RunJob]) -> list[int | None]:
    return [chosen.id for chosen in jobs]


# --- the arithmetic -------------------------------------------------------------------


def test_a_run_is_sized_by_its_estimate_and_stopped_at_twice_it():
    assert [scheduler.size_of(seconds) for seconds in (30, 120, 121, 900, 901)] == [
        "quick", "quick", "medium", "medium", "long",
    ]  # fmt: skip
    assert scheduler.limit_for(300, MAX_SECONDS) == 600
    assert scheduler.limit_for(5, MAX_SECONDS) == 60  # never so tight a slow start trips it
    assert scheduler.limit_for(5000, ceiling=600) == 600  # a check may not run past its ceiling
    assert scheduler.limit_for(9 * 3600, MAX_SECONDS) == MAX_SECONDS  # nor past the sandbox


def test_the_first_estimate_is_a_guess_and_later_ones_are_measured():
    first = scheduler.estimate([], 600, 2.0)
    assert (first.seconds, first.memory_gb, first.guessed) == (600, 2.0, True)
    ran = [
        job(n, seconds=took, peak_memory_gb=0.5, exit_code=0, status=RunStatus.DONE)
        for n, took in enumerate((100, 300, 200))
    ]
    measured = scheduler.estimate(ran, 600, 2.0)
    assert (measured.seconds, measured.memory_gb, measured.guessed) == (240, 0.6, False)


def failing(number: int, **more) -> RunJob:
    """A run of a check whose tools were missing: it ends at once with nothing done."""
    return job(number, seconds=0.1, exit_code=127, status=RunStatus.DONE, **more)


def stopped(number: int, limit: int) -> RunJob:
    return job(number, seconds=limit, limit_seconds=limit, exit_code=124, status=RunStatus.STOPPED)


def test_a_command_that_never_really_ran_does_not_say_how_long_the_work_takes():
    """Seen live: a test check failed with exit 127 before its dependencies existed, and
    every later run of it was then given 60 seconds and stopped."""
    broken = [failing(number) for number in range(3)]
    assert scheduler.estimate(broken, 600, 2.0) == scheduler.Estimate(600, 2.0, guessed=True)
    assert scheduler.limit_for(scheduler.estimate(broken, 600, 2.0).seconds, MAX_SECONDS) == 1200
    for code in (124, 126, 127, 137):  # stopped, not executable, missing, killed
        assert not scheduler.did_the_work(job(1, seconds=0.1, exit_code=code))
    for code in (0, 1, 2):  # the tool ran and gave its own verdict, pass or fail
        assert scheduler.did_the_work(job(1, seconds=0.1, exit_code=code))


def test_a_run_stopped_at_its_limit_raises_the_next_estimate_instead_of_being_ignored():
    assert scheduler.estimate([stopped(1, 60)], 300, 2.0).seconds == 300  # the plain guess
    assert scheduler.estimate([stopped(1, 600)], 300, 2.0).seconds == 1200  # above the guess
    # A measured run and a stopped one together: the work needs more than the stopped one.
    mixed = [job(1, seconds=50, exit_code=0, status=RunStatus.DONE), stopped(2, 600)]
    assert scheduler.estimate(mixed, 300, 2.0) == scheduler.Estimate(1200, 0.25, guessed=False)


def test_a_run_killed_for_memory_is_given_more_of_it_next_time():
    killed = job(1, seconds=30, memory=1.0, exit_code=137, status=RunStatus.STOPPED)
    assert scheduler.estimate([killed], 300, 0.5).memory_gb == 2.0


def test_a_run_that_could_never_fit_is_told_why():
    def problem(**asked) -> str | None:
        wanted = {"seconds": 600, "cores": 1, "memory_gb": 1.0, "quick": False} | asked
        return scheduler.why_it_cannot_fit(**wanted, machine=LAPTOP, allowed=HALF)

    assert problem() is None
    assert "asks for 2 cores and a run here may use at most 1" in problem(cores=2)
    assert problem(cores=2, quick=True) is None  # the quick lane may use every allowed core
    assert "asks for 12 GB of memory and runs here share 8 GB" in problem(memory_gb=12)
    assert "over 4 hours" in problem(seconds=5 * 3600)
    whole = Allowance(cores=4, memory_gb=16.0, share=1.0)
    assert (
        scheduler.why_it_cannot_fit(
            seconds=600, cores=3, memory_gb=12, quick=False, machine=LAPTOP, allowed=whole
        )
        is None
    )  # the owner raised the share: the same run now fits


def test_tests_never_wait_behind_an_experiment():
    experiment, test = job(1, "long"), job(2, "quick")
    assert started(scheduler.pick([experiment, test], [], HALF)) == [1, 2]
    # A second experiment waits: one core is always kept for the quick lane.
    assert started(scheduler.pick([job(3, "medium"), job(4)], [experiment], HALF)) == [4]


def test_only_one_long_run_at_a_time_and_nobody_overtakes_in_the_heavy_lane():
    whole = Allowance(cores=8, memory_gb=32.0, share=1.0)
    going = [job(1, "long", cores=2)]
    waiting = [job(2, "long"), job(3, "medium"), job(4, "quick")]
    # The second long run must wait, so the medium one behind it waits too.
    assert started(scheduler.pick(waiting, going, whole)) == [4]
    assert started(scheduler.pick(waiting, [], whole)) == [2, 3, 4]


def test_urgent_runs_go_first_then_what_the_owner_moved_up():
    waiting = [job(1, "medium"), job(2, "medium", priority=1), job(3, "medium", urgent=True)]
    assert started(scheduler.in_order(waiting)) == [3, 2, 1]
    assert started(scheduler.pick(waiting, [], HALF)) == [3]


def test_memory_is_shared_out_as_well_as_cores():
    whole = Allowance(cores=8, memory_gb=8.0, share=1.0)
    waiting = [job(1, "quick", memory=6), job(2, "quick", memory=6), job(3, "quick", memory=2)]
    assert started(scheduler.pick(waiting, [], whole)) == [1, 3]


# --- the sandbox really enforces the limits -------------------------------------------


def test_a_command_is_stopped_when_it_runs_out_of_time(tmp_path):
    result = run_command("echo started; sleep 30", tmp_path, 1)
    assert (result.exit_code, result.timed_out) == (124, True)
    assert "started" in result.output and "[stopped after 1 seconds]" in result.output
    assert 1 <= result.seconds < 5


def test_a_command_is_stopped_when_it_takes_too_much_memory(tmp_path):
    hungry = "python3 -c 'x = bytearray(300 * 1024 * 1024); import time; time.sleep(30)'"
    result = run_command(hungry, tmp_path, 30, memory_gb=0.1)
    assert (result.exit_code, result.over_memory) == (137, True)
    assert "more than its 0.1 GB of memory" in result.output and result.peak_memory_gb >= 0.1


def test_a_command_is_measured_and_told_how_many_cores_it_has(tmp_path):
    script = 'import os; print(len(os.sched_getaffinity(0)), os.environ["OMP_NUM_THREADS"])'
    show = f"python3 -c '{script}'"
    result = run_command(show, tmp_path, 30, cores=1, memory_gb=1)
    assert result.output.strip() == "1 1" and result.exit_code == 0 and result.seconds > 0


# --- experiments ----------------------------------------------------------------------


class FakeSandbox:
    """Stands in for the sandbox: records each run and answers as the test says."""

    def __init__(self) -> None:
        self.ran: list[tuple[Path, str, Limits, bool]] = []
        self.result = RunResult(exit_code=0, output="loss 0.12", seconds=200, peak_memory_gb=0.5)

    def run_within(self, cwd: Path, command: str, links: dict, limits: Limits) -> RunResult:
        (cwd / "checkpoint.bin").touch()
        self.ran.append((cwd, command, limits, (cwd / "src" / "exp.py").is_file()))
        return self.result


@pytest.fixture
def lab(harness, tmp_path):
    """Demo has a test and a way to run scripts; Ada may run things."""
    data = fresh_seed()
    data["projects"][0]["checks"] = {"test": "pytest -q", "python": "python {args}"}
    with Session(harness.engine) as session:
        seed(session, data)
        engineer = session.exec(select(Role).where(Role.name == "Engineer")).one()
        engineer.allowed_tools = [*engineer.allowed_tools, "Run"]
        session.add(engineer)
        session.commit()
    harness.staff.deps = replace(harness.staff.deps, deps_dir=tmp_path / "deps", runs_enabled=True)
    sandbox = FakeSandbox()
    queue = RunQueue(harness.engine, sandbox, harness.staff.deps.git)

    def work_through() -> int:
        count = queue.tick()
        queue._pool.shutdown(wait=True)
        queue._pool = type(queue._pool)(max_workers=4)
        return count

    harness.sandbox, harness.queue_tick = sandbox, work_through
    return harness


def say(harness, text: str) -> str:
    with Session(harness.engine) as session:
        reply = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle(text)
        session.commit()
        return reply


def ask(minutes: int = 5, cores: int = 1, memory: float = 1) -> str:
    return f"RUN: python src/exp.py --steps 50 | {minutes} | {cores} | {memory} | {WHY}"


def the_run(harness, number: int = 1) -> RunJob:
    with Session(harness.engine) as session:
        return session.get_one(RunJob, number)


def test_work_saved_before_a_run_counts_when_the_agent_only_reports_afterwards(lab):
    """Seen live, as tasks 17 and 21: the agent wrote its files, asked for a run, and on
    being resumed only read the result and reported. Its work was on the branch and the
    worktree was clean, so the task was blocked as though it had done nothing."""
    lab.runner.script("Ada", writes("src/exp.py", ask()), "The run passed. Nothing more to change.")
    lab.runner.script("Quinn", "APPROVE: fine")
    lab.runner.script("Lena", "APPROVE")
    say(lab, "/task Ada: Try the new loss")
    lab.drain()
    assert lab.queue_tick() == 1

    lab.drain()

    task = lab.task(1)
    assert task.status is S.AWAITING_SIGNOFF, task.blocked_reason
    assert len(lab.pulls) == 1  # the pull request holds what it wrote before the run


def test_an_experiment_is_queued_run_on_the_agents_code_and_its_result_resumes_the_task(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask()), writes("src/model.py", "Tuned it."))
    lab.runner.script("Quinn", "APPROVE: fine")
    lab.runner.script("Lena", "APPROVE")
    say(lab, "/task Ada: Try the new loss")
    lab.drain()

    queued = the_run(lab)
    assert (queued.status, queued.kind, queued.size) == (RunStatus.QUEUED, "experiment", "medium")
    assert (queued.estimate_seconds, queued.limit_seconds, queued.guessed) == (300, 600, True)
    assert queued.command == "python src/exp.py --steps 50"
    assert lab.task(1).status is S.BLOCKED
    assert lab.task(1).blocked_reason.startswith("Waiting for the run it asked for: python")
    assert "0 item(s)" in say(lab, "/status"), "a task waiting on its run needs nothing from you"
    listed = say(lab, "/runs")
    assert "In use: 0 of 2 cores, 0 of 8 GB (50% of a machine with 4 cores and 16 GB)." in listed
    assert "#1 python [medium] for Engineer 1: waiting, about 5 min (best guess)" in listed

    assert lab.queue_tick() == 1
    (cwd, command, limits, had_script) = lab.sandbox.ran[0]
    assert had_script, "the run sees the file the agent wrote"
    assert (command, limits) == ("python src/exp.py --steps 50", Limits(600, 1, 1.0))
    assert not cwd.exists(), "a finished run leaves nothing behind"
    done = the_run(lab)
    assert (done.status, done.seconds, done.peak_memory_gb) == (RunStatus.DONE, 200, 0.5)
    assert lab.task(1).status is S.READY

    lab.drain()
    resumed = lab.runner.requests_for("Ada")[1].prompt
    assert "Run 1 (python) passed in 3 min, peak memory 0.5 GB." in resumed
    assert "loss 0.12" in resumed and "[from The factory]" in resumed
    assert lab.task(1).status is S.AWAITING_SIGNOFF
    assert len(lab.pulls) == 1, "one pull request, holding the script and the change"


def test_the_next_estimate_comes_from_what_the_last_run_took(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask(5)), writes("src/exp.py", ask(60), "x\n"))
    say(lab, "/task Ada: Try the new loss")
    lab.drain()
    lab.queue_tick()
    lab.drain()
    second = the_run(lab, 2)
    # It said an hour; the same script took 200 seconds last time.
    assert (second.estimate_seconds, second.guessed, second.size) == (240, False, "medium")
    assert "about 4 min;" in say(lab, "/runs")


def test_a_run_that_cannot_fit_is_refused_by_code_and_the_agent_tries_smaller(lab):
    lab.runner.script(
        "Ada", writes("src/exp.py", ask(memory=64)), writes("src/exp.py", ask(), "s\n")
    )
    say(lab, "/task Ada: Try the new loss")
    lab.drain()

    refused, smaller = the_run(lab, 1), the_run(lab, 2)
    assert refused.status is RunStatus.REFUSED and "asks for 64 GB" in refused.detail
    assert smaller.status is RunStatus.QUEUED
    told = lab.runner.requests_for("Ada")[1].prompt
    assert "Not run: it asks for 64 GB of memory and runs here share 8 GB" in told
    assert "Ask for a smaller run that fits" in told and "no model can be trained here" in told
    assert lab.runner.requests_for("Lena") == [], "nobody was asked: code decided"
    assert lab.sandbox.ran == []


def test_after_three_refusals_it_becomes_a_question_for_the_lead(lab):
    too_big = writes("src/exp.py", ask(memory=64))
    lab.runner.script("Ada", too_big, too_big, too_big, too_big)
    lab.runner.script("Lena", "ESCALATE")
    lab.runner.script("Cap", "ANSWER: Drop it; we will rerun on the server.")
    say(lab, "/task Ada: Try the new loss")
    lab.drain()

    third = lab.runner.requests_for("Ada")[3].prompt
    assert "This is the last refusal. Do not ask for another run." in third
    asked = lab.runner.requests_for("Lena")[0].prompt
    assert "it cannot be done on this machine" in asked and "asks for 64 GB" in asked
    assert "dropped, or kept for a bigger machine?" in asked
    with Session(lab.engine) as session:
        assert len(session.exec(select(RunJob)).all()) == 3, "the fourth was never filed"
    assert "Drop it" in lab.runner.requests_for("Ada")[4].prompt


def test_a_run_stopped_at_its_limit_keeps_its_files_until_the_next_run_has_used_them(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask(5)), writes("src/exp.py", ask(20), "x\n"))
    lab.runner.script("Ada", writes("src/model.py", "Done."))
    lab.sandbox.result = RunResult(exit_code=124, output="step 31", timed_out=True, seconds=600)
    say(lab, "/task Ada: Try the new loss")
    lab.drain()
    lab.queue_tick()

    stopped = the_run(lab)
    assert stopped.status is RunStatus.STOPPED
    assert stopped.detail == "stopped at its limit of 10 min, twice its estimate"
    kept = Path(stopped.kept)
    assert (kept / "checkpoint.bin").exists()
    lab.drain()
    told = lab.runner.requests_for("Ada")[1].prompt
    assert "Run 1 (python) did not finish: stopped at its limit of 10 min" in told
    assert "ask for the same run again with a new estimate and it continues" in told

    lab.sandbox.result = RunResult(exit_code=0, output="loss 0.1", seconds=900)
    lab.queue_tick()
    assert lab.sandbox.ran[1][0] == kept, "the second run continues in the first one's folder"
    assert the_run(lab, 1).kept == "" and the_run(lab, 2).status is RunStatus.DONE
    assert not kept.exists(), "used, so deleted"


def test_kept_files_are_deleted_when_the_task_is_over(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask(5)))
    lab.sandbox.result = RunResult(exit_code=124, output="", timed_out=True, seconds=600)
    say(lab, "/task Ada: Try the new loss")
    lab.drain()
    lab.queue_tick()
    kept = Path(the_run(lab).kept)
    assert kept.exists()
    lab.runner.script("Ada", "QUESTION: What now?")
    lab.drain()
    say(lab, "/cancel 1 not needed")
    lab.queue_tick()
    assert not kept.exists() and the_run(lab).kept == ""


def test_a_run_the_project_does_not_offer_or_with_unreadable_arguments_is_refused(lab):
    lab.runner.script(
        "Ada",
        writes("src/exp.py", f"RUN: bash -c evil | 5 | 1 | 1 | {WHY}"),
        writes("src/exp.py", f"RUN: test --fast | 5 | 1 | 1 | {WHY}", "a\n"),
        writes("src/exp.py", f"RUN: python a.py; rm -rf / | 5 | 1 | 1 | {WHY}", "b\n"),
    )
    say(lab, "/task Ada: Try the new loss")
    lab.drain()
    assert "has nothing called 'bash' to run. It has: python, test" in the_run(lab, 1).detail
    assert the_run(lab, 2).detail == "'test' takes no arguments"
    # Shell punctuation is only ever an argument to the owner's command, never a command.
    assert the_run(lab, 3).command == "python 'a.py;' rm -rf /"


def test_the_owner_can_cancel_a_waiting_run_or_put_it_first(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask()))
    lab.runner.script("Bo", writes("src/exp.py", ask()))
    say(lab, "/task Ada: Try the new loss")
    say(lab, "/task Bo: Try the old loss")
    lab.drain()
    assert say(lab, "/run first 2") == "Run 2 (python) goes next in its lane."
    with Session(lab.engine) as session:
        assert [waiting.id for waiting in runs.waiting(session)] == [2, 1]
    assert say(lab, "/run cancel 1").startswith("Run 1 (python) is cancelled.")
    assert lab.task(1).status is S.READY
    with Session(lab.engine) as session:
        answer = session.exec(select(Question).where(Question.task_id == 1)).one().answer
    assert "was cancelled by the owner before it started" in answer
    assert say(lab, "/run cancel 1") == (
        "Not done: Run 1 is cancelled; only a waiting run can be cancelled"
    )
    assert say(lab, "/run") == "Not done: Usage: /run cancel|first <number>"


def test_a_check_waits_its_turn_in_the_quick_lane_and_its_time_is_remembered(lab, tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    checks = Checks(commands={"test": "pytest -q"}, timeout_seconds=600, agent_id=1, team_id=1,
                    project_id=1)  # fmt: skip
    lab.sandbox.result = RunResult(exit_code=1, output="2 failed", seconds=40, peak_memory_gb=0.3)
    waiting_agent = QueuedSandbox(lab.engine)
    got: list[RunResult] = []
    asker = threading.Thread(
        target=lambda: got.append(waiting_agent.run(checkout, "pytest -q", checks))
    )
    asker.start()
    for _ in range(200):
        if lab.queue_tick():
            break
        asker.join(0.02)
    asker.join(10)
    assert (got[0].exit_code, got[0].output) == (1, "2 failed")
    first = the_run(lab)
    assert (first.kind, first.size, first.limit_seconds) == ("check", "quick", 600)
    assert lab.sandbox.ran[0][0] == checkout, "a check runs in the agent's own checkout"
    with Session(lab.engine) as session:
        again = runs.submit_check(session, checks, checkout, "test")
        assert (again.estimate_seconds, again.guessed, again.memory_gb) == (48, False, 0.36)


def test_runs_cut_short_by_a_restart_are_reported_not_left_hanging(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask()))
    say(lab, "/task Ada: Try the new loss")
    lab.drain()
    with Session(lab.engine) as session:
        runs.started(session, session.get_one(RunJob, 1), Path("/gone"))
        session.commit()
        assert runs.interrupted(session) == 1
        session.commit()
    assert the_run(lab).status is RunStatus.STOPPED and lab.task(1).status is S.READY


def test_the_factory_knows_what_is_running_waiting_and_overloaded(lab):
    lab.runner.script("Ada", writes("src/exp.py", ask()))
    lab.runner.script("Bo", writes("src/exp.py", ask()))
    say(lab, "/task Ada: Try the new loss")
    say(lab, "/task Bo: Try the old loss")
    lab.drain()
    with Session(lab.engine) as session:
        runs.started(session, session.get_one(RunJob, 1), Path("/w"))
        second = session.get_one(RunJob, 2)
        second.created_at = second.created_at.replace(year=2020)  # it has waited a long time
        session.add(second)
        session.commit()
        state = runs.factory_state(session)
    assert state["machine"] | {"allowed_cores": 2, "allowed_memory_gb": 8.0} == state["machine"]
    assert state["used"] == {"cores": 1, "memory_gb": 1.0} and state["load"] == 0.5
    assert [view["id"] for view in state["running"]] == [1]
    waiting = state["queued"][0]
    assert (waiting["agent"], waiting["team"], waiting["size"]) == (
        "Engineer 2",
        "Alpha",
        "medium",
    )
    assert waiting["estimate_seconds"] == 300 and waiting["reason"] == WHY
    assert not state["overloaded"], "half the allowance is still free"


def test_a_check_is_never_asked_to_run_longer_than_the_owner_allows(engine, ids, tmp_path):
    """Seen live: three runs stopped in a row pushed the limit to 9600 seconds, which the
    sandbox refuses outright, so the check stopped running at all."""
    checks = Checks(commands={"test": "pytest"}, timeout_seconds=600, project_id=ids.project)
    with Session(engine) as session:
        for seconds in (60, 600, 2400):  # each try stopped at its limit, asking for more
            asked = runs.submit_check(session, checks, tmp_path, "test")
            asked.status, asked.exit_code = RunStatus.STOPPED, scheduler.OUT_OF_TIME
            asked.seconds, asked.limit_seconds = seconds, seconds
            session.add(asked)
        session.flush()
        last = runs.submit_check(session, checks, tmp_path, "test")

    assert last.limit_seconds == 600  # the owner's check_timeout_seconds, not 9600
    assert last.limit_seconds <= MAX_SECONDS


def test_a_check_that_cannot_finish_in_its_ceiling_says_so_plainly(engine, ids, tmp_path):
    checks = Checks(commands={"test": "pytest"}, timeout_seconds=600, project_id=ids.project)
    with Session(engine) as session:
        asked = runs.submit_check(session, checks, tmp_path, "test")
        asked.estimate_seconds, asked.limit_seconds = 4800, 600  # held down to the ceiling
        runs.finished(session, asked, RunResult(exit_code=124, output="", seconds=600,
                                                timed_out=True))  # fmt: skip

    assert "the longest a check may run here" in asked.detail
    assert "WORKFORCE_CHECK_TIMEOUT_SECONDS" in asked.detail
