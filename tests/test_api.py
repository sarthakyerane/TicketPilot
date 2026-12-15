import pytest
from fastapi.testclient import TestClient

from main import app
from test_resilience import SAMPLE_QUESTIONS


@pytest.fixture
def client():
    with TestClient(app) as instance:
        yield instance


@pytest.mark.parametrize("path", ["/health", "/docs", "/openapi.json", "/analytics",
    "/analytics/agents", "/analytics/sla", "/anomalies", "/anomalies?llm_summary=false",
    "/anomalies/slow_resolution"])
def test_endpoints_work_without_any_llm(client, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("question", SAMPLE_QUESTIONS)
def test_sample_questions_return_success_in_outage(client, question):
    response = client.post("/query", json={"question": question})
    assert response.status_code == 200
    body = response.json()
    assert body["success"] and body["mode"] == "offline"


def test_unavailable_unknown_question_returns_503(client):
    response = client.post("/query", json={"question": "Forecast future revenue"})
    assert response.status_code == 503 and response.headers["Retry-After"] == "30"
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("payload,code", [({}, 422), ({"question": " "}, 400),
    ({"question": ""}, 422), ({"question": "x" * 2001}, 422)])
def test_query_input_validation(client, payload, code):
    assert client.post("/query", json=payload).status_code == code


def test_sql_endpoint_cannot_mutate_data(client):
    response = client.post("/sql", json={"sql": "DELETE FROM tickets_tbl RETURNING ticket_id"})
    assert response.status_code == 400
    assert client.post("/sql", json={"sql": "SELECT COUNT(*) AS n FROM tickets_tbl"}).json()["data"] == [{"n": 500}]


def test_invalid_anomaly_type_returns_400(client):
    assert client.get("/anomalies/unknown").status_code == 400
