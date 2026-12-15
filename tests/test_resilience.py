import json
from unittest.mock import Mock

import httpx
import pytest

from app.llm import LLMResult, LLMService, LLMUnavailable
from app.nl_query import QueryPlan


def online_service(monkeypatch):
    monkeypatch.setenv("LLM_OFFLINE", "false")
    monkeypatch.setenv("OLLAMA_ENABLED", "true")
    service = LLMService(groq_api_key="test-key")
    return service


def test_groq_is_preferred(monkeypatch):
    service = online_service(monkeypatch)
    with service.http:
        request = Mock(return_value='{"n":1}')
        monkeypatch.setattr(service, "_request", request)
        result = service.complete([], json_mode=True, validator=json.loads)
        assert result.provider == "groq" and result.value == {"n": 1}
        assert request.call_count == 1
    service.close()


@pytest.mark.parametrize("failure", [RuntimeError("secret-provider-body"), httpx.ReadTimeout("timeout"), ValueError("invalid")])
def test_groq_failure_falls_back_to_ollama(monkeypatch, failure, caplog):
    service = online_service(monkeypatch)
    calls = []
    def request(provider, *args):
        calls.append(provider)
        if provider == "groq":
            raise failure
        return '{"ok":true}'
    monkeypatch.setattr(service, "_request", request)
    assert service.complete([], validator=json.loads).provider == "ollama"
    assert service.complete([], validator=json.loads).provider == "ollama"
    assert calls == ["groq", "ollama", "ollama"]
    assert service.status()["providers"]["groq"]["state"] == "unavailable"
    assert "secret-provider-body" not in caplog.text
    service._until["groq"] = 0
    monkeypatch.setattr(service, "_request", lambda *args: '{"ok":true}')
    assert service.complete([], validator=json.loads).provider == "groq"
    service.close()


def test_invalid_json_retries_then_fails_over(monkeypatch):
    service = online_service(monkeypatch)
    service.retries = 1
    responses = iter(["not json", "still not json", '{"ok":true}'])
    request = Mock(side_effect=lambda *args: next(responses))
    monkeypatch.setattr(service, "_request", request)
    result = service.complete([], validator=json.loads)
    assert result.provider == "ollama" and request.call_count == 3
    assert request.call_args_list[1].args[1][-1]["role"] == "user"
    service.close()


def test_rate_limit_has_bounded_retries(monkeypatch):
    service = online_service(monkeypatch)
    service.retries = 1
    class RateLimited(Exception):
        status_code = 429
    calls = []
    def request(provider, *args):
        calls.append(provider)
        if provider == "groq":
            raise RateLimited()
        return "local answer"
    monkeypatch.setattr(service, "_request", request)
    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    assert service.complete([]).provider == "ollama"
    assert calls == ["groq", "groq", "ollama"]
    service.close()


def test_auth_failure_immediately_falls_through(monkeypatch):
    service = online_service(monkeypatch)
    service.retries = 2
    class Unauthorized(Exception):
        status_code = 401
    request = Mock(side_effect=[Unauthorized(), "local answer"])
    monkeypatch.setattr(service, "_request", request)
    assert service.complete([]).provider == "ollama"
    assert request.call_count == 2
    service.close()


def test_ollama_transport_uses_nonstreaming_json(monkeypatch):
    monkeypatch.setenv("LLM_OFFLINE", "false")
    service = LLMService(groq_api_key="")
    service.http.close()
    def handle(request):
        body = json.loads(request.content)
        assert request.url.path == "/api/chat"
        assert body["stream"] is False and body["format"] == "json"
        assert body["model"] == service.ollama_model
        return httpx.Response(200, json={"message": {"content": '{"ok":true}'}})
    service.http = httpx.Client(transport=httpx.MockTransport(handle))
    assert service.complete([], json_mode=True, validator=json.loads).value == {"ok": True}
    service.close()


def test_groq_transport_requests_json_mode(monkeypatch):
    service = online_service(monkeypatch)
    response = Mock()
    response.choices = [Mock(message=Mock(content='{"ok":true}'))]
    create = Mock(return_value=response)
    monkeypatch.setattr(service.groq.chat.completions, "create", create)
    assert service.complete([], json_mode=True).provider == "groq"
    assert create.call_args.kwargs["response_format"] == {"type": "json_object"}
    service.close()


def test_prompt_builds_and_contains_shared_time_context(engine):
    prompt = engine._system_prompt()
    assert '"kind": "sql"' in prompt
    assert "2024-03-30 18:06:00" in prompt
    assert "2024-03-25 00:00:00" in prompt
    assert "month_start" in prompt and "NULL" in prompt


SAMPLE_QUESTIONS = [
    "How many tickets are currently open?",
    "Which agent resolved the most tickets this month?",
    "Show me all Critical tickets not resolved within 12 hours.",
    "What is the average customer rating for Technical category tickets?",
    "Are there any anomalies in resolution times this week?",
]


@pytest.mark.parametrize("question", SAMPLE_QUESTIONS)
def test_all_assignment_questions_survive_total_outage(engine, question):
    result = engine.query(question)
    assert result["mode"] == "offline" and result["provider"] == "offline"
    assert result["answer"] and result["warnings"]
    assert result["row_count"] == len(result["data"])
    json.dumps(result, allow_nan=False)


def test_offline_answers_are_correct(engine, ingestion):
    assert engine.query(SAMPLE_QUESTIONS[0])["data"] == [{"open_tickets": 111}]
    expected = ingestion.df.loc[ingestion.df.category.eq("Technical"), "customer_rating"].mean()
    assert engine.query(SAMPLE_QUESTIONS[3])["data"][0]["avg_customer_rating"] == round(expected, 2)
    result = engine.query(SAMPLE_QUESTIONS[1])["data"][0]
    df = ingestion.df
    march = df[df.status.eq("Resolved") & df.created_at.ge("2024-03-01")]
    assert result["resolved"] == march.groupby("agent_id").size().max()
    for row in engine.query(SAMPLE_QUESTIONS[2])["data"]:
        original = df.set_index("ticket_id").loc[row["ticket_id"]]
        assert original.priority == "Critical"
        assert (original.status == "Resolved" and original.resolution_time_hrs > 12) or (
            original.is_unresolved and (ingestion.reference_time() - original.created_at).total_seconds() > 12 * 3600)
    for row in engine.query(SAMPLE_QUESTIONS[4])["data"]:
        assert df.set_index("ticket_id").loc[row["ticket_id"], "created_at"] >= __import__("pandas").Timestamp("2024-03-25")


def test_unknown_offline_question_does_not_guess(engine):
    with pytest.raises(LLMUnavailable):
        engine.query("Predict next quarter's revenue")


def test_llm_query_executes_and_answer_failure_keeps_result(engine, monkeypatch):
    monkeypatch.setenv('LLM_EXPLANATIONS', 'true')
    raw = '{"kind":"sql","sql":"SELECT COUNT(*) AS total FROM tickets_tbl","explanation":"Count tickets"}'
    calls = []
    def complete(messages, **kwargs):
        calls.append(messages)
        if len(calls) > 1:
            raise LLMUnavailable()
        return LLMResult(raw, "groq", "test-model", kwargs["validator"](raw))
    monkeypatch.setattr(engine.llm, "complete", complete)
    result = engine.query("Count every ticket")
    assert result["mode"] == "llm" and result["data"] == [{"total": 500}]
    assert "500" in result["answer"] and result["answer_provider"] == "deterministic"
    assert result["warnings"]


def test_invalid_sql_is_repaired_through_real_chain(engine, monkeypatch):
    monkeypatch.setenv('LLM_EXPLANATIONS', 'true')
    service = online_service(monkeypatch)
    service.retries = 1
    engine.llm.close()
    engine.llm = service
    bad = '{"sql":"SELECT nonexistent FROM tickets_tbl","explanation":"count"}'
    good = '{"sql":"WITH x AS (SELECT COUNT(*) AS n FROM tickets_tbl) SELECT * FROM x","explanation":"count"}'
    request = Mock(side_effect=[bad, good, '{"answer":"There are 500 tickets."}'])
    monkeypatch.setattr(service, "_request", request)
    result = engine.query("Count all tickets")
    assert result["provider"] == "groq" and result["data"] == [{"n": 500}]
    assert request.call_count == 3


def test_executable_but_wrong_monthly_sql_is_repaired(engine, monkeypatch):
    service = online_service(monkeypatch)
    service.retries = 1
    engine.llm.close()
    engine.llm = service
    bad = '{"sql":"SELECT agent_id, COUNT(*) AS n FROM tickets_tbl GROUP BY agent_id ORDER BY n DESC LIMIT 1","explanation":"ranking"}'
    good = '{"sql":"SELECT agent_id, COUNT(*) AS resolved FROM tickets_tbl WHERE status=\'Resolved\' AND created_month=\'2024-03\' GROUP BY agent_id ORDER BY resolved DESC, agent_id LIMIT 1","explanation":"ranking"}'
    request = Mock(side_effect=[bad, good])
    monkeypatch.setattr(service, "_request", request)
    result = engine.query(SAMPLE_QUESTIONS[1])
    assert result["provider"] == "groq" and result["catalog_validated"]
    assert result["data"] == [{"agent_id": "AGT-01", "resolved": 16}]
    assert request.call_count == 2


@pytest.mark.parametrize("raw", ['[]', '{}', '{"sql":123,"explanation":"x"}',
                                  '{"kind":"anomalies","explanation":"x"}',
                                  '{"sql":"SELECT 1","explanation":"x","unexpected":true}'])
def test_bad_plan_shapes_are_rejected(raw):
    with pytest.raises(ValueError):
        QueryPlan.model_validate_json(raw)


def test_anomaly_summary_survives_outage(engine):
    result = engine.detector.detect_all()
    assert result["summary_provider"] == "deterministic"
    assert result["total_anomalies"] == sum(result["counts_by_type"].values())
    assert result["unique_flagged_tickets"] < result["total_anomalies"]
    assert "fixed rules" in result["llm_summary"]
