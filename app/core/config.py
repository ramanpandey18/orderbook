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

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
