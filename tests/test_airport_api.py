from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app, create_app
from app.simulation.airport import AirportResult


def new_workspace(client):
    response = client.post("/api/airport/workspaces")
    assert response.status_code == 201, response.text
    workspace = response.json()
    headers = {
        role: {"Authorization": f"Bearer {token}"}
        for role, token in workspace["tokens"].items()
    }
    scenario = workspace["scenario"]
    experiment = {key: scenario.pop(key) for key in ("end", "fault")}
    return scenario, experiment, headers


def test_workbench_airport_endpoint_runs_the_reference_scenario():
    client = TestClient(app)
    _, experiment, headers = new_workspace(client)
    response = client.post("/api/airport/simulate", json=experiment, headers=headers["experiment_analysis"])
    assert response.status_code == 200, response.text
    trace_path = (
        Path(__file__).resolve().parents[1] / "verification" / "airport-operations" / "trace.json"
    )
    assert AirportResult.model_validate(response.json()) == AirportResult.model_validate_json(
        trace_path.read_bytes()
    )


def test_workbench_airport_accepts_edited_parameters():
    client = TestClient(app)
    model, experiment, headers = new_workspace(client)
    model["crew_id"] = "GROUND-EDITED"
    saved = client.put("/api/airport/model", json=model, headers=headers["model_development"])
    assert saved.status_code == 200, saved.text
    experiment["fault"]["repair_minutes"] = 5
    run = client.post("/api/airport/simulate", json=experiment, headers=headers["experiment_analysis"])
    assert run.status_code == 200, run.text
    result = AirportResult.model_validate(run.json())
    inspection, = [event for event in result.events if event.event_type == "inspection_passed"]
    assert inspection.time == 8
    assert inspection.data["crew_id"] == "GROUND-EDITED"
    assert result.tasks == {"PATROL": "completed", "TRANSPORT": "completed"}


def test_fault_during_flight_returns_an_explainable_parameter_error():
    client = TestClient(app)
    _, experiment, headers = new_workspace(client)
    experiment["fault"].update(aircraft_id="AC-02", time=3)
    response = client.post("/api/airport/simulate", json=experiment, headers=headers["experiment_analysis"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "fault_after_dispatch"


def test_airport_roles_cannot_cross_mutation_boundaries():
    client = TestClient(app)
    model, experiment, headers = new_workspace(client)
    developer = headers["model_development"]
    analyst = headers["experiment_analysis"]
    assert client.post("/api/airport/simulate", json=experiment).status_code == 401
    assert client.post("/api/airport/simulate", json=experiment, headers=developer).status_code == 403
    assert client.put("/api/airport/model", json=model, headers=analyst).status_code == 403
    assert client.put("/api/airport/model", json={**model, **experiment}, headers=developer).status_code == 422
    assert client.post("/api/airport/simulate", json={**model, **experiment}, headers=analyst).status_code == 422


def test_delete_history_is_workspace_scoped_and_removes_sample_traces(tmp_path):
    settings = replace(get_settings(), data_dir=tmp_path, agent_session_dir=tmp_path / "pi")
    client = TestClient(create_app(settings=settings))
    _, experiment, roles = new_workspace(client)
    _, _, outsider = new_workspace(client)
    auth = roles["experiment_analysis"]

    legacy = client.post("/api/airport/simulate", json=experiment, headers=auth)
    assert legacy.status_code == 200
    legacy_id = legacy.headers["X-Airport-Run-Id"]
    batch_settings = {"random_seed": 12, "sample_count": 2, "record_replay": True}
    batch = client.post("/api/airport/batches", json=batch_settings, headers=auth)
    assert batch.status_code == 201
    batch_id = batch.json()["id"]
    batch_delete = f"/api/airport/history/{batch_id}"
    sample = f"/api/airport/batches/{batch_id}/samples/2"

    assert client.delete(batch_delete).status_code == 401
    assert client.delete(batch_delete, headers=roles["model_development"]).status_code == 403
    assert client.delete(batch_delete, headers=outsider["experiment_analysis"]).status_code == 404
    assert client.get(sample, headers=auth).status_code == 200
    assert client.delete(batch_delete, headers=auth).status_code == 204
    assert client.delete(batch_delete, headers=auth).status_code == 404
    assert client.get(sample, headers=auth).status_code == 404
    assert client.get(f"/api/airport/runs/{legacy_id}", headers=auth).status_code == 200
    assert client.delete(f"/api/airport/history/{legacy_id}", headers=auth).status_code == 204

    reopened = TestClient(create_app(settings=settings))
    assert reopened.get("/api/airport/batches", headers=auth).json() == []
    assert reopened.get("/api/airport/runs", headers=auth).json() == []
    assert reopened.get("/api/airport/workspaces/current", headers=auth).json()["experiment_settings"] == batch_settings
