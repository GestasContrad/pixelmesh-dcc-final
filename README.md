# PixelMesh — Distributed Image Processing Service

**Course:** Distributed & Cloud Computing (DCC 4441), 4th Year, Fall Semester 2026–2027  
**Topic:** T1 — Distributed Image Processing Service  
**Cloud Variant:** Local Docker Cloud Stack (containerized local equivalents of AWS SQS, S3, MongoDB cluster, and Lambda; no AWS Learner Lab account required)

---

## 1. Purpose & Overview

**PixelMesh** is a distributed, asynchronous image thumbnail processing service. Clients upload images through an **Nginx** load balancer to two stateless **FastAPI** API instances (`api1`, `api2`). Each API instance validates the uploaded file and parameters, stores the original image in **S3-compatible object storage (RustFS)**, persists job state in a **3-node MongoDB Replica Set (`rs0`)**, pushes a job message onto a **Redis** queue, and immediately responds with `202 Accepted`, a `job_id`, and `served_by`.

A separate **Image Worker** consumes messages atomically (`BLMOVE`), enforces `job_id`-based idempotency, resizes the image with **Pillow**, uploads the thumbnail to object storage, updates MongoDB, triggers a **local AWS Lambda-compatible serverless function** for notifications, and removes the message from the in-flight queue (`LREM`) only after durable storage succeeds.

---

## 2. Team & Roles

| Member | GitHub | Role & Owned Components |
| :--- | :--- | :--- |
| **Stanislav Gaponenko** (Member A) | `@GestasContrad` | REST API (`services/api/`), OpenAPI contract (`api/openapi.yaml`), Redis queue setup, Nginx load balancer (`nginx/nginx.conf`), GitHub Actions CI/CD (`.github/workflows/ci.yml`), API & contract integration tests (`tests/test_api.py`, `tests/test_integration_contract.py`), Failure Experiment 1 (`logs/failure_api.log`) |
| **Adel Abdrakhmanova** (Member B) | `@dellya4` | Background Image Worker (`services/worker/`), Queue & Serverless event contract (`api/messages.md`), 3-node MongoDB Replica Set & RustFS S3 storage (`docker-compose.yml`), Local serverless notification function (`functions/`), Worker & function tests (`tests/test_worker.py`, `tests/test_function.py`), Failure Experiment 2 (`logs/failure_db.log`) |

---

## 3. Dependencies & Prerequisites

- **Docker Engine** and **Docker Compose v2** (`docker compose version`)
- **curl** for manual verification (on Windows PowerShell, use `curl.exe`)
- **Python 3.12+** *(optional — only required to run `pytest` locally outside Docker)*

No secrets or cloud credentials are stored in the repository. All configuration is passed through environment variables via `.env` (copied from `.env.example` and excluded in `.gitignore`).

---

## 4. Start & Stop Commands

### Start the Full Stack (One Command)

Linux / macOS:
```bash
cp .env.example .env
docker compose up --build -d
```

Windows PowerShell:
```powershell
copy .env.example .env
docker compose up --build -d
```

Wait ~20–30 seconds for the one-shot initialization containers (`mongo-init` and `bucket-init`) to complete and verify that all runtime services are `healthy`:
```bash
docker compose ps
```

### Stop the Stack

Stop containers (preserve volumes):
```bash
docker compose down
```

Stop containers and remove all volumes (clean reset):
```bash
docker compose down -v
```

---

## 5. Step-by-Step Verification Scenario

### Step 1 — Check Health & Load Balancing (`served_by`)
Send two consecutive requests to `GET /health` through Nginx (`http://localhost:8080`):
```bash
curl -s http://localhost:8080/health
curl -s http://localhost:8080/health
```
**Expected result:** HTTP `200`, `"status": "ok"`, all dependencies (`mongodb`, `redis`, `object_storage`) report `"up"`, and `served_by` alternates between `api1` and `api2`.

### Step 2 — Submit an Image Processing Job (`202 Accepted`)
Using any JPEG, PNG, or WEBP image (`sample.png`, <= 5 MB):
```bash
curl -i -X POST http://localhost:8080/api/v1/jobs \
  -F "file=@sample.png" \
  -F "width=128" \
  -F "height=128" \
  -F "output_format=jpeg"
```
**Expected result:** HTTP `202 Accepted` containing `job_id` (UUIDv4), `"status": "QUEUED"`, `served_by`, and `status_url`.

### Step 3 — Check Job Status & Serverless Notification
Replace `<JOB_ID>` with the UUID from Step 2:
```bash
curl -s http://localhost:8080/api/v1/jobs/<JOB_ID>
```
**Expected result:** HTTP `200` with `"status": "COMPLETED"`, `"notification_sent": true`, `"notification_id": "notif-..."`, `"thumbnail_key"`, and `"thumbnail_url"`.

### Step 4 — Download the Generated Thumbnail & Inspect Logs
```bash
curl -sS -D - http://localhost:8080/api/v1/jobs/<JOB_ID>/thumbnail --output thumb.jpg
docker compose logs --tail=20 worker function
```
**Expected result:** HTTP `200` (`Content-Type: image/jpeg`, header `X-Served-By: api1` or `api2`), a valid resized `thumb.jpg` file, and `[Worker]` + `[ServerlessNotification]` log entries confirming processing and notification delivery.

### Step 5 — Run Automated Test Suite Locally (19 Tests)
Linux / macOS:
```bash
pip install -r requirements-dev.txt -r services/worker/requirements.txt
PYTHONPATH=. pytest -v
```

Windows PowerShell:
```powershell
pip install -r requirements-dev.txt -r services/worker/requirements.txt
$env:PYTHONPATH="."
pytest -v
```
**Expected result:** `19 passed` (`9` API tests, `4` worker tests, `4` serverless function tests, `2` end-to-end contract integration tests).

---

## 6. Failure Scenarios Summary

Both mandatory failure experiments are reproducible live and archived under `logs/`:

1. **API Instance Failure (`logs/failure_api.log`):** Stopping `pixelmesh-api2` (`docker compose stop api2`) causes Nginx to fail over seamlessly to `pixelmesh-api1` (`6/6` health checks served by `api1`, `0` errors, E2E job `COMPLETED`). Restarting `api2` restores `50/50` balancing.
2. **MongoDB Primary Failure (`logs/failure_db.log`):** Stopping `pixelmesh-mongo1` (`docker compose stop mongo1`) triggers automatic quorum election (`2/3` nodes) promoting `mongo2` to `PRIMARY`. Writes continue with zero data loss, and restarting `mongo1` restores it as `PRIMARY` (`priority: 2`) with full oplog replication.

---

## 7. Repository Structure & Documentation

- `api/openapi.yaml` — REST API contract (v1.0.0)
- `api/messages.md` — Redis queue & serverless notification event contract (v1.0)
- `docs/architecture.md` — Component diagram, data flows, decisions, CAP analysis, F1–F10 mapping, scaling plan
- `docs/tasks.md` — Team roles, prioritized task board, and weekly sync log
- `docs/integration_log.md` — Joint integration issues, fixes, and verification records
- `docs/presentation.pdf` — Defense slide deck (6–8 slides, 5-minute talk)
- `services/api/` — Stateless FastAPI REST service + Dockerfile
- `services/worker/` — Asynchronous Pillow image worker + Dockerfile
- `functions/` — Local AWS Lambda-compatible notification function + HTTP runner + Dockerfile
- `nginx/nginx.conf` — Load balancer & upstream failover configuration
- `tests/` — 19 automated unit and contract integration tests
- `logs/` — Recorded logs of both failure experiments
- `.github/workflows/ci.yml` — Automated CI pipeline (`test` → `package` via `needs: test`)

---

## 8. External Components & AI Assistance Disclosure

- **External Open-Source Components:** Nginx (`1.27-alpine`), FastAPI, Uvicorn, Pillow, PyMongo, Redis (`7-alpine`), MongoDB (`7.0`), RustFS (`rustfs/rustfs`), AWS CLI (`2.22.0`), Boto3, HTTPX, and Pytest.
- **AI Assistance Disclosure:** AI assistants (Gemini) were used during project planning, contract and documentation drafting, debugging support, PowerShell experiment scripting, and test-case brainstorming. Every team member reviewed, tested, verified, and can explain all code, configuration, and architectural decisions in their respective components.