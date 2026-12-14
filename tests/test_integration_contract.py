import io
import json
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from functions.lambda_function import lambda_handler
from services.api.config import Settings
from services.api.main import create_app
from services.api.storage import ObjectNotFoundError
from services.worker.processor import ImageJobProcessor, PermanentProcessingError


class SharedInMemoryInfra:
    """Connects Member A's API and Member B's Worker over shared in-memory stores."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.objects: dict[str, bytes] = {}
        self.jobs_queue: list[str] = []
        self.processing_queue: list[str] = []
        self.dlq: list[str] = []

    # --- API store methods ---
    def check_dependencies(self) -> dict[str, str]:
        return {"mongodb": "up", "redis": "up", "object_storage": "up"}

    def create_job(self, job_doc: dict[str, Any]) -> None:
        self.jobs[job_doc["job_id"]] = dict(job_doc)

    def list_jobs(self, limit: int) -> list[dict[str, Any]]:
        return list(self.jobs.values())[:limit]

    def enqueue_job(self, message: dict[str, Any]) -> None:
        self.jobs_queue.append(json.dumps(message, ensure_ascii=False))

    # --- Shared / Worker repository methods ---
    def get_job(self, job_id: str) -> dict[str, Any] | None:
        doc = self.jobs.get(job_id)
        return dict(doc) if doc is not None else None

    def update_job(self, job_id: str, fields: dict[str, Any]) -> None:
        self.jobs[job_id].update(fields)

    def upload_object(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    def download_object(self, key: str) -> bytes:
        if key not in self.objects:
            raise ObjectNotFoundError(key)
        return self.objects[key]

    def pop_to_processing(self) -> str:
        raw = self.jobs_queue.pop(0)
        self.processing_queue.append(raw)
        return raw

    def ack_processing(self, raw_message: str) -> None:
        if raw_message in self.processing_queue:
            self.processing_queue.remove(raw_message)

    def requeue_job(self, raw_message: str) -> None:
        self.jobs_queue.append(raw_message)

    def push_dlq(self, raw_message: str, reason: str) -> None:
        self.dlq.append(raw_message)


def _invoke_local_lambda(
    function_url: str, event_payload: dict[str, Any], timeout_sec: int
) -> dict[str, Any]:
    resp = lambda_handler({"body": json.dumps(event_payload, ensure_ascii=False)})
    assert resp["statusCode"] == 200, f"Serverless contract rejected worker event: {resp}"
    return json.loads(resp["body"])


def _make_rgba_png_bytes(width: int = 400, height: int = 300) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (30, 120, 210, 180)).save(buf, format="PNG")
    return buf.getvalue()


def test_e2e_contract_api_queue_worker_lambda_happy_path():
    infra = SharedInMemoryInfra()
    app = create_app(settings=Settings(instance_name="api-int-1"), store=infra)
    client = TestClient(app)
    processor = ImageJobProcessor(repo=infra, invoke_fn=_invoke_local_lambda)

    # 1. Client uploads RGBA PNG requesting JPEG 128x128 thumbnail
    post_resp = client.post(
        "/api/v1/jobs",
        files={"file": ("banner.png", _make_rgba_png_bytes(), "image/png")},
        data={"width": "128", "height": "128", "output_format": "jpeg"},
    )
    assert post_resp.status_code == 202
    job_id = post_resp.json()["job_id"]
    assert len(infra.jobs_queue) == 1

    # 2. Worker consumes queue message, generates thumbnail, invokes serverless function
    raw_msg = infra.pop_to_processing()
    outcome = processor.handle_raw_message(raw_msg)
    assert outcome == "completed"
    assert infra.processing_queue == []

    # 3. API returns COMPLETED metadata including notification fields
    status_resp = client.get(f"/api/v1/jobs/{job_id}")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["status"] == "COMPLETED"
    assert status_body["notification_sent"] is True
    assert status_body["notification_id"].startswith("notif-")
    assert status_body["thumbnail_url"] == f"/api/v1/jobs/{job_id}/thumbnail"

    # 4. API streams valid JPEG thumbnail matching requested bounds
    thumb_resp = client.get(f"/api/v1/jobs/{job_id}/thumbnail")
    assert thumb_resp.status_code == 200
    assert thumb_resp.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(thumb_resp.content)) as thumb:
        assert thumb.format == "JPEG"
        assert thumb.mode == "RGB"
        assert max(thumb.size) == 128


def test_e2e_contract_corrupted_payload_marks_failed_409_and_is_idempotent():
    infra = SharedInMemoryInfra()
    app = create_app(settings=Settings(instance_name="api-int-2"), store=infra)
    client = TestClient(app)
    processor = ImageJobProcessor(repo=infra, invoke_fn=_invoke_local_lambda)

    # Valid PNG magic header followed by corrupted payload passes fast API check -> 202
    corrupted_png = b"\x89PNG\r\n\x1a\n" + b"corrupted-image-stream"
    post_resp = client.post(
        "/api/v1/jobs",
        files={"file": ("broken.png", corrupted_png, "image/png")},
    )
    assert post_resp.status_code == 202
    job_id = post_resp.json()["job_id"]

    # Worker fails permanently, triggers JOB_FAILED notification, and acknowledges
    raw_msg = infra.pop_to_processing()
    assert processor.handle_raw_message(raw_msg) == "failed_permanent"
    assert infra.processing_queue == []

    # API returns 409 JOB_FAILED per openapi.yaml v1.0
    thumb_resp = client.get(f"/api/v1/jobs/{job_id}/thumbnail")
    assert thumb_resp.status_code == 409
    assert thumb_resp.json()["error"] == "JOB_FAILED"

    status_body = client.get(f"/api/v1/jobs/{job_id}").json()
    assert status_body["status"] == "FAILED"
    assert status_body["notification_sent"] is True

    # Replaying the same message is safely skipped by idempotency guard
    infra.processing_queue.append(raw_msg)
    assert processor.handle_raw_message(raw_msg) == "skipped_idempotent"
    assert infra.processing_queue == []