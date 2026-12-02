from fastapi.testclient import TestClient

from backend.api import product_routes
from backend.api.demo_app import app


def test_signup_login_and_workspace_persistence_local_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(product_routes, "DATA_DIR", tmp_path)
    monkeypatch.setattr(product_routes, "DB_PATH", tmp_path / "test.sqlite3")
    monkeypatch.setattr(product_routes, "SECRET_PATH", tmp_path / "secret.key")
    monkeypatch.setattr(product_routes, "DATABASE_URL", None)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("AUTONORMALIZER_SECRET_KEY", "test-secret-key-that-is-at-least-32-bytes-long")

    client = TestClient(app)
    signup = client.post("/api/auth/signup", json={"email": "student@example.com", "password": "StrongPass123"})
    assert signup.status_code == 200
    token = signup.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    saved = client.post("/api/workspaces", headers=headers, json={"name": "DBMS project", "data": {"csv": "id,name\\n1,A"}})
    assert saved.status_code == 200
    workspace_id = saved.json()["id"]

    opened = client.get(f"/api/workspaces/{workspace_id}", headers=headers)
    assert opened.status_code == 200
    assert opened.json()["data"]["csv"] == "id,name\\n1,A"

    login = client.post("/api/auth/login", json={"email": "STUDENT@example.com", "password": "StrongPass123"})
    assert login.status_code == 200
    assert login.json()["user"]["email"] == "student@example.com"


def test_vercel_refuses_ephemeral_sqlite_without_database(tmp_path, monkeypatch):
    monkeypatch.setattr(product_routes, "DATA_DIR", tmp_path)
    monkeypatch.setattr(product_routes, "DATABASE_URL", None)
    monkeypatch.setenv("VERCEL", "1")
    try:
        product_routes.db()
    except RuntimeError as exc:
        assert "hosted PostgreSQL" in str(exc)
    else:
        raise AssertionError("Vercel must not silently use ephemeral SQLite storage")
