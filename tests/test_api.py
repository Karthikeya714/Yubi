import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from voiceguard.api import MAX_BODY_BYTES, create_app
from voiceguard.rules import RuleEngine
from voiceguard.service import EvaluationService
from voiceguard.storage import Storage

DISC = {"speaker": "agent", "text": "Hello, this call may be recorded."}


def conv(cid="c-1", text="Happy to help."):
    return {"conversation_id": cid, "messages": [DISC, {"speaker": "agent", "text": text}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "api.db")


@pytest.fixture
def client(db):
    return TestClient(create_app(EvaluationService(Storage(db))), raise_server_exceptions=False)


def is_error(r, status, code):
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code
    return r.json()["error"]


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["database"] == "ok"


def test_health_degraded_when_db_broken(db, client):
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE findings"); c.execute("DROP TABLE evaluations")
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["status"] == "degraded"


def test_evaluate_new_flagged_then_get(client):
    r = client.post("/evaluate", json=conv(text="I guarantee it. Mail a@b.com"))
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "evaluated" and body["result"]["status"] == "flagged"
    assert {f["rule_id"] for f in body["result"]["findings"]} == {"VG-002", "VG-003"}
    assert "a@b.com" not in r.text
    g = client.get(f"/results/{body['result']['evaluation_id']}")
    assert g.status_code == 200 and g.json() == body["result"]


def test_evaluate_clean(client):
    r = client.post("/evaluate", json=conv())
    assert r.status_code == 201 and r.json()["result"]["status"] == "clean"


def test_duplicate_returns_200_same_result(client):
    first = client.post("/evaluate", json=conv(text="risk-free")).json()
    r = client.post("/evaluate", json=conv(text="risk-free"))
    assert r.status_code == 200 and r.json()["status"] == "duplicate"
    assert r.json()["result"] == first["result"]


def test_conflict_409(client):
    client.post("/evaluate", json=conv(text="one"))
    is_error(client.post("/evaluate", json=conv(text="two")), 409, "conflict")


@pytest.mark.parametrize("payload", [
    {}, {"conversation_id": "x"}, conv(cid="bad id"),
    {"conversation_id": "x", "messages": [{"speaker": "robot", "text": "hi"}]},
    {"conversation_id": "x", "messages": [{"speaker": "agent", "text": "  "}]},
    {"conversation_id": "x", "messages": []}, [], "text", None,
])
def test_invalid_requests_422(client, payload):
    is_error(client.post("/evaluate", json=payload), 422, "validation_error")


def test_validation_errors_do_not_echo_input(client):
    secret = "SECRET-4111111111111111"
    r = client.post("/evaluate", json={"conversation_id": "bad id " + secret,
                                       "messages": [{"speaker": "robot", "text": secret}]})
    assert r.status_code == 422 and secret not in r.text


def test_malformed_json_422_no_echo(client):
    r = client.post("/evaluate", content='{"conversation_id": "SECRETX", ', headers={"content-type": "application/json"})
    assert r.status_code == 422 and "SECRETX" not in r.text and r.json()["error"]["code"] == "validation_error"


def test_oversized_body_413(client):
    r = client.post("/evaluate", content=b"x" * (MAX_BODY_BYTES + 1), headers={"content-type": "application/json"})
    is_error(r, 413, "payload_too_large")


def test_unknown_result_404(client):
    is_error(client.get("/results/ev-doesnotexist"), 404, "not_found")
    is_error(client.get("/results/" + "x" * 500), 422, "validation_error")


def test_unknown_route_and_method(client):
    is_error(client.get("/nope"), 404, "not_found")
    is_error(client.get("/evaluate"), 405, "method_not_allowed")


# ---- batch ----
def test_batch_mixed_outcomes(client):
    payload = {"conversations": [conv("a"), conv("b", "risk-free"), conv("a"), conv("a", "changed"),
                                 {"conversation_id": "bad"}]}
    r = client.post("/evaluate/batch", json=payload)
    assert r.status_code == 200
    b = r.json()
    assert b["total"] == 5 and [i["status"] for i in b["items"]] == [
        "evaluated", "evaluated", "duplicate", "conflict", "rejected"]
    assert b["counts"] == {"evaluated": 2, "duplicate": 1, "conflict": 1, "rejected": 1, "error": 0}
    assert sum(b["counts"].values()) == b["total"]
    assert client.get(f"/results/{b['items'][1]['evaluation_id']}").json()["status"] == "flagged"


@pytest.mark.parametrize("payload", [{}, {"conversations": []}, {"conversations": "x"}, [conv()], None,
                                     {"conversations": [conv()] * 1001}])
def test_batch_bad_envelope_422(client, payload):
    is_error(client.post("/evaluate/batch", json=payload), 422, "validation_error")


def test_batch_accepts_1000(client):
    r = client.post("/evaluate/batch", json={"conversations": [conv(f"id-{i}") for i in range(1000)]})
    assert r.status_code == 200 and r.json()["counts"]["evaluated"] == 1000


def test_batch_sample_file(client):
    rows = [json.loads(l) for l in open("data/sample_conversations.jsonl", encoding="utf-8")]
    r = client.post("/evaluate/batch", json={"conversations": rows})
    assert r.json()["counts"]["evaluated"] == 17
    s = client.get("/metrics/summary").json()
    assert s["total_conversations"] == 17 and s["flagged"] == 10   # from expected_outcomes.json


# ---- metrics ----
def test_metrics_summary_empty_and_filled(client):
    assert client.get("/metrics/summary").json()["total_conversations"] == 0
    client.post("/evaluate", json=conv("a")); client.post("/evaluate", json=conv("b", "risk-free"))
    s = client.get("/metrics/summary").json()
    assert s["total_conversations"] == 2 and s["flagged"] == 1 and s["flagged_percent"] == 50.0


# ---- failure paths ----
def test_storage_failure_503_not_success(db, client):
    with sqlite3.connect(db) as c:
        c.execute("CREATE TRIGGER boom BEFORE INSERT ON findings BEGIN SELECT RAISE(ABORT,'boom'); END;")
    r = client.post("/evaluate", json=conv(text="risk-free"))
    is_error(r, 503, "storage_error")
    assert "boom" not in r.text
    assert client.get("/metrics/summary").json()["total_conversations"] == 0


def test_engine_failure_500(db):
    class Boom(RuleEngine):
        def evaluate(self, c):
            raise RuntimeError("secret internal detail")
    cl = TestClient(create_app(EvaluationService(Storage(db), Boom())), raise_server_exceptions=False)
    r = cl.post("/evaluate", json=conv())
    is_error(r, 500, "evaluation_error")
    assert "secret" not in r.text


def test_unexpected_exception_500_generic(db):
    class Bad(EvaluationService):
        def summary(self):
            raise RuntimeError("secret internal detail")
    cl = TestClient(create_app(Bad(Storage(db))), raise_server_exceptions=False)
    r = cl.get("/metrics/summary")
    is_error(r, 500, "internal_error")
    assert "secret" not in r.text and "Traceback" not in r.text


def test_default_service_created_lazily_from_env(tmp_path, monkeypatch):
    path = tmp_path / "env.db"
    monkeypatch.setenv("VOICEGUARD_DB", str(path))
    app = create_app()
    assert not path.exists()                     # importing/creating the app has no side effects
    assert TestClient(app).get("/health").status_code == 200 and path.exists()


# ---- docs match implementation ----
def test_openapi_documents_real_routes(client):
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]) == {"/health", "/evaluate", "/evaluate/batch",
                                  "/results/{evaluation_id}", "/metrics/summary"}
    assert set(spec["paths"]["/evaluate"]["post"]["responses"]) >= {"200", "201", "409", "422"}
