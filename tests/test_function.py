import json
import uuid

from functions.lambda_function import lambda_handler


def test_lambda_handler_accepts_valid_completed_event():
    job_id = str(uuid.uuid4())
    event = {
        "body": json.dumps(
            {
                "schema_version": "1.0",
                "event_type": "JOB_COMPLETED",
                "job_id": job_id,
                "status": "COMPLETED",
                "thumbnail_key": f"thumbnails/{job_id}.png",
                "processing_ms": 145,
                "error_message": None,
                "timestamp": "2026-12-13T10:05:00Z",
            }
        )
    }
    resp = lambda_handler(event)
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert body["delivered"] is True
    assert body["job_id"] == job_id
    assert body["notification_id"].startswith("notif-")
    assert "145 ms" in body["summary"]


def test_lambda_handler_accepts_valid_failed_event():
    job_id = str(uuid.uuid4())
    event = {
        "body": json.dumps(
            {
                "schema_version": "1.0",
                "event_type": "JOB_FAILED",
                "job_id": job_id,
                "status": "FAILED",
                "thumbnail_key": None,
                "processing_ms": 12,
                "error_message": "Corrupted image",
                "timestamp": "2026-12-13T10:05:00Z",
            }
        )
    }
    resp = lambda_handler(event)
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert body["delivered"] is True
    assert "Corrupted image" in body["summary"]


def test_lambda_handler_rejects_invalid_uuid_or_negative_duration():
    bad_event = {
        "body": json.dumps(
            {
                "schema_version": "1.0",
                "event_type": "JOB_COMPLETED",
                "job_id": "not-a-valid-uuid",
                "status": "COMPLETED",
                "thumbnail_key": "thumbnails/x.png",
                "processing_ms": -5,
                "error_message": None,
                "timestamp": "2026-12-13T10:05:00Z",
            }
        )
    }
    resp = lambda_handler(bad_event)
    assert resp["statusCode"] == 400
    body = json.loads(resp["body"])
    assert body["error"] == "VALIDATION_ERROR"


def test_lambda_handler_rejects_mismatched_event_status_or_missing_thumbnail_key():
    job_id = str(uuid.uuid4())
    mismatched_event = {
        "body": json.dumps(
            {
                "schema_version": "1.0",
                "event_type": "JOB_COMPLETED",
                "job_id": job_id,
                "status": "FAILED",
                "thumbnail_key": None,
                "processing_ms": 20,
                "error_message": None,
                "timestamp": "2026-12-13T10:05:00Z",
            }
        )
    }
    resp = lambda_handler(mismatched_event)
    assert resp["statusCode"] == 400
    body = json.loads(resp["body"])
    assert body["error"] == "VALIDATION_ERROR"

