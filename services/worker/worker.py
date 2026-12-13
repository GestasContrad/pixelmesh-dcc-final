import time
from typing import Any

import boto3
import redis
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from services.worker.config import WorkerSettings
from services.worker.processor import (
    ImageJobProcessor,
    PermanentProcessingError,
    TransientProcessingError,
)


class WorkerRepository:
    def __init__(self, settings: WorkerSettings) -> None:
        self.settings = settings
        self._mongo = MongoClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=settings.mongo_timeout_ms,
            connectTimeoutMS=3000,
            socketTimeoutMS=5000,
        )
        self._jobs = self._mongo[settings.mongo_db]["jobs"]
        self._redis = redis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            socket_connect_timeout=3,
            socket_timeout=10,
            decode_responses=True,
        )
        self._s3 = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name=settings.s3_region,
            config=Config(
                connect_timeout=3,
                read_timeout=10,
                retries={"max_attempts": 1},
                s3={"addressing_style": "path"},
            ),
        )

    def recover_inflight_messages(self) -> int:
        """Moves any unacknowledged messages left in processing queue back to jobs on startup."""
        recovered = 0
        while True:
            item = self._redis.lmove(
                self.settings.redis_processing_queue,
                self.settings.redis_jobs_queue,
                "RIGHT",
                "LEFT",
            )
            if item is None:
                break
            recovered += 1
        return recovered

    def pop_next_message(self, timeout: int = 3) -> str | None:
        return self._redis.blmove(
            self.settings.redis_jobs_queue,
            self.settings.redis_processing_queue,
            timeout,
            "RIGHT",
            "LEFT",
        )

    def ack_processing(self, raw_message: str) -> None:
        self._redis.lrem(self.settings.redis_processing_queue, 1, raw_message)

    def requeue_job(self, raw_message: str) -> None:
        self._redis.lpush(self.settings.redis_jobs_queue, raw_message)

    def push_dlq(self, raw_message: str, reason: str) -> None:
        print(f"[Worker][DLQ] Moving message to DLQ ({reason})", flush=True)
        self._redis.lpush(self.settings.redis_dlq, raw_message)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        try:
            return self._jobs.find_one({"_id": job_id}, {"_id": 0})
        except PyMongoError as exc:
            raise TransientProcessingError(f"MongoDB read error: {exc}") from exc

    def update_job(self, job_id: str, fields: dict[str, Any]) -> None:
        try:
            self._jobs.update_one({"_id": job_id}, {"$set": fields})
        except PyMongoError as exc:
            raise TransientProcessingError(f"MongoDB write error: {exc}") from exc

    def download_object(self, key: str) -> bytes:
        try:
            resp = self._s3.get_object(Bucket=self.settings.s3_bucket, Key=key)
            return resp["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise PermanentProcessingError(f"Source object {key} not found") from exc
            raise TransientProcessingError(f"S3 read error: {exc}") from exc
        except BotoCoreError as exc:
            raise TransientProcessingError(f"S3 read error: {exc}") from exc

    def upload_object(self, key: str, data: bytes, content_type: str) -> None:
        try:
            self._s3.put_object(
                Bucket=self.settings.s3_bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
        except (ClientError, BotoCoreError) as exc:
            raise TransientProcessingError(f"S3 write error: {exc}") from exc


def run_worker() -> None:
    settings = WorkerSettings()
    repo = WorkerRepository(settings)
    processor = ImageJobProcessor(
        repo=repo,
        function_url=settings.function_url,
        function_timeout_sec=settings.function_timeout_sec,
        max_retries=settings.max_retries,
    )

    print("[Worker] Starting PixelMesh image worker...", flush=True)
    while True:
        try:
            recovered = repo.recover_inflight_messages()
            if recovered:
                print(f"[Worker] Recovered {recovered} in-flight message(s).", flush=True)
            break
        except RedisError as exc:
            print(f"[Worker] Waiting for Redis ({exc})...", flush=True)
            time.sleep(2)

    while True:
        try:
            raw_msg = repo.pop_next_message(timeout=3)
            if raw_msg is None:
                continue
            outcome = processor.handle_raw_message(raw_msg)
            print(f"[Worker] Processed message -> {outcome}", flush=True)
            if outcome == "retried":
                time.sleep(2)
        except RedisError as exc:
            print(f"[Worker] Redis connection error ({exc}), retrying in 2s...", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    run_worker()
