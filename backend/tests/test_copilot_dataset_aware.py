from backend.api.demo_app import app
from fastapi.testclient import TestClient

client = TestClient(app)


def test_offline_copilot_explains_real_2nf_partial_dependencies():
    csv_text = """StudentID,StudentName,CourseID,CourseName,Grade
S101,Aarav,C01,DBMS,A
S101,Aarav,C02,Operating Systems,B+
S102,Diya,C01,DBMS,A-
S102,Diya,C03,Computer Networks,A
S103,Kabir,C02,Operating Systems,B
S103,Kabir,C03,Computer Networks,A-
"""
    fds = [
        {"lhs": ["StudentID"], "rhs": ["StudentName"]},
        {"lhs": ["CourseID"], "rhs": ["CourseName"]},
        {"lhs": ["StudentID", "CourseID"], "rhs": ["Grade"]},
    ]
    response = client.post("/api/copilot", json={
        "question": "Why is this dataset violating 2NF?",
        "csv_text": csv_text,
        "context": {"selectedDependencies": fds},
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "offline-guide"
    assert "StudentID, StudentName" in body["answer"]
    assert "CourseID, CourseName" in body["answer"]
    assert "partial dependency" in body["answer"]
    assert body["findings"]["schema"]["normal_form"] == "1NF"
    assert body["findings"]["decompositions"]["2NF"]["lossless_by_chase"] is True


def test_offline_copilot_explains_real_3nf_transitive_dependency():
    csv_text = """EmployeeID,EmployeeName,DeptID,DeptName,ManagerName
E101,Aarav,D01,Engineering,Neha
E102,Diya,D01,Engineering,Neha
E103,Kabir,D02,Human Resources,Rohan
E104,Meera,D02,Human Resources,Rohan
"""
    fds = [
        {"lhs": ["EmployeeID"], "rhs": ["EmployeeName", "DeptID"]},
        {"lhs": ["DeptID"], "rhs": ["DeptName", "ManagerName"]},
    ]
    response = client.post("/api/copilot", json={
        "question": "Explain why this relation violates 3NF and show the decomposition.",
        "csv_text": csv_text,
        "context": {"selectedDependencies": fds},
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert "transitive dependency" in body["answer"]
    assert "EmployeeID" in body["answer"] and "DeptID" in body["answer"]
    assert body["findings"]["schema"]["normal_form"] == "2NF"
    assert body["findings"]["decompositions"]["3NF"]["lossless_by_chase"] is True


def test_offline_copilot_does_not_claim_nf_without_selected_business_rules():
    response = client.post("/api/copilot", json={
        "question": "Is this already in 3NF?",
        "csv_text": "A,B,C\n1,x,p\n1,x,q\n2,y,p\n",
        "context": {"selectedDependencies": []},
    })
    assert response.status_code == 200
    body = response.json()
    assert "No functional dependencies are selected" in body["answer"]
    assert "cannot reliably decide 2NF or 3NF" in body["answer"]
