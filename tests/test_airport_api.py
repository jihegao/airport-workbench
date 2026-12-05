from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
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
