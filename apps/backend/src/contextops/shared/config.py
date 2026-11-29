from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict

Host = Annotated[
    str,
    StringConstraints(pattern=r"^[a-zA-Z0-9.:][a-zA-Z0-9.:-]{0,252}$"),
]
PostgresIdentifier = Annotated[
    str,
    StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_-]{0,62}$"),
]
Port = Annotated[int, Field(ge=1, le=65535)]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    environment: Literal["local", "test", "production"] = Field(
        default="local", validation_alias="CONTEXTOPS_ENV"
    )
    log_level: LogLevel = "INFO"
    postgres_host: Host = "127.0.0.1"
    postgres_port: Port = 5433
    postgres_db: PostgresIdentifier = "contextops"
    postgres_user: Literal["contextops_app"] = "contextops_app"
    postgres_password: SecretStr | None = Field(
        default=None, repr=False, validation_alias="CONTEXTOPS_APP_PASSWORD"
    )
    postgres_pool_size: Annotated[int, Field(ge=1, le=50)] = 5
    postgres_max_overflow: Annotated[int, Field(ge=0, le=50)] = 5
    postgres_pool_timeout_seconds: Annotated[int, Field(ge=1, le=60)] = 5
    postgres_statement_timeout_ms: Annotated[int, Field(ge=100, le=120_000)] = 15_000
    valkey_host: Host | None = None
    valkey_port: Port = 6379
    readiness_timeout_seconds: Annotated[float, Field(ge=0.05, le=5)] = 1.0
