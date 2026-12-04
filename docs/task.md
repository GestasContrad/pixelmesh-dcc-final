# PixelMesh — Roles, Tasks & Coordination Log

## Team Roles
- **Stanislav Gaponenko (Member A):** REST API, input validation, `api/openapi.yaml`, Redis queue setup, Nginx load balancer (2+ API instances), CI/CD workflow, API failure experiment, API & contract tests.
- **Adel Abdrakhmanova(Member B):** Image processing worker, idempotency & retry handling, `api/messages.md`, 3-node MongoDB Replica Set, S3-compatible object storage (RustFS), local serverless notification function, MongoDB primary failure experiment, worker & function tests.

## Task Board

| ID | Priority | Task | Owner | Dependencies | Expected Result | Due | Status | Link |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T-01 | High | Repo setup, roles, `docs/tasks.md`, and REST contract `api/openapi.yaml` v1.0 | Stanislav | — | Protected `main`, clear roles, full OpenAPI spec with errors & timeouts merged via PR | 2026-12-04 | in progress | PR #1 |
| T-02 | High | Queue & Lambda message contract `api/messages.md` v1.0 | Adel | T-01 | JSON schemas, field types, retry/timeout rules, version 1.0 merged via PR | 2026-12-04 | todo | PR #2 |
| T-03 | High | API skeleton (`POST /jobs`, `GET /jobs/{id}`, `/health`), Redis, Nginx, base `docker-compose.yml` | Stanislav | T-01, T-02 | 2 API instances behind Nginx returning `served_by` and `202 Accepted`; healthchecks green | 2026-12-08 | todo | — |
| T-04 | High | Worker skeleton, 3-node MongoDB RS, RustFS S3 storage, and serverless function stub in Compose | Adel | T-01, T-02 | `docker compose up` initializes RS and S3 bucket; worker reads queue and calls function stub | 2026-12-08 | todo | — |
| T-05 | High | GitHub Actions CI pipeline + initial API unit tests (4+ tests) | Stanislav | T-03 | `.github/workflows/ci.yml` runs pytest on every push/PR; green build | 2026-12-08 | todo | — |
| T-06 | High | Initial worker & serverless function unit tests (4+ tests) | Adel | T-04 | Unit tests for worker processing & function validation running in CI | 2026-12-08 | todo | — |
| T-07 | High | Full API implementation: validation, S3 upload, MongoDB status read, thumbnail streaming, `503` handling | Stanislav | T-03 | End-to-end API flow compliant with `openapi.yaml`; strict input/UUID validation (F9) | 2026-12-12 | todo | — |
| T-08 | High | Full worker (Pillow resize, idempotency, ack-after-save) + full serverless notification function | Adel | T-04 | End-to-end async processing works; notification recorded; duplicate messages handled safely | 2026-12-12 | todo | — |
| T-09 | Medium | Joint integration verification & `docs/integration_log.md` updates | Stanislav & Adel | T-07, T-08 | Complete flow works via Nginx; integration issues and fixes documented | 2026-12-12 | todo | — |
| T-10 | High | Failure Experiment 1 (stop `api2`), CI packaging gate (`needs: test`), negative API & contract tests | Stanislav | T-07, T-09 | `logs/failure_api.log`, ≥10 total CI tests, packaging runs only after green tests | 2026-12-14 | todo | — |
| T-11 | High | Failure Experiment 2 (stop MongoDB primary), CAP analysis, negative/idempotency worker & function tests | Adel | T-08, T-09 | `logs/failure_db.log` with election timeline, idempotency & error tests green in CI | 2026-12-14 | todo | — |
| T-12 | Medium | Final documentation (`README.md`, `docs/architecture.md`), `docs/presentation.pdf`, clean-clone test | Stanislav & Adel | T-10, T-11 | Complete docs, 6–8 slide deck, verified clean start <10 min, tag `v1.0-final` | 2026-12-16 | todo | — |

## Weekly Sync & Communication Notes
- **2026-12-01 (Kickoff Sync - Stanislav, Adel):** Selected Topic T1 (PixelMesh), agreed on English for repository/documentation, confirmed local Docker stack (Nginx, 2x FastAPI, Redis, 3-node MongoDB RS, RustFS S3, Pillow Worker, Local Lambda Runner), and split ownership into Member A and Member B. Next milestone: merge PR #1 and PR #2 by December 4.