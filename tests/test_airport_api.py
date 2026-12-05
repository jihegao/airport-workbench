from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.simulation.airport import AirportResult


def test_workbench_airport_endpoint_runs_the_reference_scenario():
    response = TestClient(app).post("/api/airport/simulate")
    assert response.status_code == 200, response.text
    trace_path = (
        Path(__file__).resolve().parents[1] / "verification" / "airport-operations" / "trace.json"
    )
    assert AirportResult.model_validate(response.json()) == AirportResult.model_validate_json(
        trace_path.read_bytes()
    )


def test_workbench_airport_accepts_edited_parameters():
    client = TestClient(app)
    response = client.get("/api/airport/scenario")
    assert response.status_code == 200
    scenario = response.json()
    scenario["fault"]["repair_minutes"] = 5
    run = client.post("/api/airport/simulate", json=scenario)
    assert run.status_code == 200, run.text
    result = AirportResult.model_validate(run.json())
    inspection, = [event for event in result.events if event.event_type == "inspection_passed"]
    assert inspection.time == 8
    assert result.tasks == {"PATROL": "completed", "TRANSPORT": "completed"}


def test_fault_during_flight_returns_an_explainable_parameter_error():
    client = TestClient(app)
    scenario = client.get("/api/airport/scenario").json()
    scenario["fault"].update(aircraft_id="AC-02", time=3)
    response = client.post("/api/airport/simulate", json=scenario)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "fault_after_dispatch"
