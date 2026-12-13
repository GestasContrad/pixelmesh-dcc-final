import os
from dataclasses import dataclass


@dataclass(frozen=True)
class WorkerSettings:
    log_level: str = os.getenv("LOG_LEVEL", "INFO")

    mongo_uri: str = os.getenv(
        "MONGO_URI",
        "mongodb://mongo1:27017,mongo2:27017,mongo3:27017/pixelmesh?replicaSet=rs0",
    )
    mongo_db: str = os.getenv("MONGO_DB", "pixelmesh")
    mongo_timeout_ms: int = int(os.getenv("MONGO_SERVER_SELECTION_TIMEOUT_MS", "5000"))

    redis_host: str = os.getenv("REDIS_HOST", "redis")
    redis_port: int = int(os.getenv("REDIS_PORT", "6379"))
    redis_jobs_queue: str = os.getenv("REDIS_JOBS_QUEUE", "pixelmesh:jobs")
    redis_processing_queue: str = os.getenv(
        "REDIS_PROCESSING_QUEUE", "pixelmesh:processing"
    )
    redis_dlq: str = os.getenv("REDIS_DLQ", "pixelmesh:dlq")

    s3_endpoint_url: str = os.getenv("S3_ENDPOINT_URL", "http://rustfs:9000")
    s3_access_key: str = os.getenv("S3_ACCESS_KEY", "pixelmesh_access")
    s3_secret_key: str = os.getenv("S3_SECRET_KEY", "pixelmesh_secret")
    s3_bucket: str = os.getenv("S3_BUCKET", "pixelmesh-images")
    s3_region: str = os.getenv("S3_REGION", "us-east-1")

    function_url: str = os.getenv("FUNCTION_URL", "http://function:8080/invoke")
    function_timeout_sec: int = int(os.getenv("FUNCTION_TIMEOUT_SEC", "5"))
    max_retries: int = 3