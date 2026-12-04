import time

from fastapi.testclient import TestClient

from stopswitch.app import create_app
from stopswitch.config import Settings

from .conftest import ROOT


def client(tmp_path, auth="local"):
    s = Settings(db_path=str(tmp_path / "a.db"), auth=auth, operators=["alice@example.com"], policy_path=str(ROOT / "policy.toml"))
    return TestClient(create_app(s))


ALICE = {"x-operator": "alice@example.com"}


def test_stop_and_restart_need_a_named_operator(tmp_path):
    with client(tmp_path) as c:
        assert c.post("/api/resume", json={"reason": "go"}).status_code == 401
        assert c.post("/api/resume", json={"reason": "go"}, headers={"x-operator": "mallory@example.com"}).status_code == 403
        assert c.post("/api/resume", json={"reason": ""}, headers=ALICE).status_code == 400
        assert c.post("/api/resume", json={"reason": "go"}, headers=ALICE).json()["state"] == "RUNNING"
        assert c.post("/api/stop", json={}, headers=ALICE).json()["state"] == "PAUSED"


def test_easyauth_ignores_the_local_header(tmp_path):
    with client(tmp_path, auth="easyauth") as c:
        assert c.post("/api/stop", json={}, headers=ALICE).status_code == 401
        h = {"x-ms-client-principal-name": "Alice@example.com"}
        assert c.post("/api/resume", json={"reason": "go"}, headers=h).status_code == 200


def test_case_flows_to_recommendations(tmp_path):
    with client(tmp_path) as c:
        c.post("/api/resume", json={"reason": "go"}, headers=ALICE)
        assert c.post("/api/cases", json={"id": "1", "cv": "cv", "criteria": ["Python"]}).status_code == 202
        for _ in range(50):
            if c.get("/api/recommendations").json():
                break
            time.sleep(0.02)
        assert [r["case_id"] for r in c.get("/api/recommendations").json()] == ["1"]
        assert "draft" not in str(c.get("/api/manual").json())
