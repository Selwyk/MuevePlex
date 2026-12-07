import base64

import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main.worker, "start", lambda: None)
    with TestClient(main.app) as c:
        yield c


def test_health_does_not_need_plex_or_password(client, monkeypatch):
    monkeypatch.setattr(main.settings, "auth_password", "secreto")
    assert client.get("/api/health").json() == {"ok": True}


def test_password_is_required_when_set(client, monkeypatch):
    monkeypatch.setattr(main.settings, "auth_password", "secreto")
    r = client.get("/api/jobs")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    bad = base64.b64encode(b"admin:otra").decode()
    assert client.get("/api/jobs", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    ok = base64.b64encode(b"admin:secreto").decode()
    assert client.get("/api/jobs", headers={"Authorization": f"Basic {ok}"}).status_code == 200


def test_no_password_by_default(client):
    assert client.get("/api/jobs").status_code == 200
