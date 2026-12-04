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
    assert [agent["name"] for agent in api.get("/agents").json()] == ["Ada", "Bo", "Cy"]
    assert [team["name"] for team in api.get("/teams").json()] == ["Alpha", "Beta"]
    assert api.get("/health").json() == {"status": "ok"}
