import pytest
from fastapi.testclient import TestClient

from workforce.api.app import create_app


@pytest.fixture
def api(engine) -> TestClient:
    return TestClient(create_app(engine))


def test_task_lifecycle_through_the_api(api, ids):
    created = api.post("/tasks", json={"team_id": ids.alpha, "title": "Ship it"})
    assert created.status_code == 201
    task_id = created.json()["id"]

    assert api.post(f"/tasks/{task_id}/assign", json={"agent_id": ids.ada}).status_code == 200
    moved = api.post(f"/tasks/{task_id}/transition", json={"status": "ready"})
    assert moved.json()["status"] == "ready"

    board = api.get(f"/projects/{ids.project}/board").json()
    assert [task["id"] for task in board["columns"]["ready"]] == [task_id]
    assert board["columns"]["backlog"] == []

    detail = api.get(f"/tasks/{task_id}").json()
    assert detail["assignee"] == "Ada (Engineer)"
    assert detail["events"][1]["detail"] == "Ada (Engineer)"
    assert [event["kind"] for event in detail["events"]] == ["created", "assigned", "status"]


def test_rule_violations_return_409(api, ids):
    task_id = api.post("/tasks", json={"team_id": ids.alpha, "title": "x"}).json()["id"]
    response = api.post(f"/tasks/{task_id}/transition", json={"status": "done"})
    assert response.status_code == 409
    assert "cannot move" in response.json()["detail"]
    assert api.post(f"/tasks/{task_id}/assign", json={"agent_id": ids.cy}).status_code == 409


def test_missing_things_return_404(api):
    assert api.get("/tasks/999").status_code == 404
    assert api.get("/projects/999/board").status_code == 404
    assert api.post("/tasks", json={"team_id": 999, "title": "x"}).status_code == 404


def test_empty_title_is_rejected(api, ids):
    assert api.post("/tasks", json={"team_id": ids.alpha, "title": ""}).status_code == 422


def test_listings(api):
    labels = [entry["label"] for entry in api.get("/agents").json()]
    assert labels == [
        "Ada (Engineer)",
        "Bo (Engineer)",
        "Cy (Engineer)",
        "Cap (Captain)",
        "Lena (Lead)",
        "Quinn (QA)",
    ]
    assert [team["name"] for team in api.get("/teams").json()] == ["Alpha", "Beta"]
    assert api.get("/health").json() == {"status": "ok"}


def test_directives_and_briefs_can_be_created(api, ids):
    directive = api.post("/directives", json={"text": "Add a greeting"})
    assert directive.status_code == 201
    assert directive.json()["status"] == "open"
    brief = api.post("/briefs", json={"team_id": ids.alpha, "text": "Add a farewell"})
    assert brief.json()["created_by"] == "owner"
    assert api.post("/briefs", json={"team_id": 99, "text": "x"}).status_code == 404
    assert api.post("/directives", json={"text": ""}).status_code == 422
    assert len(api.get("/directives").json()) == 1
    assert len(api.get("/briefs").json()) == 1


def test_inbox_starts_empty(api):
    assert api.get("/inbox").json() == {
        "questions": [],
        "awaiting_signoff": [],
        "blocked": [],
        "failed_directives": [],
        "failed_briefs": [],
    }


def test_answering_an_unknown_question_is_404(api):
    assert api.post("/questions/9/answer", json={"text": "x"}).status_code == 404


def test_changes_can_only_be_requested_at_signoff(api, ids):
    task_id = api.post("/tasks", json={"team_id": ids.alpha, "title": "x"}).json()["id"]
    response = api.post(f"/tasks/{task_id}/request-changes", json={"text": "redo"})
    assert response.status_code == 409


def test_interactive_docs_load(api):
    """Guards against a dependency update breaking the whole HTTP layer."""
    assert api.get("/docs").status_code == 200
    assert "/inbox" in api.get("/openapi.json").json()["paths"]


def test_questions_show_who_asked_whom_with_roles(api, engine, ids):
    from sqlmodel import Session

    from workforce.chain import ChainOfCommand
    from workforce.models import Agent

    with Session(engine) as session:
        chain = ChainOfCommand(session)
        chain.ask(session.get_one(Agent, ids.ada), "Which file?")
        chain.ask(session.get_one(Agent, ids.cap), "Which project?")
        session.commit()

    listed = api.get("/questions").json()
    assert [(q["asker"], q["recipient"]) for q in listed] == [
        ("Ada (Engineer)", "Lena (Lead)"),
        ("Cap (Captain)", "owner"),
    ]
    assert [q["about"] for q in listed] == ["no specific item", "no specific item"]
    inbox = api.get("/inbox").json()["questions"]
    assert [(q["asker"], q["question"]["text"]) for q in inbox] == [
        ("Cap (Captain)", "Which project?")
    ]


def test_tasks_can_be_cancelled_and_transcripts_listed(api, ids):
    task_id = api.post("/tasks", json={"team_id": ids.alpha, "title": "x"}).json()["id"]
    cancelled = api.post(f"/tasks/{task_id}/cancel", json={"text": "Not needed"})
    assert cancelled.json()["status"] == "cancelled"
    assert api.post(f"/tasks/{task_id}/cancel", json={}).status_code == 409
    assert api.get("/transcripts").json() == []


def test_the_office_state_carries_the_factory(api):
    factory = api.get("/office/state").json()["factory"]
    assert factory["running"] == [] and factory["queued"] == [] and not factory["overloaded"]
    assert factory["machine"]["allowed_cores"] >= 1 and factory["load"] == 0
