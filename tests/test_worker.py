import io
import json
import uuid
from typing import Any

from PIL import Image

from services.worker.processor import ImageJobProcessor, TransientProcessingError


def _make_sample_png(width: int = 100, height: int = 80) -> bytes:
    img = Image.new("RGB", (width, height), color=(200, 50, 80))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeWorkerRepo:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.objects: dict[str, bytes] = {}
        self.acked: list[str] = []
        self.requeued: list[str] = []
        self.dlq: list[tuple[str, str]] = []
        self.fail_s3_upload = False

    def ack_processing(self, raw_message: str) -> None:
        self.acked.append(raw_message)

    def requeue_job(self, raw_message: str) -> None:
        self.requeued.append(raw_message)

    def push_dlq(self, raw_message: str, reason: str) -> None:
        self.dlq.append((raw_message, reason))

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self.jobs.get(job_id)

    def update_job(self, job_id: str, fields: dict[str, Any]) -> None:
        self.jobs.setdefault(job_id, {"job_id": job_id}).update(fields)

    def download_object(self, key: str) -> bytes:
        return self.objects[key]

    def upload_object(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_s3_upload:
            raise TransientProcessingError("Simulated S3 upload outage")
        self.objects[key] = data


def _sample_message(job_id: str, attempt: int = 1) -> str:
    return json.dumps(
        {
            "schema_version": "1.0",
            "job_id": job_id,
            "original_key": f"raw/{job_id}.png",
            "original_filename": "photo.png",
            "target_width": 32,
            "target_height": 32,
            "output_format": "webp",
            "attempt": attempt,
            "created_at": "2026-12-13T10:00:00Z",
        }
    )


def test_worker_processes_image_and_triggers_notification():
    repo = FakeWorkerRepo()
    job_id = str(uuid.uuid4())
    repo.objects[f"raw/{job_id}.png"] = _make_sample_png(120, 120)
    repo.jobs[job_id] = {"job_id": job_id, "status": "QUEUED"}

    captured_events: list[dict[str, Any]] = []

    def fake_invoke(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        captured_events.append(payload)
        return {"delivered": True, "notification_id": "notif-12345678"}

    processor = ImageJobProcessor(repo=repo, invoke_fn=fake_invoke)
    raw = _sample_message(job_id)
    outcome = processor.handle_raw_message(raw)

    assert outcome == "completed"
    assert len(repo.acked) == 1
    job = repo.jobs[job_id]
    assert job["status"] == "COMPLETED"
    assert job["thumbnail_key"] == f"thumbnails/{job_id}.webp"
    assert job["notification_sent"] is True
    assert job["notification_id"] == "notif-12345678"
    assert len(captured_events) == 1
    assert captured_events[0]["event_type"] == "JOB_COMPLETED"


def test_worker_idempotency_skips_already_completed_job():
    repo = FakeWorkerRepo()
    job_id = str(uuid.uuid4())
    repo.jobs[job_id] = {"job_id": job_id, "status": "COMPLETED"}

    processor = ImageJobProcessor(repo=repo)
    raw = _sample_message(job_id)
    outcome = processor.handle_raw_message(raw)

    assert outcome == "skipped_idempotent"
    assert len(repo.acked) == 1
    assert repo.objects == {}


def test_worker_marks_corrupted_image_failed_permanently():
    repo = FakeWorkerRepo()
    job_id = str(uuid.uuid4())
    repo.objects[f"raw/{job_id}.png"] = b"corrupted-not-an-image"
    repo.jobs[job_id] = {"job_id": job_id, "status": "QUEUED"}

    events: list[dict[str, Any]] = []

    def fake_invoke(url: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        events.append(payload)
        return {"delivered": True, "notification_id": "notif-fail0001"}

    processor = ImageJobProcessor(repo=repo, invoke_fn=fake_invoke)
    outcome = processor.handle_raw_message(_sample_message(job_id))

    assert outcome == "failed_permanent"
    assert repo.jobs[job_id]["status"] == "FAILED"
    assert len(repo.acked) == 1
    assert events[0]["event_type"] == "JOB_FAILED"


def test_worker_retries_transient_error_and_moves_to_dlq_on_max_attempt():
    repo = FakeWorkerRepo()
    job_id = str(uuid.uuid4())
    repo.objects[f"raw/{job_id}.png"] = _make_sample_png()
    repo.jobs[job_id] = {"job_id": job_id, "status": "QUEUED"}
    repo.fail_s3_upload = True

    processor = ImageJobProcessor(repo=repo, max_retries=3)

    # Attempt 1 -> requeued with attempt=2
    outcome_1 = processor.handle_raw_message(_sample_message(job_id, attempt=1))
    assert outcome_1 == "retried"
    assert len(repo.requeued) == 1
    assert json.loads(repo.requeued[0])["attempt"] == 2

    # Attempt 3 -> moved to DLQ and marked FAILED
    outcome_3 = processor.handle_raw_message(_sample_message(job_id, attempt=3))
    assert outcome_3 == "dlq"
    assert len(repo.dlq) == 1
    assert repo.jobs[job_id]["status"] == "FAILED"
