from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.plus_routes import router as plus_router
from backend.api.product_routes import router as product_router
from backend.engine.fd_engine import FD, second_nf_decompose, is_lossless, is_dependency_preserving


def client():
    app = FastAPI()
    app.include_router(plus_router)
    app.include_router(product_router)
    return TestClient(app)


def test_1nf_expands_multi_value_cells_and_returns_csv():
    c = client()
    csv_text = "StudentID,Name,Phones\nS1,Ada,111|222\nS2,Bob,333\n"
    r = c.post("/plus/analyze", json={
        "csv_text": csv_text, "fds": [], "target": "1NF",
        "repeating_columns": ["Phones"], "value_delimiter": "|", "use_ai": False
    })
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["normalized_row_count"] == 3
    assert "S1,Ada,111" in j["normalized_csv"]
    assert "S1,Ada,222" in j["normalized_csv"]


def test_1nf_rejects_unequal_parallel_repeating_lists():
    c = client()
    csv_text = "ID,Phones,Emails\n1,111|222,a@x|b@x|c@x\n"
    r = c.post("/plus/analyze", json={
        "csv_text": csv_text, "fds": [], "target": "1NF",
        "repeating_columns": ["Phones", "Emails"], "use_ai": False
    })
    assert r.status_code == 400


def test_2nf_decomposition_is_lossless_and_removes_partial_dependencies():
    attrs = {"A", "B", "C", "D", "E"}
    fds = [FD(["A"], ["C"]), FD(["B"], ["D"]), FD(["A", "B"], ["E"])]
    relations = second_nf_decompose(attrs, fds, [])
    assert {frozenset(x) for x in relations} == {
        frozenset({"A", "B", "E"}), frozenset({"A", "C"}), frozenset({"B", "D"})
    }
    assert is_lossless(attrs, relations, fds)
    assert is_dependency_preserving(relations, fds)[0]


def test_3nf_and_bcnf_endpoints_return_schema():
    c = client()
    csv_text = "A,B,C\n1,x,p\n1,y,q\n2,x,r\n"
    fds = [{"lhs": ["A"], "rhs": ["C"]}]
    for target in ("2NF", "3NF", "BCNF"):
        r = c.post("/plus/analyze", json={"csv_text": csv_text, "fds": fds, "target": target, "use_ai": False})
        assert r.status_code == 200, r.text
        assert r.json()["relations"]


def test_4nf_manual_mvd_decomposes_independent_sets():
    c = client()
    csv_text = (
        "StudentID,StudentName,Skill,Hobby\n"
        "S1,Ada,Python,Chess\nS1,Ada,Python,Painting\n"
        "S1,Ada,SQL,Chess\nS1,Ada,SQL,Painting\n"
    )
    r = c.post("/plus/4nf", json={
        "csv_text": csv_text,
        "fds": [{"lhs": ["StudentID"], "rhs": ["StudentName"]}],
        "mvds": [{"lhs": ["StudentID"], "rhs": ["Skill"]},
                 {"lhs": ["StudentID"], "rhs": ["Hobby"]}],
        "use_ai": False
    })
    assert r.status_code == 200, r.text
    assert len(r.json()["relations"]) >= 3
    assert any("MVD" in x for x in r.json()["steps"])


def test_verification_anomalies_whatif_and_er_endpoints():
    c = client()
    vr = c.post("/plus/verify", json={
        "attributes": ["A", "B", "C"],
        "fds": [{"lhs": ["A"], "rhs": ["B"]}],
        "relations": [["A", "B"], ["A", "C"]]
    })
    assert vr.status_code == 200 and vr.json()["passed"]
    csv_text = "A,B,C\n1,x,p\n1,x,q\n2,y,r\n"
    ar = c.post("/plus/anomalies", json={"csv_text": csv_text, "fds": [{"lhs": ["A"], "rhs": ["B"]}]})
    assert ar.status_code == 200
    wr = c.post("/plus/whatif", json={"attributes": ["A", "B"], "fds": [{"lhs": ["A"], "rhs": ["B"]}], "changes": []})
    assert wr.status_code == 200
    er = c.post("/plus/er", json={"relations": [["A", "B"], ["A", "C"]], "fds": [{"lhs": ["A"], "rhs": ["B", "C"]}]})
    assert er.status_code == 200 and er.json()["ddl"]


def test_copilot_works_without_signin_or_api_key():
    c = client()
    r = c.post("/api/copilot", json={"question": "Explain normalization", "csv_text": "A,B\n1,x\n2,y\n"})
    assert r.status_code == 200, r.text
    assert r.json()["source"] in ("offline-guide", "llm")
    assert r.json()["answer"]


def test_export_endpoint_returns_zip():
    c = client()
    csv_text = "StudentID,StudentName\n1,Ada\n2,Bob\n"
    r = c.post("/plus/export", json={
        "csv_text": csv_text, "fds": [{"lhs": ["StudentID"], "rhs": ["StudentName"]}],
        "relations": [["StudentID", "StudentName"]], "names": ["Students"], "dialect": "postgresql"
    })
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.content[:2] == b"PK"
