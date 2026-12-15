# PixelMesh — System Architecture, Decisions & Trade-offs

## 1. Component Diagram & Data Flows

### Mermaid Component Diagram

```mermaid
flowchart LR
    Client([Client / curl]) -->|HTTP :8080| Nginx[Nginx Load Balancer]
    Nginx -->|Round-Robin + Failover| API1[FastAPI api1]
    Nginx -->|Round-Robin + Failover| API2[FastAPI api2]

    API1 & API2 -->|1. Put raw/job_id.ext| S3[(RustFS S3 Storage)]
    API1 & API2 -->|2. Insert QUEUED| Mongo[(MongoDB 3-Node RS rs0)]
    API1 & API2 -->|3. LPUSH job| Redis[(Redis 7 Queue)]

    Redis -->|4. BLMOVE to processing| Worker[Pillow Image Worker]
    Worker -->|5. Idempotency check| Mongo
    Worker -->|6. Get raw & Put thumb| S3
    Worker -->|7. Update COMPLETED| Mongo
    Worker -->|8. POST /invoke| Lambda[Local Lambda Notification]
    Worker -->|9. LREM ack after save| Redis
```

### ASCII Architecture Overview

```text
                       +----------------------+
                       |   Client (HTTP/REST) |
                       +----------+-----------+
                                  | :8080
                       +----------v-----------+
                       |  Nginx Load Balancer |
                       +----+------------+----+
                            |            |
                   +--------v---+    +---v--------+
                   | FastAPI    |    | FastAPI    |   (Stateless API tier)
                   | api1 :8000 |    | api2 :8000 |
                   +--+----+--+-+    +-+--+----+--+
                      |    |  |        |  |    |
         +------------+    |  +---+----+  |    +------------+
         |                 |      |       |                 |
         v                 v      v       v                 v
+--------+--------+  +-----+------+----+  +-----------------+---+
| RustFS S3       |  | MongoDB 3-Node  |  | Redis 7 Queue       |
| pixelmesh-images|  | Replica Set rs0 |  | jobs/processing/dlq |
+--------+--------+  +--------+--------+  +----------+----------+
         ^                    ^                      | BLMOVE
         |                    |                      v
         |            +-------+----------------------+----------+
         +------------+    Image Worker (Pillow, idempotent)    |
                      +--------------------+--------------------+
                                           | POST /invoke (5s timeout)
                                           v
                      +--------------------+--------------------+
                      | Local Serverless Function (Lambda-like) |
                      +-----------------------------------------+
```

### End-to-End Data Flow

1. **Client Upload (`POST /api/v1/jobs`):** Nginx routes the request to `api1` or `api2`. The API validates file magic bytes (`PNG`, `JPEG`, `WEBP`), payload size (`<= 5 MB`, else `413`), target dimensions (`32..2048`), and `output_format` (`png`, `jpeg`, `webp`).
2. **Stateless Ingestion:** The API uploads the raw file to RustFS (`raw/<job_id>.<ext>`), inserts a `QUEUED` document into MongoDB (`_id = job_id`), pushes an `ImageJobMessage` v1.0 JSON message onto `pixelmesh:jobs`, and immediately returns `202 Accepted` with `job_id`, `status_url`, and `served_by`.
3. **Asynchronous Processing:** The worker atomically moves a message from `pixelmesh:jobs` to `pixelmesh:processing` via `BLMOVE`. It queries MongoDB to enforce idempotency (skipping and acknowledging jobs already in terminal `COMPLETED` or `FAILED` states), sets `PROCESSING`, downloads the source image from RustFS, resizes it with Pillow (converting incompatible color modes such as `RGBA`/`CMYK` to `RGB` for JPEG), uploads `thumbnails/<job_id>.<ext>`, and updates MongoDB to `COMPLETED`.
4. **Serverless Notification & Safe Ack:** The worker sends a `NotificationEvent` v1.0 payload to `http://function:8080/invoke` (`5s` timeout), persists `notification_sent` and `notification_id` in MongoDB, and **only after durable S3 and MongoDB writes succeed** deletes the message from `pixelmesh:processing` (`LREM`).
5. **Status & Thumbnail Retrieval:** Any API instance handles `GET /api/v1/jobs/{job_id}` (MongoDB read) and `GET /api/v1/jobs/{job_id}/thumbnail` (streams binary object from RustFS, or returns `409 JOB_NOT_READY` / `409 JOB_FAILED` per `api/openapi.yaml`).

---

## 2. Architectural Decisions & Trade-offs

| Component | Chosen Technology | Justification | Trade-offs Considered |
| :--- | :--- | :--- | :--- |
| **Load Balancer** | Nginx `1.27-alpine` | Lightweight L7 reverse proxy supporting round-robin distribution between `api1` and `api2`, automatic failover (`proxy_next_upstream error timeout invalid_header http_502 http_504`), and `10m` upload body limit. | Intentionally omitted `http_503` from `proxy_next_upstream` so database-outage `503` responses return promptly instead of doubling latency across both API nodes. Single Nginx container is a local entry-point SPOF (replaced by managed ALB in cloud production). |
| **REST API** | 2× Stateless FastAPI (`api1`, `api2`) | Stateless design allows horizontal scaling behind Nginx without sticky sessions; strict input/UUID validation fulfills F9; every response exposes `served_by` and `X-Served-By` (F5). | Proxying binary uploads through FastAPI consumes API RAM for files up to 5 MB; at much larger file sizes, pre-signed S3 upload URLs would be more efficient. |
| **Message Queue** | Redis 7 (`--appendonly yes`) with `BLMOVE` + `processing` + `dlq` | Sub-second startup in Docker, atomic dequeue to an in-flight list (`pixelmesh:processing`), crash recovery on worker restart (`recover_inflight_messages()`), bounded retries (`max_attempts = 3`), and dead-letter queue (`pixelmesh:dlq`). | Simpler and lighter than RabbitMQ/Kafka/SQS, but lacks native per-message visibility timeouts (compensated by startup recovery and worker idempotency). |
| **State Store** | 3-node MongoDB `7.0` Replica Set (`rs0`) | Natural fit for semi-structured job metadata; automatic majority-quorum failover (`mongo1` priority `2`, `mongo2`/`mongo3` priority `1`); clearly demonstrates CP behavior under CAP. | Higher memory overhead across 3 containers and brief write unavailability during ungraceful primary elections compared to a single-node database. |
| **Object Storage** | RustFS (S3-compatible) + `boto3` | Keeps large binary images out of MongoDB and keeps API/worker containers completely stateless; standard S3 API enables drop-in migration to AWS S3. | Single RustFS container in local Docker Compose is not replicated (production would use multi-AZ S3 or replicated object storage). |
| **Serverless Function** | Local AWS Lambda emulation (`lambda_handler(event, context)` + HTTP runner) | Decouples notification formatting/delivery from core image resizing; adheres to AWS Lambda handler signature; non-blocking failure policy keeps completed thumbnails downloadable even if notification delivery times out. | Local HTTP container avoids AWS Learner Lab session/IAM fragility during live defense, so cloud cold-start latency is analyzed conceptually rather than measured on AWS. |

---

## 3. Consistency Model, CAP Theorem & Failure Analysis

### Consistency Choice
- **MongoDB Replica Set (`rs0`) — CP (Consistency + Partition Tolerance):** All writes target the single elected `PRIMARY` node and replicate asynchronously via the oplog to `SECONDARY` nodes. Using default `readPreference=primary`, reads and writes across `api1`, `api2`, and `worker` observe **strong (read-your-writes) consistency**. During a network partition or node failure, only a partition holding a strict majority (**2 of 3 nodes**) can elect or keep a `PRIMARY`; minority partitions reject writes rather than allowing split-brain divergence.
- **Asynchronous Job Pipeline — Eventual Consistency:** `POST /api/v1/jobs` decouples ingestion (`202 Accepted`, `QUEUED`) from image resizing. The thumbnail becomes consistent and downloadable once the worker completes execution (`46 ms` observed in live E2E testing).
- **At-Least-Once Delivery + Idempotency:** Removing messages from `pixelmesh:processing` strictly after S3 upload and MongoDB persistence guarantees no job is lost on worker crash. Re-delivered messages are safely skipped because the worker checks `status in {"COMPLETED", "FAILED"}` before processing.

### Failure Experiment Results

#### Experiment 1 — API Instance Outage (`logs/failure_api.log`, 2026-12-14)
- **Baseline (`api1` + `api2` healthy):** `6` `GET /health` requests split evenly (`api1=3`, `api2=3`, `errors=0`).
- **Outage (`docker compose stop api2`):** Nginx encountered `proxy_connect_timeout 3s` once (visible between `11:48:32Z` and `11:48:35Z`), transparently retried the request on `api1` via `proxy_next_upstream`, and marked `api2` down (`max_fails=2 fail_timeout=5s`). All **`6/6` probes were served by `api1` with `0` client errors**, and a full E2E job (`2421adf5-f8a6-4571-bd6c-6d81315e507e`) completed (`status=COMPLETED`, `269` bytes, `notification_sent=True`).
- **Recovery (`docker compose start api2`):** Nginx automatically restored `api1=3`, `api2=3`, `errors=0`.

#### Experiment 2 — MongoDB Primary Outage (`logs/failure_db.log`, 2026-12-14)
- **Baseline:** `rs0` healthy (`mongo1=PRIMARY`, `mongo2=SECONDARY`, `mongo3=SECONDARY`); baseline job `809c86c0-4fe2-4a77-8403-f892713e35d1` reached `COMPLETED` with `notification_sent: True`.
- **Outage (`docker compose stop mongo1`):** Because `docker compose stop` sends a graceful `SIGTERM`, `mongo1` stepped down cleanly and the surviving **2/3 majority quorum** (`mongo2`, `mongo3`) elected `mongo2=PRIMARY` within ~1–2 seconds. Because PyMongo's `MONGO_SERVER_SELECTION_TIMEOUT_MS=5000` exceeded the election duration, all `10/10` write probes (`POST /api/v1/jobs`) succeeded with `HTTP 202` (`0` `503` errors) and processed to `COMPLETED` (e.g., `5fd2fb29-d204-41a7-b0a4-89a11c93ed70`).
- **CAP Behavior Under Hard Crash or Majority Loss:** If the primary terminates abruptly (`docker compose kill mongo1`) and election exceeds `5000 ms`, or if 2 of 3 nodes become unavailable (quorum lost), MongoDB refuses all writes to preserve consistency. Both API instances catch `PyMongoError` and return `HTTP 503 SERVICE_UNAVAILABLE` (verified in `tests/test_api.py::test_create_job_returns_503_when_dependency_unavailable`), while the worker retries transient DB failures up to 3 attempts before routing to `pixelmesh:dlq`.
- **Recovery (`docker compose start mongo1`):** `mongo1` rejoined the replica set, synchronized the failover writes from `mongo2`, reclaimed `PRIMARY` via `priority: 2`, and served all failover jobs (`COMPLETED`) with zero data loss.

---

## 4. Mapping of Mandatory Requirements (F1–F10)

| Req | Requirement Summary | PixelMesh Implementation |
| :--- | :--- | :--- |
| **F1** | REST OpenAPI contract & queue message contract agreed before dependent code | `api/openapi.yaml` (PR #1, approved by Adel) & `api/messages.md` (PR #2, approved by Stanislav) merged prior to implementation. |
| **F2** | Async message queue + separate worker; `POST` returns `202` + `job_id` | `POST /api/v1/jobs` enqueues `ImageJobMessage` into Redis `pixelmesh:jobs` and returns `202 Accepted` + UUIDv4 `job_id`; `services/worker/` processes jobs asynchronously. |
| **F3** | Single-command local stack startup | `docker compose up --build -d` launches all 10 runtime containers + 2 init containers (`mongo-init`, `bucket-init`) with healthchecks and `depends_on` readiness gates. |
| **F4** | External replicated state + object storage; stateless services | 3-node MongoDB `7.0` Replica Set (`rs0`) + RustFS S3 bucket (`pixelmesh-images`); `api1`, `api2`, and `worker` keep no local persistent state. |
| **F5** | At least 2 API instances behind Nginx with `served_by` | `nginx/nginx.conf` balances across `api1` and `api2`; every response returns `served_by` (JSON) and `X-Served-By` (HTTP header). |
| **F6** | Failure demonstrations (API instance stop & DB primary stop) with CAP explanation | Executed and logged in `logs/failure_api.log` (PR #5) and `logs/failure_db.log` (PR #6); CAP behavior analyzed in Section 3. |
| **F7** | Serverless function integrated into shared scenario | `functions/lambda_function.py` + `functions/local_runner.py` invoked via `POST /invoke` on `JOB_COMPLETED` and `JOB_FAILED`. |
| **F8** | GitHub Actions CI: >= 8 tests on every push, packaging only after green tests | `.github/workflows/ci.yml` executes **19 automated tests** (9 API, 4 worker, 4 function, 2 E2E contract integration) and gates `package` via `needs: test`. |
| **F9** | Security: no secrets in repo, input & ID validation | `.env` ignored in Git, `.env.example` only; magic-byte image checks, `5 MB` limit (`413`), dimension/enum bounds, filename sanitization, strict UUIDv4 validation (`400`). |
| **F10** | Full Markdown documentation & defense presentation | `README.md`, `docs/architecture.md`, `docs/tasks.md`, `docs/integration_log.md`, `docs/presentation.pdf`. |

---

## 5. System Limitations & 100× Scaling Plan

### Current Limitations
1. **Single-node auxiliary services:** Nginx, Redis, and RustFS run as single containers in local Compose (outside the replicated MongoDB and multi-instance API tiers).
2. **API-proxied image uploads:** Receiving raw image bytes through FastAPI limits peak upload throughput and increases API memory pressure.
3. **Single worker replica & no visibility timeout:** Only one `worker` container consumes from Redis. Running multiple workers concurrently requires atomic claim transitions so two workers never process the same job simultaneously.
4. **No authentication, rate limiting, or telemetry:** Public endpoints currently lack JWT/API-key authentication, per-client upload quotas, and Prometheus/OpenTelemetry metrics.

### Scaling Plan for 100× Load
1. **Direct-to-S3 Pre-Signed Uploads:** Replace multipart upload through FastAPI with pre-signed S3 `PUT` URLs (`POST /api/v1/jobs` creates a job and returns a short-lived upload URL; S3 `ObjectCreated` event triggers the queue directly), removing >95% of binary bandwidth from the API tier.
2. **Horizontal Worker Autoscaling + Atomic Claiming:** Autoscale `services/worker` pods based on queue depth (Kubernetes HPA / KEDA or AWS ECS) and use atomic MongoDB state transitions (`findOneAndUpdate({_id: job_id, status: "QUEUED"}, {$set: {status: "PROCESSING"}})`) to eliminate duplicate work across concurrent workers.
3. **Managed Multi-AZ Queue, Storage & Database:** Migrate Redis lists to **AWS SQS** (native visibility timeouts, built-in DLQ, multi-AZ durability), RustFS to **Amazon S3 + CloudFront CDN** (edge caching of thumbnails), and local MongoDB RS to **MongoDB Atlas / Sharded Cluster** (sharded by `job_id`, with secondary reads for high-volume status polling).
4. **Edge Security & Observability:** Deploy API instances behind a managed **ALB / API Gateway** with JWT authentication, per-user rate limiting, centralized JSON logging, distributed tracing, and alerting on queue lag and DLQ depth.