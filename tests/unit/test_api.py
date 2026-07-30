from fastapi.testclient import TestClient

from siebel_parser_service.api import app

client = TestClient(app)


def test_liveness_does_not_depend_on_database():
    response = client.get("/internal/v1/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "UP"}


def test_version_exposes_supported_object_types():
    response = client.get("/internal/v1/version")

    assert response.status_code == 200
    assert "BC" in response.json()["supported_object_types"]
    assert "RUNTIME_EVENT" in response.json()["supported_object_types"]
