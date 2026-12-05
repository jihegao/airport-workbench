from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


def test_built_frontend_is_served_when_available() -> None:
    client = TestClient(app)
    index = Path(__file__).resolve().parent.parent / "web" / "index.html"
    if not index.is_file():
        pytest.skip("frontend has not been built")
    response = client.get("/")
    assert response.status_code == 200
    assert "<title>机场建模助手</title>" in response.text



def test_only_airport_and_agent_routes_are_exposed():
    spec = TestClient(app).get("/openapi.json").json()
    assert "/api/airport/model" in spec["paths"]
    assert "/api/airport/batches" in spec["paths"]
    for path in spec["paths"]:
        assert path in {"/", "/health", "/api/meta"} or path.startswith(("/api/airport/", "/api/agent/"))
    assert "/api/agent/requirements/analyze" not in spec["paths"]
