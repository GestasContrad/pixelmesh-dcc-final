import uuid
from typing import Any

from fastapi.testclient import TestClient

from services.api.config import Settings
from services.api.main import create_app
from services.api.storage import DependencyUnavailableError, ObjectNotFoundError

VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeStore:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.objects: dict[str, bytes] = {}
        self.queue: list[dict[str, Any]] = []
        self.deps = {"mongodb": "up", "redis": "up", "object_storage": "up"}
        self.fail_writes = False

    def check_dependencies(self) -> dict[str, str]:
        return dict(self.deps)

    def upload_object(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_writes:
            raise DependencyUnavailableError("Simulated S3 outage")
        self.objects[key] = data

    def download_object(self, key: str) -> bytes:
        if key not in self.objects:
            raise ObjectNotFoundError(key)
        return self.objects[key]

    def create_job(self, job_doc: dict[str, Any]) -> None:
        if self.fail_writes:
            raise DependencyUnavailableError("Simulated MongoDB outage")
        self.jobs[job_doc["job_id"]] = dict(job_doc)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self.jobs.get(job_id)

    def list_jobs(self, limit: int) -> list[dict[str, Any]]:
        return list(self.jobs.values())[:limit]

    def enqueue_job(self, message: dict[str, Any]) -> None:
        if self.fail_writes:
            raise DependencyUnavailableError("Simulated Redis outage")
        self.queue.append(message)


def _make_client(store: FakeStore | None = None) -> tuple[TestClient, FakeStore]:
    fake = store or FakeStore()
    settings = Settings(instance_name="api-test-1", max_upload_mb=1)
    app = create_app(settings=settings, store=fake)
    return TestClient(app), fake


def test_health_ok_and_served_by():
    client, _ = _make_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["served_by"] == "api-test-1"
    assert resp.headers["X-Served-By"] == "api-test-1"


def test_create_job_returns_202_and_enqueues_contract_v1_message():
    client, store = _make_client()
    resp = client.post(
        "/api/v1/jobs",
        files={"file": ("../sunset.png", VALID_PNG_BYTES, "image/png")},
        data={"width": "128", "height": "128", "output_format": "webp"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "QUEUED"
    assert body["served_by"] == "api-test-1"
    assert body["status_url"] == f"/api/v1/jobs/{body['job_id']}"

    assert len(store.queue) == 1
    msg = store.queue[0]
    assert msg["schema_version"] == "1.0"
    assert msg["job_id"] == body["job_id"]
    assert msg["original_filename"] == "sunset.png"
    assert msg["target_width"] == 128
    assert msg["target_height"] == 128
    assert msg["output_format"] == "webp"
    assert msg["attempt"] == 1


def test_create_job_rejects_invalid_image_and_dimensions_400():
    client, _ = _make_client()

    bad_file = client.post(
        "/api/v1/jobs",
        files={"file": ("fake.png", b"not-a-real-image", "image/png")},
    )
    assert bad_file.status_code == 400
    assert bad_file.json()["error"] == "VALIDATION_ERROR"

    bad_dims = client.post(
        "/api/v1/jobs",
        files={"file": ("ok.png", VALID_PNG_BYTES, "image/png")},
        data={"width": "10", "height": "256", "output_format": "png"},
    )
    assert bad_dims.status_code == 400
    assert bad_dims.json()["error"] == "VALIDATION_ERROR"


def test_create_job_rejects_oversized_file_413():
    client, _ = _make_client()
    oversized = VALID_PNG_BYTES + (b"0" * (1024 * 1024 + 10))
    resp = client.post(
        "/api/v1/jobs",
        files={"file": ("big.png", oversized, "image/png")},
    )
    assert resp.status_code == 413
    assert resp.json()["error"] == "PAYLOAD_TOO_LARGE"


def test_get_job_validates_uuid_and_handles_not_found():
    client, _ = _make_client()

    bad_id = client.get("/api/v1/jobs/not-a-uuid")
    assert bad_id.status_code == 400
    assert bad_id.json()["error"] == "VALIDATION_ERROR"

    missing = client.get(f"/api/v1/jobs/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"] == "NOT_FOUND"


def test_thumbnail_409_distinguishes_not_ready_vs_failed_and_serves_completed():
    client, store = _make_client()
    resp = client.post(
        "/api/v1/jobs",
        files={"file": ("pic.png", VALID_PNG_BYTES, "image/png")},
    )
    job_id = resp.json()["job_id"]

    # QUEUED -> 409 JOB_NOT_READY
    queued_resp = client.get(f"/api/v1/jobs/{job_id}/thumbnail")
    assert queued_resp.status_code == 409
    assert queued_resp.json()["error"] == "JOB_NOT_READY"

    # FAILED -> 409 JOB_FAILED
    store.jobs[job_id]["status"] = "FAILED"
    failed_resp = client.get(f"/api/v1/jobs/{job_id}/thumbnail")
    assert failed_resp.status_code == 409
    assert failed_resp.json()["error"] == "JOB_FAILED"

    # COMPLETED -> 200 binary stream with X-Served-By
    thumb_key = f"thumbnails/{job_id}.png"
    store.objects[thumb_key] = VALID_PNG_BYTES
    store.jobs[job_id]["status"] = "COMPLETED"
    store.jobs[job_id]["thumbnail_key"] = thumb_key
    ok_resp = client.get(f"/api/v1/jobs/{job_id}/thumbnail")
    assert ok_resp.status_code == 200
    assert ok_resp.content == VALID_PNG_BYTES
    assert ok_resp.headers["X-Served-By"] == "api-test-1"


def test_create_job_returns_503_when_dependency_unavailable():
    client, store = _make_client()
    store.fail_writes = True
    resp = client.post(
        "/api/v1/jobs",
        files={"file": ("pic.png", VALID_PNG_BYTES, "image/png")},
    )
    assert resp.status_code == 503
    assert resp.json()["error"] == "SERVICE_UNAVAILABLE"


def test_health_returns_503_when_dependency_degraded():
    client, store = _make_client()
    store.deps["mongodb"] = "down"

    resp = client.get("/health")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["served_by"] == "api-test-1"
    assert body["dependencies"]["mongodb"] == "down"
    assert body["dependencies"]["redis"] == "up"
    assert resp.headers["X-Served-By"] == "api-test-1"


def test_list_jobs_returns_jobs_with_limit_and_validates_query():
    client, _ = _make_client()

    for idx in range(3):
        create_resp = client.post(
            "/api/v1/jobs",
            files={"file": (f"img_{idx}.png", VALID_PNG_BYTES, "image/png")},
        )
        assert create_resp.status_code == 202

    list_resp = client.get("/api/v1/jobs?limit=2")
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["served_by"] == "api-test-1"
    assert body["count"] == 2
    assert len(body["jobs"]) == 2

    invalid_limit = client.get("/api/v1/jobs?limit=0")
    assert invalid_limit.status_code == 400
    assert invalid_limit.json()["error"] == "VALIDATION_ERROR"