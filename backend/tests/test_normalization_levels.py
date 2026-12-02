from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.plus_routes import router
from backend.engine.fd_engine import FD, second_nf_decompose

def test_second_nf_decomposes_partial_dependencies():
    attrs = {"StudentID", "CourseID", "StudentName", "CourseName", "Grade"}
    fds = [
        FD(["StudentID"], ["StudentName"]),
        FD(["CourseID"], ["CourseName"]),
        FD(["StudentID", "CourseID"], ["Grade"]),
    ]
    relations = second_nf_decompose(attrs, fds, [])
    assert {frozenset(r) for r in relations} == {
        frozenset({"StudentID", "StudentName"}),
        frozenset({"CourseID", "CourseName"}),
        frozenset({"StudentID", "CourseID", "Grade"}),
    }

def test_normalization_api_accepts_1nf_and_2nf():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    csv_text = "StudentID,CourseID,StudentName,CourseName,Grade\n1,C1,Ada,DBMS,A\n1,C2,Ada,OS,B\n2,C1,Bob,DBMS,A\n"
    fds = [
        {"lhs": ["StudentID"], "rhs": ["StudentName"]},
        {"lhs": ["CourseID"], "rhs": ["CourseName"]},
        {"lhs": ["StudentID", "CourseID"], "rhs": ["Grade"]},
    ]
    for target in ("1NF", "2NF"):
        response = client.post("/plus/analyze", json={
            "csv_text": csv_text, "fds": fds, "target": target, "use_ai": False
        })
        assert response.status_code == 200
        assert response.json()["target"] == target
        assert response.json()["relations"]


def test_selected_normal_forms_return_a_completed_decomposition():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    csv_text = "StudentID,CourseID,StudentName,CourseName,Grade\n1,C1,Ada,DBMS,A\n1,C2,Ada,OS,B\n2,C1,Bob,DBMS,A\n"
    fds = [
        {"lhs": ["StudentID"], "rhs": ["StudentName"]},
        {"lhs": ["CourseID"], "rhs": ["CourseName"]},
        {"lhs": ["StudentID", "CourseID"], "rhs": ["Grade"]},
    ]
    for target in ("2NF", "3NF", "BCNF"):
        response = client.post("/plus/analyze", json={
            "csv_text": csv_text, "fds": fds, "target": target, "use_ai": False
        })
        assert response.status_code == 200
        result = response.json()
        assert result["target"] == target
        assert result["relations"]
        assert all(result["relations"])
        assert result["normalization_steps"] or target == "BCNF"
