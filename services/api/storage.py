import json
from typing import Any

import boto3
import redis
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pymongo import DESCENDING, MongoClient
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from services.api.config import Settings


class DependencyUnavailableError(Exception):
    """Raised when MongoDB, Redis, or S3 object storage cannot complete an operation."""


class ObjectNotFoundError(Exception):
    """Raised when an expected object does not exist in S3 storage."""


class PixelMeshStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._mongo_client = MongoClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=settings.mongo_timeout_ms,
            connectTimeoutMS=3000,
            socketTimeoutMS=5000,
        )
        self._jobs = self._mongo_client[settings.mongo_db]["jobs"]
        self._redis = redis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            socket_connect_timeout=3,
            socket_timeout=3,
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

    def check_dependencies(self) -> dict[str, str]:
        status = {"mongodb": "down", "redis": "down", "object_storage": "down"}

        try:
            self._mongo_client.admin.command("ping")
            status["mongodb"] = "up"
        except PyMongoError:
            pass

        try:
            if self._redis.ping():
                status["redis"] = "up"
        except RedisError:
            pass

        try:
            self._s3.head_bucket(Bucket=self.settings.s3_bucket)
            status["object_storage"] = "up"
        except (ClientError, BotoCoreError):
            pass

        return status

    def upload_object(self, key: str, data: bytes, content_type: str) -> None:
        try:
            self._s3.put_object(
                Bucket=self.settings.s3_bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
        except (ClientError, BotoCoreError) as exc:
            raise DependencyUnavailableError(f"Object storage write failed: {exc}") from exc

    def download_object(self, key: str) -> bytes:
        try:
            resp = self._s3.get_object(Bucket=self.settings.s3_bucket, Key=key)
            return resp["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise ObjectNotFoundError(f"Object {key} not found") from exc
            raise DependencyUnavailableError(f"Object storage read failed: {exc}") from exc
        except BotoCoreError as exc:
            raise DependencyUnavailableError(f"Object storage read failed: {exc}") from exc

    def create_job(self, job_doc: dict[str, Any]) -> None:
        try:
            doc = dict(job_doc)
            doc["_id"] = doc["job_id"]
            self._jobs.insert_one(doc)
        except PyMongoError as exc:
            raise DependencyUnavailableError(f"MongoDB write failed: {exc}") from exc

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        try:
            doc = self._jobs.find_one({"_id": job_id}, {"_id": 0})
            return doc
        except PyMongoError as exc:
            raise DependencyUnavailableError(f"MongoDB read failed: {exc}") from exc

    def list_jobs(self, limit: int) -> list[dict[str, Any]]:
        try:
            cursor = self._jobs.find({}, {"_id": 0}).sort("created_at", DESCENDING).limit(limit)
            return list(cursor)
        except PyMongoError as exc:
            raise DependencyUnavailableError(f"MongoDB read failed: {exc}") from exc

    def enqueue_job(self, message: dict[str, Any]) -> None:
        try:
            payload = json.dumps(message, ensure_ascii=False)
            self._redis.lpush(self.settings.redis_jobs_queue, payload)
        except RedisError as exc:
            raise DependencyUnavailableError(f"Redis enqueue failed: {exc}") from exc