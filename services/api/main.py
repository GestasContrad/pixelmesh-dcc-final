import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from services.api.config import Settings
from services.api.storage import (
    DependencyUnavailableError,
    ObjectNotFoundError,
    PixelMeshStore,
)

ALLOWED_OUTPUT_FORMATS = {"png", "jpeg", "webp"}
FORMAT_TO_MIME = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _detect_image_format(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _sanitize_filename(raw_name: str | None) -> str:
    base = Path(raw_name or "upload.bin").name
    cleaned = SAFE_FILENAME_RE.sub("_", base).strip("._")
    return (cleaned or "upload.bin")[:120]


def _validate_uuid(job_id: str) -> bool:
    try:
        parsed = uuid.UUID(job_id, version=4)
        return str(parsed) == job_id.lower()
    except ValueError:
        return False


def _error_response(
    status_code: int, error: str, message: str, served_by: str
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "message": message, "served_by": served_by},
        headers={"X-Served-By": served_by},
    )


def _format_job_response(doc: dict[str, Any], served_by: str) -> dict[str, Any]:
    job_id = doc["job_id"]
    is_completed = doc.get("status") == "COMPLETED" and bool(doc.get("thumbnail_key"))
    return {
        "job_id": job_id,
        "status": doc["status"],
        "served_by": served_by,
        "original_filename": doc["original_filename"],
        "target_width": doc["target_width"],
        "target_height": doc["target_height"],
        "output_format": doc["output_format"],
        "original_key": doc["original_key"],
        "thumbnail_key": doc.get("thumbnail_key"),
        "thumbnail_url": f"/api/v1/jobs/{job_id}/thumbnail" if is_completed else None,
        "thumbnail_size_bytes": doc.get("thumbnail_size_bytes"),
        "notification_sent": bool(doc.get("notification_sent", False)),
        "notification_id": doc.get("notification_id"),
        "error_message": doc.get("error_message"),
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
    }


def create_app(
    settings: Settings | None = None,
    store: Any | None = None,
) -> FastAPI:
    cfg = settings or Settings()
    backend = store or PixelMeshStore(cfg)

    app = FastAPI(title="PixelMesh Distributed Image Processing API", version="1.0.0")

    @app.middleware("http")
    async def add_served_by_header(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Served-By"] = cfg.instance_name
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ):
        return _error_response(
            400,
            "VALIDATION_ERROR",
            f"Invalid request parameters: {exc.errors()[0].get('msg', 'validation failed')}",
            cfg.instance_name,
        )

    @app.exception_handler(DependencyUnavailableError)
    async def dependency_exception_handler(
        request: Request, exc: DependencyUnavailableError
    ):
        return _error_response(
            503,
            "SERVICE_UNAVAILABLE",
            str(exc),
            cfg.instance_name,
        )

    @app.get("/live", include_in_schema=False)
    def liveness():
        """Internal liveness endpoint used only for container healthchecks."""
        return {"status": "alive", "served_by": cfg.instance_name}

    @app.get("/health")
    def health_check():
        deps = backend.check_dependencies()
        all_up = all(v == "up" for v in deps.values())
        payload = {
            "status": "ok" if all_up else "degraded",
            "served_by": cfg.instance_name,
            "dependencies": deps,
        }
        return JSONResponse(status_code=200 if all_up else 503, content=payload)

    @app.post("/api/v1/jobs", status_code=202)
    async def create_image_job(
        file: UploadFile = File(...),
        width: int = Form(256),
        height: int = Form(256),
        output_format: str = Form("png"),
    ):
        if not (32 <= width <= 2048) or not (32 <= height <= 2048):
            return _error_response(
                400,
                "VALIDATION_ERROR",
                "width and height must be between 32 and 2048 pixels.",
                cfg.instance_name,
            )

        normalized_fmt = output_format.strip().lower()
        if normalized_fmt not in ALLOWED_OUTPUT_FORMATS:
            return _error_response(
                400,
                "VALIDATION_ERROR",
                "output_format must be one of: png, jpeg, webp.",
                cfg.instance_name,
            )

        content = await file.read()
        if not content:
            return _error_response(
                400,
                "VALIDATION_ERROR",
                "Uploaded file is empty.",
                cfg.instance_name,
            )

        if len(content) > cfg.max_upload_bytes:
            return _error_response(
                413,
                "PAYLOAD_TOO_LARGE",
                f"Uploaded file exceeds maximum allowed size of {cfg.max_upload_mb} MB.",
                cfg.instance_name,
            )

        detected_fmt = _detect_image_format(content)
        if detected_fmt is None:
            return _error_response(
                400,
                "VALIDATION_ERROR",
                "Unsupported or invalid image file. Only JPEG, PNG, and WEBP are allowed.",
                cfg.instance_name,
            )

        job_id = str(uuid.uuid4())
        now = _utc_now_iso()
        ext = "jpg" if detected_fmt == "jpeg" else detected_fmt
        original_key = f"raw/{job_id}.{ext}"
        safe_name = _sanitize_filename(file.filename)

        backend.upload_object(original_key, content, FORMAT_TO_MIME[detected_fmt])

        job_doc = {
            "job_id": job_id,
            "status": "QUEUED",
            "original_filename": safe_name,
            "target_width": width,
            "target_height": height,
            "output_format": normalized_fmt,
            "original_key": original_key,
            "thumbnail_key": None,
            "thumbnail_size_bytes": None,
            "notification_sent": False,
            "notification_id": None,
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }
        backend.create_job(job_doc)

        queue_message = {
            "schema_version": "1.0",
            "job_id": job_id,
            "original_key": original_key,
            "original_filename": safe_name,
            "target_width": width,
            "target_height": height,
            "output_format": normalized_fmt,
            "attempt": 1,
            "created_at": now,
        }
        backend.enqueue_job(queue_message)

        return JSONResponse(
            status_code=202,
            content={
                "job_id": job_id,
                "status": "QUEUED",
                "served_by": cfg.instance_name,
                "status_url": f"/api/v1/jobs/{job_id}",
                "created_at": now,
            },
        )

    @app.get("/api/v1/jobs")
    def list_jobs(limit: int = Query(20, ge=1, le=100)):
        docs = backend.list_jobs(limit=limit)
        jobs = [_format_job_response(doc, cfg.instance_name) for doc in docs]
        return {
            "served_by": cfg.instance_name,
            "count": len(jobs),
            "jobs": jobs,
        }

    @app.get("/api/v1/jobs/{job_id}")
    def get_job_status(job_id: str):
        if not _validate_uuid(job_id):
            return _error_response(
                400,
                "VALIDATION_ERROR",
                "Invalid job_id format; expected UUIDv4.",
                cfg.instance_name,
            )

        doc = backend.get_job(job_id)
        if doc is None:
            return _error_response(
                404,
                "NOT_FOUND",
                f"Job {job_id} was not found.",
                cfg.instance_name,
            )

        return _format_job_response(doc, cfg.instance_name)

    @app.get("/api/v1/jobs/{job_id}/thumbnail")
    def download_thumbnail(job_id: str):
        if not _validate_uuid(job_id):
            return _error_response(
                400,
                "VALIDATION_ERROR",
                "Invalid job_id format; expected UUIDv4.",
                cfg.instance_name,
            )

        doc = backend.get_job(job_id)
        if doc is None:
            return _error_response(
                404,
                "NOT_FOUND",
                f"Job {job_id} was not found.",
                cfg.instance_name,
            )

        status = doc.get("status")
        if status in {"QUEUED", "PROCESSING"}:
            return _error_response(
                409,
                "JOB_NOT_READY",
                f"Thumbnail is not ready yet; current job status is {status}.",
                cfg.instance_name,
            )
        if status == "FAILED":
            return _error_response(
                409,
                "JOB_FAILED",
                "Thumbnail cannot be downloaded because job processing failed.",
                cfg.instance_name,
            )

        thumbnail_key = doc.get("thumbnail_key")
        if not thumbnail_key:
            return _error_response(
                404,
                "NOT_FOUND",
                "Thumbnail object key is missing for completed job.",
                cfg.instance_name,
            )

        try:
            image_bytes = backend.download_object(thumbnail_key)
        except ObjectNotFoundError:
            return _error_response(
                404,
                "NOT_FOUND",
                f"Thumbnail object {thumbnail_key} was not found in storage.",
                cfg.instance_name,
            )

        media_type = FORMAT_TO_MIME.get(doc.get("output_format", "png"), "image/png")
        return Response(
            content=image_bytes,
            media_type=media_type,
            headers={"X-Served-By": cfg.instance_name},
        )

    return app


app = create_app()