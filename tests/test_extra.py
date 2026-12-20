"""Additional checks for assignment requirements not fully covered by the starter tests."""
from fastapi.testclient import TestClient

from aiapi.config import Settings
from aiapi.main import create_app
from aiapi.routers import health
from aiapi.services import call_provider
from aiapi.security import RateLimiter
from aiapi.errors import AppError
import pytest

READER = {"X-API-Key": "demo-key-123"}
EDITOR = {"X-API-Key": "demo-key-456"}
ADMIN = {"X-API-Key": "demo-key-789"}


def test_database_persistence(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'test.db'}",
                        upload_dir=tmp_path / "uploads", report_delay_seconds=0)
    with TestClient(create_app(settings)) as client:
        response = client.post("/v1/questions", json={"text": "annual leave"}, headers=READER)
        assert response.status_code == 201
        question_id = response.json()["id"]
        response = client.post("/v1/documents", files={"file": ("parking.txt", b"Parking is free.")}, headers=EDITOR)
        assert response.status_code == 201
    with TestClient(create_app(settings)) as client:
        assert client.get(f"/v1/questions/{question_id}", headers=READER).status_code == 200
        assert client.get("/v1/documents", headers=READER).json()[0]["original_name"] == "parking.txt"
        assert len(list(settings.upload_dir.iterdir())) == 1


def test_database_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "db_ok", lambda session: False)
    settings = Settings(database_url="sqlite://", upload_dir=tmp_path)
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json()["status"] == "not_ready"


def test_provider_retries_then_succeeds():
    class RetryProvider:
        name = "retry"

        def __init__(self):
            self.calls = 0

        def complete(self, question, passages):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("temporary timeout")
            return "answer"

    provider = RetryProvider()
    settings = Settings(provider_retries=2, provider_timeout_seconds=1)
    assert call_provider(settings, provider, "leave", []) == "answer"
    assert provider.calls == 2


def test_rate_limit_resets(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("aiapi.security.time.monotonic", lambda: now[0])
    limiter = RateLimiter(1, 60)
    limiter.check("reader")
    with pytest.raises(AppError) as exc:
        limiter.check("reader")
    assert exc.value.status == 429
    limiter.check("editor")
    now[0] += 60
    limiter.check("reader")


def test_admin_cleanup(tmp_path):
    settings = Settings(database_url="sqlite://", upload_dir=tmp_path, report_delay_seconds=0)
    with TestClient(create_app(settings)) as client:
        response = client.post("/v1/reports", json={"topic": "leave policy"}, headers=EDITOR)
        assert response.status_code == 202
        job_id = response.json()["id"]
        assert client.post("/v1/admin/cleanup", headers=READER).status_code == 403
        assert client.post("/v1/admin/cleanup", headers=ADMIN).json()["deleted_jobs"] == 1
        assert client.get(f"/v1/jobs/{job_id}", headers=READER).status_code == 404


def test_non_utf8_upload(tmp_path):
    settings = Settings(database_url="sqlite://", upload_dir=tmp_path)
    with TestClient(create_app(settings)) as client:
        response = client.post("/v1/documents", files={"file": ("bad.txt", b"\xff\xfe")}, headers=EDITOR)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "NOT_TEXT"
