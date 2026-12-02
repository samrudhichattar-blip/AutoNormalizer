"""Regression tests for bugs found during UI walkthrough."""
import os
from pathlib import Path
from fastapi.testclient import TestClient
from backend.api.demo_app import app

client = TestClient(app)
ROOT = Path(__file__).resolve().parents[2]


def test_1nf_csv_uses_real_newlines():
    csv = (ROOT / "sample_data" / "first_nf_repeating_values.csv").read_text()
    r = client.post("/plus/analyze", json={
        "csv_text": csv, "fds": [], "target": "1NF", "use_ai": False,
        "dialect": "postgresql", "repeating_columns": ["PhoneNumbers"], "value_delimiter": "|"})
    assert r.status_code == 200
    out = r.json()["normalized_csv"]
    assert "\\n" not in out                      # no literal backslash-n
    assert len(out.strip().splitlines()) == 7    # header + 6 atomic rows
    assert '"Sana"' not in out                   # no spurious quoting


def test_copilot_answer_has_no_literal_backslash_n():
    r = client.post("/api/copilot", json={"question": "What is 3NF?", "csv_text": "a,b\n1,2", "context": {}})
    assert r.status_code == 200
    assert "\\n" not in r.json()["answer"]


def test_frontend_survives_missing_mermaid_and_has_1nf_sample():
    html = (ROOT / "frontend_demo" / "index.html").read_text(encoding="utf-8")
    assert 'typeof mermaid !== "undefined"' in html
    assert "oneNF:" in html
