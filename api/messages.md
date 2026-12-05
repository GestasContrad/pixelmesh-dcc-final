# PixelMesh — Queue & Serverless Event Contract

**Contract Version:** `1.0`  
**Status:** Approved (Stage 1)  
**Owners:** Adel (author), Stanislav (reviewer)

This document defines the message schemas exchanged between:
1. **REST API → Redis Queue → Image Worker** (`ImageJobMessage`)
2. **Image Worker → Local Serverless Notification Function** (`NotificationEvent`)

---

## 1. Queue Topology & Delivery Guarantees

- **Broker:** Redis 7 (`redis:7-alpine`)
- **Primary Queue Key:** `pixelmesh:jobs` (producer pushes via `LPUSH`)
- **In-Flight Processing Key:** `pixelmesh:processing` (worker atomically moves messages via `BLMOVE pixelmesh:jobs pixelmesh:processing RIGHT LEFT`)
- **Dead-Letter Queue Key:** `pixelmesh:dlq` (messages exceeding `MAX_RETRIES = 3` or unparseable JSON)
- **Acknowledgment Rule:** The worker removes a message from `pixelmesh:processing` (`LREM`) **only after** the thumbnail is uploaded to Object Storage and the final status is written to MongoDB.
- **Idempotency Rule:** Before processing, the worker queries MongoDB by `job_id`. If `status in ("COMPLETED", "FAILED")` (any terminal state), the worker skips reprocessing and acknowledges the duplicate message immediately so permanently corrupted jobs are never re-executed.

---

## 2. Queue Message Schema: `ImageJobMessage` (v1.0)

Serialized as UTF-8 JSON.

| Field | Type | Required | Constraints / Description |
| :--- | :--- | :--- | :--- |
| `schema_version` | `string` | Yes | Must be `"1.0"` |
| `job_id` | `string` | Yes | UUIDv4 matching the MongoDB `_id` / `job_id` |
| `original_key` | `string` | Yes | S3 object key of uploaded source image (e.g. `raw/<job_id>.jpg`) |
| `original_filename` | `string` | Yes | Sanitized original filename |
| `target_width` | `integer` | Yes | Target width in pixels (`32` to `2048`) |
| `target_height` | `integer` | Yes | Target height in pixels (`32` to `2048`) |
| `output_format` | `string` | Yes | One of `"png"`, `"jpeg"`, `"webp"` (aligned with `api/openapi.yaml` v1.0.0) |
| `attempt` | `integer` | Yes | Processing attempt counter, starts at `1`, max `3` |
| `created_at` | `string` | Yes | ISO-8601 UTC timestamp |

### Example Payload
```json
{
  "schema_version": "1.0",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "original_key": "raw/550e8400-e29b-41d4-a716-446655440000.jpg",
  "original_filename": "sunset.jpg",
  "target_width": 256,
  "target_height": 256,
  "output_format": "png",
  "attempt": 1,
  "created_at": "2026-12-03T10:15:30Z"
}
