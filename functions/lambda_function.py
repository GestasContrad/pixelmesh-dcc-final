import json
import uuid
from datetime import datetime, timezone
from typing import Any

VALID_EVENT_TYPES = {"JOB_COMPLETED", "JOB_FAILED"}
VALID_STATUSES = {"COMPLETED", "FAILED"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_valid_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value, version=4)
        return str(parsed) == value.lower()
    except ValueError:
        return False


def _response(status_code: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload, ensure_ascii=False),
    }


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda-compatible handler implementing NotificationEvent v1.0."""
    raw_body = event.get("body")
    if isinstance(raw_body, str):
        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError:
            return _response(
                400,
                {
                    "error": "VALIDATION_ERROR",
                    "message": "Request body must be valid JSON.",
                },
            )
    elif isinstance(raw_body, dict):
        payload = raw_body
    else:
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "Missing event body.",
            },
        )

    if not isinstance(payload, dict):
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "Event payload must be a JSON object.",
            },
        )

    required_fields = [
        "schema_version",
        "event_type",
        "job_id",
        "status",
        "thumbnail_key",
        "processing_ms",
        "error_message",
        "timestamp",
    ]
    missing = [field for field in required_fields if field not in payload]
    if missing:
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": f"Missing required fields: {', '.join(missing)}",
            },
        )

    if payload.get("schema_version") != "1.0":
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "Unsupported schema_version; expected '1.0'.",
            },
        )

    event_type = payload.get("event_type")
    if event_type not in VALID_EVENT_TYPES:
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "event_type must be JOB_COMPLETED or JOB_FAILED.",
            },
        )

    status = payload.get("status")
    if status not in VALID_STATUSES:
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "status must be COMPLETED or FAILED.",
            },
        )

    job_id = payload.get("job_id")
    if not _is_valid_uuid(job_id):
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "Invalid job_id format; expected UUIDv4.",
            },
        )

    processing_ms = payload.get("processing_ms")
    if (
        isinstance(processing_ms, bool)
        or not isinstance(processing_ms, int)
        or processing_ms < 0
    ):
        return _response(
            400,
            {
                "error": "VALIDATION_ERROR",
                "message": "processing_ms must be a non-negative integer.",
            },
        )

    notification_id = f"notif-{uuid.uuid4().hex[:8]}"
    thumbnail_key = payload.get("thumbnail_key")
    error_message = payload.get("error_message")

    if event_type == "JOB_COMPLETED":
        if status != "COMPLETED":
            return _response(
                400,
                {
                    "error": "VALIDATION_ERROR",
                    "message": "event_type JOB_COMPLETED requires status COMPLETED.",
                },
            )
        if not isinstance(thumbnail_key, str) or not thumbnail_key.strip():
            return _response(
                400,
                {
                    "error": "VALIDATION_ERROR",
                    "message": "JOB_COMPLETED event requires a non-empty thumbnail_key.",
                },
            )
        summary = f"Thumbnail ready at {thumbnail_key} ({processing_ms} ms)"
    else:
        if status != "FAILED":
            return _response(
                400,
                {
                    "error": "VALIDATION_ERROR",
                    "message": "event_type JOB_FAILED requires status FAILED.",
                },
            )
        summary = (
            f"Job {job_id} failed after {processing_ms} ms: "
            f"{error_message or 'unknown error'}"
        )

    result = {
        "notification_id": notification_id,
        "job_id": job_id,
        "delivered": True,
        "channel": "local-log",
        "summary": summary,
        "processed_at": _utc_now_iso(),
    }

    print(f"[ServerlessNotification] {json.dumps(result)}", flush=True)
    return _response(200, result)
