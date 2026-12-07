"""The machine profile: what was detected, the owner's corrections, and the share in use."""

import json

import pytest
from sqlmodel import Session, select

from workforce import machine
from workforce.chat.commands import OwnerCommands
from workforce.config import Settings
from workforce.github.client import GitHubClient
from workforce.machine import Machine
from workforce.models import Agent, Directive, Notification, PlanStatus, Role
from workforce.workflows.base import load_actor

LAPTOP = Machine(cores=4, memory_gb=15.5, gpu="", gpu_memory_gb=0.0, disk_free_gb=120.0)
SERVER = Machine(cores=32, memory_gb=128.0, gpu="RTX 4090", gpu_memory_gb=24.0, disk_free_gb=900.0)


@pytest.fixture(autouse=True)
def laptop(monkeypatch):
    monkeypatch.setattr(machine, "profile", lambda: LAPTOP)


@pytest.fixture
def say(engine):
    def send(text: str) -> str:
        with Session(engine) as session:
            reply = OwnerCommands(session, GitHubClient.__new__(GitHubClient)).handle(text)
            session.commit()
            return reply

    return send


def test_detection_reads_this_machine(tmp_path):
    found = machine.detect(tmp_path)
    assert found.cores >= 1 and found.memory_gb > 0 and found.disk_free_gb > 0


def test_the_owner_can_correct_what_was_detected():
    unchanged = machine.with_overrides(SERVER, Settings())
    assert unchanged == SERVER
    corrected = machine.with_overrides(
        LAPTOP, Settings(machine_cores=8, machine_memory_gb=32, machine_gpu="A100")
    )
    assert (corrected.cores, corrected.memory_gb, corrected.gpu) == (8, 32, "A100")
    assert machine.with_overrides(SERVER, Settings(machine_gpu="none")).gpu == ""


def test_half_the_machine_by_default_and_never_less_than_one_core(engine):
    with Session(engine) as session:
        assert machine.share(session) == 0.5
    assert machine.allowance(LAPTOP, 0.5) == machine.Allowance(2, 7.8, 0.5)
    assert machine.allowance(LAPTOP, 0.1).cores == 1
    assert machine.allowance(SERVER, 1.0).cores == 32  # a bigger machine simply gives more


@pytest.mark.parametrize(
    ("words", "share"), [("80%", 0.8), ("80", 0.8), ("0.8", 0.8), ("100 %", 1)]
)
def test_the_share_can_be_given_several_ways(engine, words, share):
    with Session(engine) as session:
        assert machine.set_share(session, words) == share
        assert machine.share(session) == share


@pytest.mark.parametrize("words", ["5%", "150%", "lots", ""])
def test_a_share_that_makes_no_sense_is_refused(engine, words):
    with Session(engine) as session, pytest.raises(ValueError, match="share"):
        machine.set_share(session, words)


def test_the_owner_sees_and_sets_the_share_from_chat(say):
    assert say("/machine") == (
        "This machine: 4 cores, 15.5 GB memory, no GPU, 120 GB disk free.\n"
        "WorkForce may use 50%: 2 cores and 7.8 GB memory for agents' runs."
    )
    assert "WorkForce may use 100%: 4 cores and 15.5 GB" in say("/machine use 100%")
    assert say("/machine 5%") == "Not done: The share must be between 10% and 100%"


def test_agents_without_a_gpu_are_told_not_to_train_but_may_smoke_test():
    told = machine.limits_for_agents(LAPTOP, 0.5)
    assert "4 cores, 15.5 GB memory, no GPU" in told
    assert "shares 2 cores and 7.8 GB" in told
    assert "no model can be trained here" in told and "smoke test of an idea is fine" in told
    with_gpu = machine.limits_for_agents(SERVER, 1.0)
    assert "GPU RTX 4090 (24 GB)" in with_gpu and "trained" not in with_gpu


def test_only_agents_who_run_things_are_told_the_limits(harness, engine, ids):
    with Session(engine) as session:
        engineer = session.get_one(Role, session.get_one(Agent, ids.ada).role_id)
        engineer.allowed_tools = [*engineer.allowed_tools, "Run"]
        session.add(engineer)
        session.commit()
        ada, lena = load_actor(session, ids.ada), load_actor(session, ids.lena)
    assert "The machine you run on: 4 cores" in harness.staff.system_prompt(ada)
    assert "The machine you run on" not in harness.staff.system_prompt(lena)


def test_telling_the_captain_to_use_more_of_the_machine_is_applied_by_code(harness, engine, say):
    said = {"message": "Done. Eighty percent it is.", "action": "machine", "machine_percent": 80}
    harness.runner.script("Cap", json.dumps(said))
    say("You can use 80% of the laptop from now on")
    harness.drain()
    with Session(engine) as session:
        assert machine.share(session) == 0.8
        assert session.exec(select(Directive)).all() == [], "nothing to plan: code applied it"


def test_a_direct_request_about_the_machine_is_still_applied_by_code(harness, engine, say):
    harness.runner.script("Cap", json.dumps({"decision": "machine", "machine_percent": 80}))
    say("/request You can use 80% of the laptop from now on")
    harness.drain()
    with Session(engine) as session:
        assert machine.share(session) == 0.8
        directive = session.get_one(Directive, 1)
        assert directive.status is PlanStatus.PLANNED
        told = session.exec(select(Notification)).one()
        assert "WorkForce may use 80%: 3 cores and 12.4 GB" in told.text and told.urgent


def test_the_sandbox_containers_own_limit_holds_the_allowance_down(engine):
    walls = machine.Walls(cores=2, memory_gb=2.0)
    held = machine.allowance(SERVER, 1.0, walls)
    assert (held.cores, held.memory_gb) == (2, 1.8), "a little is left for the sandbox itself"
    assert machine.allowance(LAPTOP, 0.5, machine.Walls()) == machine.allowance(LAPTOP, 0.5)
    told = machine.describe(SERVER, 1.0, walls)
    assert "The sandbox container itself is limited to 2 cores and 2 GB" in told
    assert "sandbox container" not in machine.describe(LAPTOP, 0.25, machine.Walls(4, 16.0))
    with Session(engine) as session:
        assert machine.walls(session) == machine.Walls()
        machine.remember_walls(session, walls)
        session.commit()
        assert machine.allowed(session) == machine.allowance(LAPTOP, 0.5, walls)


def test_the_sandbox_reads_its_own_limits(tmp_path):
    from workforce.sandbox.server import own_limits

    assert own_limits(tmp_path) == (0, 0.0), "no limits it can read: none assumed"
    (tmp_path / "cpu.max").write_text("200000 100000\n")
    (tmp_path / "memory.max").write_text(f"{2 * 1024**3}\n")
    assert own_limits(tmp_path) == (2, 2.0)
    (tmp_path / "cpu.max").write_text("max 100000\n")
    (tmp_path / "memory.max").write_text("max\n")
    assert own_limits(tmp_path) == (0, 0.0)


def test_exact_cores_and_memory_can_be_set_in_place_of_a_share(engine, say):
    said = say("/machine 3 cores")
    assert (
        "WorkForce may use the 3 cores you set, and 50% of the memory: 3 cores and 7.8 GB" in said
    )
    assert "exactly what you set (3 cores, 6 GB): 3 cores and 6 GB" in say("/machine 6 GB")
    assert "(1 core, 2.5 GB): 1 core and 2.5 GB" in say("/machine use 1 core and 2.5 GB")
    with Session(engine) as session:
        allowed = machine.allowed(session)
        assert (allowed.cores, allowed.memory_gb) == (1, 2.5)
    # A share is a fresh instruction for both, and clears the exact amounts.
    assert "WorkForce may use 100%: 4 cores and 15.5 GB" in say("/machine 100%")


@pytest.mark.parametrize(
    ("words", "why"),
    [("9 cores", "has 4 cores"), ("0 cores", "has 4 cores"), ("64 GB", "has 15.5 GB"),
     ("3 cores please now", "exact amounts")],
)  # fmt: skip
def test_exact_amounts_the_machine_does_not_have_are_refused(say, words, why):
    assert why in say(f"/machine {words}")


def test_the_sandbox_containers_limit_still_holds_exact_amounts_down(engine):
    with Session(engine) as session:
        machine.remember_walls(session, machine.Walls(2, 2.0))
        machine.set_share(session, "4 cores 8 GB")
        allowed = machine.allowed(session)
        assert (allowed.cores, allowed.memory_gb) == (2, 1.8)
        assert "which is what holds this down" in machine.describe(
            machine.profile(), machine.share(session), machine.walls(session)
        )


def test_saying_a_number_of_cores_to_the_captain_is_applied_by_code(harness, engine, say):
    said = {"message": "Three cores it is.", "action": "machine", "machine_cores": 3}
    harness.runner.script("Cap", json.dumps(said))
    say("you can use 3 cores")
    harness.drain()
    with Session(engine) as session:
        assert machine.allowed(session).cores == 3
