from decimal import Decimal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = (
        "postgresql+psycopg://exchange:YOUR_PASSWORD@localhost:5432/exchange"
    )
    redis_url: str = "redis://localhost:6379/0"
    app_env: str = "local"
    rabbitmq_host: str = "localhost"
    rabbitmq_port: int = 5672
    rabbitmq_user: str = "exchange"
    rabbitmq_password: str = "exchange"

    # The in-memory matching book is single-writer. The lease refuses to start a
    # second API instance against the same database.
    enforce_single_writer: bool = True

    outbox_batch_size: int = 50
    outbox_max_attempts: int = 10
    outbox_poll_seconds: float = 1.0

    # Authentication. Replace the secret outside local development.
    jwt_secret: str = "change-me-in-production-use-32-bytes"
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "mini-exchange"
    jwt_audience: str = "mini-exchange-api"
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    allow_demo_identity: bool = False

    # Admission control. The Redis backend is shared by all API instances; the
    # memory backend is a per-process fallback when Redis is unavailable.
    rate_limit_enabled: bool = True
    rate_limit_backend: str = "auto"
    rate_limit_prefix: str = "ratelimit"
    order_rate_per_second: float = 10.0
    order_rate_burst: int = 20
    read_rate_per_second: float = 100.0
    read_rate_burst: int = 200
    auth_rate_per_minute: float = 10.0
    auth_rate_burst: int = 10
    max_deposit_amount: Decimal = Decimal(1000000000)

    # Observability.
    log_level: str = "INFO"
    log_json: bool = False
    log_format: str = (
        "%(asctime)s | %(levelname)-8s | %(name)s | "
        "request_id=%(request_id)s | %(message)s"
    )
    metrics_enabled: bool = True
    worker_metrics_port: int = 9101

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
