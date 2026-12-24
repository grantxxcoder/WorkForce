"""A fresh start: the office made to match the seed file, with history and training kept."""

import copy

from sqlmodel import Session, select

from tests.conftest import _role, fresh_seed
from workforce import fresh, people, staffing, workspaces
from workforce.board.service import Board
from workforce.models import Agent, AgentKind, Lesson, Person, Role, Task, TaskStatus, Team
from workforce.seed import seed

S = TaskStatus


def office_as_it_grew(engine, ids, tmp_path):
    """The office after weeks of use: another person, a workspace, a team made in the
    office, an old role with a lesson, one with nothing, and work on the board."""
    overlay = staffing.Overlay(tmp_path / "office.toml")
    with Session(engine) as session:
        seed(session, {"roles": [_role("Old Role"), _role("Unused Role")]})
        david = people.add(session, "David")
        staffing.give_captain(session, overlay, david, name="Aeres")
        workspaces.create(session, overlay, name="Personal", credential="P",
                          captain_name="Achilles")  # fmt: skip
        [extra] = staffing.copy_team(session, overlay, template_id=ids.alpha, count=1,
                                     project_id=ids.project, name="Made in the office")  # fmt: skip
        old_role = session.exec(select(Role).where(Role.name == "Old Role")).one()
        session.add(Lesson(role_id=old_role.id, text="Read before you write."))
        board = Board(session)
        done = board.create_task(team_id=ids.alpha, title="Finished long ago", created_by="you")
        board.assign(done.id, ids.bo, actor="you")
        done.status = S.DONE
        open_ = board.create_task(team_id=extra.id, title="Half way", created_by="you")
        open_.status = S.READY
        session.add_all([done, open_])
        session.commit()
        return overlay, extra.id, done.id, open_.id


def test_a_fresh_start_keeps_what_the_seed_names_and_history(engine, ids, tmp_path):
    overlay, extra, done, open_ = office_as_it_grew(engine, ids, tmp_path)
    wanted = fresh_seed()
    wanted["teams"] = [team for team in wanted["teams"] if team["name"] == "Alpha"]
    wanted["agents"] = [a for a in wanted["agents"] if a["name"] in ("Ada", "Cap", "Lena", "Quinn")]
    new = staffing.Overlay(tmp_path / "new.toml")
    with Session(engine) as session:
        report = fresh.fresh_start(session, wanted, overlay, new)
        session.commit()

    assert report.people_removed == ["David"]
    assert set(report.teams_retired) == {"Beta", "Made in the office"}
    assert report.agents_removed == ["Bo"]
    assert report.roles_deleted == ["Unused Role"]
    assert report.tasks_cancelled == 1
    with Session(engine) as session:
        names = {a.name: a for a in session.exec(select(Agent))}
        assert (
            "Aeres" not in names
            and session.exec(select(Person).where(Person.name == "David")).first() is None
        )
        assert names["Achilles"].kind is AgentKind.CAPTAIN, "the workspace keeps its Captain"
        assert names["Bo"].team_id is None and names["Bo"].kind is AgentKind.WORKER
        assert session.get_one(Task, done).assignee_id == ids.bo, "history keeps its author"
        assert session.get_one(Task, open_).status is S.CANCELLED
        assert session.get_one(Team, extra).retired
        assert session.exec(select(Role).where(Role.name == "Old Role")).one(), "it has a lesson"
        assert len(session.exec(select(Lesson)).all()) == 1, "training is kept"

        # The office's saved changes hold only what is still true: a re-seed does not
        # bring the office's old team or David's Captain back.
        saved = new.read()
        assert [row["name"] for row in saved["agents"]] == ["Achilles"]
        seed(session, copy.deepcopy(wanted))
        staffing.apply_overlay(session, new)
        session.commit()
        assert session.get_one(Team, extra).retired
        assert session.exec(select(Agent).where(Agent.name == "Aeres")).first() is None
