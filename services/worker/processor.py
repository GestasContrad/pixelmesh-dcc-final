import io
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

from PIL import Image, UnidentifiedImageError

PIL_FORMAT_MAP = {
    "png": ("PNG", "image/png", "png"),
    "jpeg": ("JPEG", "image/jpeg", "jpg"),
    "webp": ("WEBP", "image/webp", "webp"),
}


class PermanentProcessingError(Exception):
    """Raised when the input image is corrupted or message schema is invalid."""


class TransientProcessingError(Exception):
    """Raised when S3 or MongoDB temporarily fails and the job can be retried."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def generate_thumbnail(
    image_bytes: bytes,
    target_width: int,
    target_height: int,
    output_format: str,
) -> tuple[bytes, str, str]:
    """Resizes an image while preserving aspect ratio and returns (bytes, mime_type, ext)."""
    fmt_key = output_format.lower()
    if fmt_key not in PIL_FORMAT_MAP:
        raise PermanentProcessingError(f"Unsupported output format: {output_format}")

    pil_format, mime_type, ext = PIL_FORMAT_MAP[fmt_key]
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.load()
            if pil_format == "JPEG":
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
            elif img.mode not in ("RGB", "RGBA", "L"):
                img = img.convert("RGBA")

            img.thumbnail((target_width, target_height), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            img.save(out_buf, format=pil_format)
            return out_buf.getvalue(), mime_type, ext
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PermanentProcessingError(f"Corrupted or unreadable image: {exc}") from exc


def default_invoke_function(
    function_url: str,
    event_payload: dict[str, Any],
    timeout_sec: int,
) -> dict[str, Any]:
    body_bytes = json.dumps(event_payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        function_url,
        data=body_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8"))


class ImageJobProcessor:
    """Implements ImageJobMessage v1.0 processing, idempotency, retries, and function trigger."""

    def __init__(
        self,
        repo: Any,
        function_url: str = "http://function:8080/invoke",
        function_timeout_sec: int = 5,
        max_retries: int = 3,
        invoke_fn: Callable[[str, dict[str, Any], int], dict[str, Any]] | None = None,
    ) -> None:
        self.repo = repo
        self.function_url = function_url
        self.function_timeout_sec = function_timeout_sec
        self.max_retries = max_retries
        self.invoke_fn = invoke_fn or default_invoke_function

    def _trigger_notification(
        self,
        job_id: str,
        status: str,
        thumbnail_key: str | None,
        processing_ms: int,
        error_message: str | None,
    ) -> None:
        event_payload = {
            "schema_version": "1.0",
            "event_type": "JOB_COMPLETED" if status == "COMPLETED" else "JOB_FAILED",
            "job_id": job_id,
            "status": status,
            "thumbnail_key": thumbnail_key,
            "processing_ms": max(0, processing_ms),
            "error_message": error_message,
            "timestamp": utc_now_iso(),
        }
        try:
            fn_resp = self.invoke_fn(
                self.function_url,
                event_payload,
                self.function_timeout_sec,
            )
            if fn_resp.get("delivered"):
                self.repo.update_job(
                    job_id,
                    {
                        "notification_sent": True,
                        "notification_id": fn_resp.get("notification_id"),
                        "updated_at": utc_now_iso(),
                    },
                )
        except Exception as exc:
            # Non-blocking failure policy per api/messages.md Section 3
            print(f"[Worker] Notification call failed for {job_id}: {exc}", flush=True)

    def handle_raw_message(self, raw_message: str) -> str:
        """
        Processes a single raw JSON string from `pixelmesh:processing`.
        Returns an outcome tag: 'completed', 'skipped_idempotent', 'failed_permanent',
        'retried', or 'dlq'.
        """
        try:
            msg = json.loads(raw_message)
            if msg.get("schema_version") != "1.0":
                raise ValueError(
                    f"Unsupported schema_version: {msg.get('schema_version')!r}"
                )
            job_id = msg["job_id"]
            original_key = msg["original_key"]
            target_width = int(msg["target_width"])
            target_height = int(msg["target_height"])
            output_format = str(msg["output_format"]).lower()
            attempt = int(msg.get("attempt", 1))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            self.repo.push_dlq(raw_message, reason=f"Invalid message schema: {exc}")
            self.repo.ack_processing(raw_message)
            return "dlq"

        start_time = time.monotonic()

        try:
            existing = self.repo.get_job(job_id)
            if existing is not None and existing.get("status") in {"COMPLETED", "FAILED"}:
                self.repo.ack_processing(raw_message)
                return "skipped_idempotent"

            self.repo.update_job(
                job_id,
                {"status": "PROCESSING", "updated_at": utc_now_iso()},
            )

            original_bytes = self.repo.download_object(original_key)
            thumb_bytes, mime_type, ext = generate_thumbnail(
                original_bytes,
                target_width=target_width,
                target_height=target_height,
                output_format=output_format,
            )

            thumbnail_key = f"thumbnails/{job_id}.{ext}"
            self.repo.upload_object(thumbnail_key, thumb_bytes, mime_type)

            now = utc_now_iso()
            self.repo.update_job(
                job_id,
                {
                    "status": "COMPLETED",
                    "thumbnail_key": thumbnail_key,
                    "thumbnail_size_bytes": len(thumb_bytes),
                    "error_message": None,
                    "updated_at": now,
                },
            )

            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            self._trigger_notification(
                job_id=job_id,
                status="COMPLETED",
                thumbnail_key=thumbnail_key,
                processing_ms=elapsed_ms,
                error_message=None,
            )

            # Acknowledge queue message ONLY after S3 upload and MongoDB update succeed
            self.repo.ack_processing(raw_message)
            return "completed"

        except PermanentProcessingError as exc:
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            err_text = str(exc)
            try:
                self.repo.update_job(
                    job_id,
                    {
                        "status": "FAILED",
                        "error_message": err_text,
                        "updated_at": utc_now_iso(),
                    },
                )
            except TransientProcessingError:
                pass
            self._trigger_notification(
                job_id=job_id,
                status="FAILED",
                thumbnail_key=None,
                processing_ms=elapsed_ms,
                error_message=err_text,
            )
            self.repo.ack_processing(raw_message)
            return "failed_permanent"

        except TransientProcessingError as exc:
            if attempt < self.max_retries:
                next_msg = dict(msg)
                next_msg["attempt"] = attempt + 1
                self.repo.requeue_job(json.dumps(next_msg, ensure_ascii=False))
                self.repo.ack_processing(raw_message)
                return "retried"

            try:
                self.repo.update_job(
                    job_id,
                    {
                        "status": "FAILED",
                        "error_message": f"Max retries exceeded: {exc}",
                        "updated_at": utc_now_iso(),
                    },
                )
            except TransientProcessingError:
                pass
            self.repo.push_dlq(raw_message, reason=f"Max retries exceeded: {exc}")
            self.repo.ack_processing(raw_message)
            return "dlq"
