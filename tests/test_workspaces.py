"""Workspaces: the host's separate set-ups, each on a Claude key, budget and channel of
its own, with roles and training shared."""

from datetime import UTC, datetime, time

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from tests.test_chat import FakeGitHub
from workforce import workspaces
from workforce.api.app import PASSWORD_HEADER, WORKSPACE_HEADER, create_app
from workforce.board.service import Board, BoardError
from workforce.config import Settings
from workforce.discord.bot import DiscordBot
from workforce.discord.client import Incoming
from workforce.models import (
    Agent,
    AgentKind,
    ChatMessage,
    Directive,
    Notification,
    Person,
    TaskStatus,
    Team,
    Transcript,
)
from workforce.notifications import Notifier
from workforce.staffing import Overlay

HOST = {PASSWORD_HEADER: "open sesame"}
KEY = "WORKFORCE_CLAUDE_KEY_PERSONAL"


def personal(session: Session, ids, **extra) -> tuple[int, int, int]:
    """A Personal workspace with a team copied from Alpha. Returns its id, team and worker."""
    person, _, team = workspaces.create(
        session, Overlay(None), name="Personal", credential="personal",
        team_name="Side projects", template_id=ids.alpha, project_id=ids.project, **extra,
    )  # fmt: skip
    session.commit()
    assert team is not None
    worker = session.exec(
        select(Agent).where(Agent.team_id == team.id, Agent.kind == AgentKind.WORKER)
    ).first()
    assert worker is not None
    return person.id, team.id, worker.id


def test_a_workspace_has_its_own_captain_and_team_and_needs_a_key_of_its_own(engine, ids):
    with Session(engine) as session:
        with pytest.raises(BoardError, match="needs a key of its own"):
            workspaces.create(session, Overlay(None), name="Personal", credential="")
        with pytest.raises(BoardError, match="capital letters"):
            workspaces.create(session, Overlay(None), name="Personal", credential="my key!")
        space, team, _ = personal(session, ids)
        made = session.get_one(Person, space)
        assert (made.workspace, made.credential, made.company) == (True, "PERSONAL", "Personal")
        captain = session.exec(
            select(Agent).where(Agent.kind == AgentKind.CAPTAIN, Agent.person_id == space)
        ).one()
        assert session.get_one(Team, team).person_id == space
        rows = {row["name"]: row for row in workspaces.listing(session)}
    assert captain.name
    assert rows["Personal"]["credential"] == "PERSONAL" and not rows["Personal"]["main"]
    assert any(row["main"] for row in rows.values())


def test_agents_run_on_their_workspaces_key_and_never_on_another(make_harness, ids, monkeypatch):
    harness = make_harness()
    with Session(harness.engine) as session:
        _, team, worker = personal(session, ids)
        board = Board(session)
        mine = board.create_task(team_id=ids.alpha, title="Main work", created_by="owner")
        board.assign(mine.id, ids.ada, actor="owner")
        board.transition(mine.id, TaskStatus.READY, actor="owner")
        theirs = board.create_task(team_id=team, title="Personal work", created_by="owner")
        board.assign(theirs.id, worker, actor="owner")
        board.transition(theirs.id, TaskStatus.READY, actor="owner")
        session.commit()
        name = session.get_one(Agent, worker).name
    harness.runner.script("Ada", "QUESTION: Which file?")  # stops there: no review follows
    harness.runner.script(name, "QUESTION: Which repo?")
    harness.runner.script("Lena", "ESCALATE")
    harness.runner.script("Cap", "ESCALATE")

    monkeypatch.delenv(KEY, raising=False)
    harness.dispatcher.tick()
    harness.dispatcher.wait_idle()
    assert harness.runner.requests_for(name) == [], "no key: the workspace does no work"
    assert harness.runner.requests_for("Ada")[0].env == {}, "main: the office's own login"

    monkeypatch.setenv(KEY, "sk-personal")
    for _ in range(3):  # other jobs (the Lead answering Ada) may go first
        harness.dispatcher.tick()
        harness.dispatcher.wait_idle()
    assert harness.runner.requests_for(name)[0].env == {"ANTHROPIC_API_KEY": "sk-personal"}


def test_a_workspace_over_its_cap_starts_nothing_new_and_says_so_once(
    make_harness, ids, monkeypatch
):
    monkeypatch.setenv(KEY, "sk-personal")
    harness = make_harness()
    with Session(harness.engine) as session:
        space, team, worker = personal(session, ids, daily_cap_usd=1.0, monthly_cap_usd=10.0)
        session.add(Transcript(agent_id=worker, agent_label="x", about="t", prompt="",
                               reply="", ok=True, cost_usd=1.25, charged_to=space,
                               created_at=datetime.now(UTC)))  # fmt: skip
        board = Board(session)
        task = board.create_task(team_id=team, title="Personal work", created_by="owner")
        board.assign(task.id, worker, actor="owner")
        board.transition(task.id, TaskStatus.READY, actor="owner")
        session.commit()
        assert "daily cap of $1.00" in workspaces.held(session, session.get_one(Person, space))
        name = session.get_one(Agent, worker).name

    harness.dispatcher.tick()
    harness.dispatcher.wait_idle()
    assert harness.runner.requests_for(name) == []
    with Session(harness.engine) as session:
        notifier = Notifier(session, notify_from=time(0), notify_until=time(23, 59),
                            timezone="UTC", person_id=space)  # fmt: skip
        assert notifier.collect() == 1 and notifier.collect() == 0
        [notice] = notifier.due()
        assert "Personal has stopped starting new work" in notice.text
        main = Notifier(session, notify_from=time(0), notify_until=time(23, 59), timezone="UTC")
        main.collect()
        assert all("Personal" not in n.text for n in main.due()), "told in its own channel"


def test_the_host_switches_workspace_and_requests_inbox_and_scorecard_follow(engine, ids):
    api = TestClient(create_app(engine, password="open sesame"))
    made = api.post("/office/admin/workspaces", headers=HOST, json={
        "name": "Personal", "credential": "PERSONAL", "monthly_cap_usd": 20,
        "daily_cap_usd": 5, "discord_channel": "123456789012345678",
    }).json()  # fmt: skip
    assert made["name"] == "Personal" and made["key_present"] is False
    there = {**HOST, WORKSPACE_HEADER: str(made["id"])}

    asked = api.post("/directives", json={"text": "Tidy my side project"}, headers=there)
    assert asked.status_code == 201
    api.post("/directives", json={"text": "Main work"}, headers=HOST)
    with Session(engine) as session:
        whose = {d.text: d.person_id for d in session.exec(select(Directive))}
    assert whose == {"Tidy my side project": made["id"], "Main work": None}

    assert api.get("/office/scorecard?weeks=1", headers=there).status_code == 200
    rows = {row["name"]: row for row in api.get("/office/workspaces").json()["workspaces"]}
    assert rows["Personal"]["discord_channel"] == "123456789012345678"
    assert rows["Personal"]["daily_cap_usd"] == 5

    # Only the host may switch: someone signed in as themselves stays themselves.
    assert api.post("/office/admin/people", headers=HOST,
                    json={"name": "Kim", "password": "long enough"}).status_code == 201  # fmt: skip
    kims = {PASSWORD_HEADER: "long enough", WORKSPACE_HEADER: str(made["id"])}
    api.post("/directives", json={"text": "Kim's"}, headers=kims)
    with Session(engine) as session:
        kim = session.exec(select(Directive).where(Directive.text == "Kim's")).one()
        assert kim.person_id != made["id"]

    changed = api.post(f"/office/admin/workspaces/{made['id']}/settings", headers=HOST,
                       json={"daily_cap_usd": 50, "monthly_cap_usd": 20})  # fmt: skip
    assert changed.status_code == 409 and "daily cap is more" in changed.json()["detail"]
    main = api.post("/office/admin/workspaces/0/settings", headers=HOST,
                    json={"credential": "OTHER"})  # fmt: skip
    assert main.status_code == 409 and "login the office was set up with" in main.json()["detail"]
    office = api.get("/office/state").json()
    assert any(room.get("workspace") == made["id"] for room in office["rooms"] + office.get(
        "everyRoom", []))  # fmt: skip


class Channels:
    """Discord with a private conversation and one channel per workspace."""

    OWNER, BOT, PRIVATE, PERSONAL = 111, 999, 5, 77

    def __init__(self) -> None:
        self.history: dict[int, list[Incoming]] = {self.PRIVATE: [], self.PERSONAL: []}
        self.next_id = 1

    def say(self, channel: int, text: str, author: int = OWNER) -> int:
        self.history[channel].append(Incoming(self.next_id, author, text, None))
        self.next_id += 1
        return self.next_id - 1

    def open_conversation(self, user_id: int) -> int:
        return self.PRIVATE

    def recent(self, channel_id: int, *, after: int | None = None) -> list[Incoming]:
        return [m for m in self.history[channel_id] if after is None or m.message_id > after]

    def send_message(self, channel_id: int, text: str) -> int:
        return self.say(channel_id, text, author=self.BOT)

    def sent(self, channel: int) -> list[str]:
        return [m.text for m in self.history[channel] if m.author_id == self.BOT]


def test_each_workspace_talks_in_its_own_discord_channel(engine, ids, monkeypatch):
    monkeypatch.setenv(KEY, "sk-personal")
    with Session(engine) as session:
        space, _, _ = personal(session, ids, discord_channel=Channels.PERSONAL)
    discord = Channels()
    settings = Settings(discord_bot_token="t", discord_owner_user_id=Channels.OWNER,
                        notify_from=time(0), notify_until=time(23, 59, 59))  # fmt: skip
    bot = DiscordBot(engine, discord, FakeGitHub(), settings)  # type: ignore[arg-type]
    bot.step()
    discord.say(Channels.PERSONAL, "!request Build my blog")
    discord.say(Channels.PERSONAL, "How is it going?")
    discord.say(Channels.PRIVATE, "!request Main thing")
    bot.step()
    # The private conversation is read first: the main workspace's request is number 1.
    assert discord.sent(Channels.PRIVATE) == ["Sent to the Captain as request 1."]
    assert discord.sent(Channels.PERSONAL) == ["Sent to the Captain as request 2."]
    with Session(engine) as session:
        whose = {d.text: d.person_id for d in session.exec(select(Directive))}
        assert whose == {"Build my blog": space, "Main thing": None}
        [chat] = session.exec(select(ChatMessage)).all()
        assert chat.person_id == space, "its own Captain answers"
        workspace_notes = session.exec(
            select(Notification).where(Notification.person_id == space)
        ).all()
    assert all(n.person_id == space for n in workspace_notes)
    discord.say(Channels.PERSONAL, "!workspace")
    bot.step()
    assert (
        "Workspace: Personal, on key WORKFORCE_CLAUDE_KEY_PERSONAL"
        in discord.sent(Channels.PERSONAL)[-1]
    )


def test_a_workspace_is_renamed_and_a_reseed_still_finds_its_captain(engine, ids, tmp_path):
    from tests.conftest import fresh_seed
    from workforce import staffing
    from workforce.seed import seed

    saved = tmp_path / "office.toml"
    api = TestClient(create_app(engine, password="open sesame", overlay=saved))
    made = api.post("/office/admin/workspaces", headers=HOST, json={
        "name": "Personal", "credential": "PERSONAL", "team_name": "Side projects",
        "template_id": ids.alpha, "project_id": ids.project,
    }).json()  # fmt: skip
    renamed = api.post(f"/office/admin/workspaces/{made['id']}/settings", headers=HOST,
                       json={"name": "My stuff"})  # fmt: skip
    assert renamed.json() == {"name": "My stuff"}
    main = api.post("/office/admin/workspaces/0/settings", headers=HOST, json={"name": "Work"})
    assert main.json() == {"name": "Work"}
    clash = api.post(f"/office/admin/workspaces/{made['id']}/settings", headers=HOST,
                     json={"name": "work"})  # fmt: skip
    assert clash.status_code == 409
    names = [row["name"] for row in api.get("/office/workspaces").json()["workspaces"]]
    assert names == ["Work", "My stuff"]
    assert 'person = "My stuff"' in saved.read_text() and "Personal" not in saved.read_text()
    with Session(engine) as session:
        seed(session, fresh_seed())
        staffing.apply_overlay(session, staffing.Overlay(saved))  # no "Nobody called" error
        session.commit()
        team = session.exec(select(Team).where(Team.name == "Side projects")).one()
        assert team.person_id == made["id"]


def test_the_office_header_counts_the_workspace_being_looked_at(engine, ids, monkeypatch):
    monkeypatch.setenv(KEY, "sk")
    with Session(engine) as session:
        space, _, worker = personal(session, ids)
        session.add(Transcript(agent_id=worker, agent_label="x", about="t", prompt="",
                               reply="", ok=True, cost_usd=0.75, charged_to=space))  # fmt: skip
        session.add(Transcript(agent_id=ids.ada, agent_label="x", about="t", prompt="",
                               reply="", ok=True, cost_usd=2.0))  # fmt: skip
        session.commit()
    api = TestClient(create_app(engine, password="open sesame"))
    main = api.get("/office/state").json()["summary"]
    theirs = api.get("/office/state", headers={WORKSPACE_HEADER: str(space)}).json()["summary"]
    assert (main["spent_today_usd"], theirs["spent_today_usd"]) == (2.0, 0.75)
    assert (main["workspace"]["main"], theirs["workspace"]["name"]) == (True, "Personal")
    assert main["workspaces"] == 2
    # Looking needs no password; changing anything as that workspace does.
    asked = api.post("/directives", json={"text": "x"}, headers={WORKSPACE_HEADER: str(space)})
    assert asked.status_code == 401


def test_the_architect_runs_on_and_is_paid_by_the_workspace_it_talks_in(harness, ids, monkeypatch):
    import json as jsonlib

    from tests.test_designing import ARCHITECT, says
    from workforce.chat.commands import OwnerCommands
    from workforce.seed import seed

    monkeypatch.setenv(KEY, "sk-personal")
    with Session(harness.engine) as session:
        seed(session, jsonlib.loads(jsonlib.dumps(ARCHITECT)))
        space, _, _ = personal(session, ids)
        session.commit()
    harness.runner.script("Wren", says("In Personal."), says("In main."))
    with Session(harness.engine) as session:
        OwnerCommands(session, FakeGitHub(), space).handle("/architect How is it built?")
        OwnerCommands(session, FakeGitHub()).handle("/architect And here?")
        session.commit()
    harness.drain()

    first, second = harness.runner.requests_for("Wren")
    assert first.env == {"ANTHROPIC_API_KEY": "sk-personal"}, "Personal's key, not the login"
    assert second.env == {}
    with Session(harness.engine) as session:
        paid = sorted(t.charged_to or 0 for t in session.exec(select(Transcript)))
    assert paid == [0, space]

    # Personal held (its key gone): its conversations with the Architect wait; main's go on.
    monkeypatch.delenv(KEY)
    harness.runner.script("Wren", says("Main again."))
    with Session(harness.engine) as session:
        OwnerCommands(session, FakeGitHub(), space).handle("/architect Still there?")
        OwnerCommands(session, FakeGitHub()).handle("/architect Still here?")
        session.commit()
    harness.drain()
    assert len(harness.runner.requests_for("Wren")) == 3
    with Session(harness.engine) as session:
        waiting = session.exec(select(ChatMessage).where(ChatMessage.status == "open")).all()
    assert [chat.text for chat in waiting] == ["Still there?"]


def test_the_kill_switch_stops_everything_new_until_go(harness, ids):
    from workforce import stop
    from workforce.chat.commands import OwnerCommands

    with Session(harness.engine) as session:
        board = Board(session)
        task = board.create_task(team_id=ids.alpha, title="Work", created_by="owner")
        board.assign(task.id, ids.ada, actor="owner")
        board.transition(task.id, TaskStatus.READY, actor="owner")
        said = OwnerCommands(session, FakeGitHub()).handle("/stop spending too fast")
        talk = OwnerCommands(session, FakeGitHub()).handle("Captain, how is it going?")
        session.commit()
    assert "Everything has been stopped" in said and "spending too fast" in said
    assert "Nobody can answer until you say /go" in talk
    assert harness.dispatcher.tick() == 0 and harness.runner.requests_for("Ada") == []

    api = TestClient(create_app(harness.engine, password="open sesame"))
    assert api.get("/office/state").json()["summary"]["stopped"]["why"] == "spending too fast"
    with Session(harness.engine) as session:
        main = Notifier(session, notify_from=time(0), notify_until=time(23, 59), timezone="UTC")
        main.collect()
        assert any("Everything has been stopped" in n.text for n in main.due())
    assert api.post("/office/admin/go", headers=HOST).json() == {"was_stopped": True}
    with Session(harness.engine) as session:
        assert stop.stopped(session) is None
    harness.runner.script("Ada", "QUESTION: Which file?")
    assert harness.dispatcher.tick() == 1


def test_an_older_database_charges_earlier_runs_to_their_agents_workspace(engine, ids):
    from workforce.db import init_db

    with Session(engine) as session:
        space, _, worker = personal(session, ids)
        for agent in (worker, ids.ada):
            session.add(Transcript(agent_id=agent, agent_label="x", about="t", prompt="",
                                   reply="", ok=True, cost_usd=1.0))  # fmt: skip
        session.commit()
    with engine.connect() as connection:  # as it was in version 32
        connection.exec_driver_sql("DROP INDEX ix_transcript_charged_to")
        connection.exec_driver_sql("ALTER TABLE transcript DROP COLUMN charged_to")
        for column in ("step_of", "step", "steps_done", "step_target", "path", "steps_running"):
            connection.exec_driver_sql(f"ALTER TABLE task DROP COLUMN {column}")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN flow")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN intake")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN asking")
        connection.exec_driver_sql("ALTER TABLE team DROP COLUMN handoffs")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN notes")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN feedback")
        connection.exec_driver_sql("ALTER TABLE brief DROP COLUMN plan_round")
        connection.exec_driver_sql("PRAGMA user_version = 32")
        connection.commit()
    init_db(engine)
    with Session(engine) as session:
        paid = {t.agent_id: t.charged_to for t in session.exec(select(Transcript))}
    assert paid == {worker: space, ids.ada: None}
