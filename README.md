# PixelMesh — Distributed Image Processing Service

**Course:** Distributed & Cloud Computing (DCC 4441), Fall 2026–2027  
**Topic:** T1 — Distributed Image Processing Service  
**Deployment Variant:** Local Docker Cloud Stack (no AWS Learner Lab; equivalent containerized services)

## Overview
PixelMesh is a distributed, asynchronous image thumbnail processing service. Clients upload images through an Nginx load balancer to stateless REST API instances. The API validates the input, stores the original image in S3-compatible object storage, persists job state in a 3-node MongoDB replica set, publishes a message to a Redis queue, and immediately returns `202 Accepted`. A background worker consumes the job, generates a thumbnail, stores it in object storage, updates MongoDB, and invokes a local serverless notification function.

## Team & Roles
| Member                         | GitHub | Role & Owned Components |
|:-------------------------------| :--- | :--- |
| Stanislav Gaponenko (Member A) | `@GestasContrad` | REST API (`services/api`), OpenAPI contract (`api/openapi.yaml`), Redis queue config, Nginx load balancer (`nginx/`), CI pipeline (`.github/workflows/ci.yml`), API failure experiment & tests |
| Adel Abdrakhmanova (Member B)  | `@dellya4` | Background Worker (`services/worker`), Queue & Lambda message contract (`api/messages.md`), 3-node MongoDB Replica Set & S3 object storage (`docker-compose.yml`), Serverless notification function (`functions/`), DB primary failure experiment & tests |


## Architecture & Contracts
- REST API Contract: [`api/openapi.yaml`](api/openapi.yaml) (v1.0)
- Queue & Serverless Message Contract: [`api/messages.md`](api/messages.md) (v1.0)
- Task Board & Sync Notes: [`docs/tasks.md`](docs/tasks.md)
- Architecture & Trade-offs: [`docs/architecture.md`](docs/architecture.md) *(in progress)*
- Integration Log: [`docs/integration_log.md`](docs/integration_log.md) *(in progress)*

## Quick Start (Target — Stage 2+)
```bash
cp .env.example .env
docker compose up --build
```

## Stop and clean up
```bash
docker compose down -v
```

## AI Assistance Disclosure
AI assistants (Gemini) were used during planning, contract template drafting, debugging assistance, and test case brainstorming. Every team member reviews, understands, and can explain all code and configuration within their assigned components.