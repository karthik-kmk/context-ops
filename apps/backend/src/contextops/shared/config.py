from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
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


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    log_level: LogLevel = "INFO"
    postgres_host: Host = "127.0.0.1"
    postgres_port: Port = 5433
    postgres_db: PostgresIdentifier = "contextops"
    postgres_pool_size: Annotated[int, Field(ge=1, le=50)] = 5
    postgres_max_overflow: Annotated[int, Field(ge=0, le=50)] = 5
    postgres_pool_timeout_seconds: Annotated[int, Field(ge=1, le=60)] = 5
    postgres_statement_timeout_ms: Annotated[int, Field(ge=100, le=120_000)] = 15_000
    valkey_port: Port = 6379
    document_storage_root: Path | None = None

    @field_validator("document_storage_root")
    @classmethod
    def validate_document_storage_root(cls, root: Path | None) -> Path | None:
        if root is not None and (
            not root.is_absolute() or ".." in root.parts or root == Path(root.anchor)
        ):
            raise ValueError("Document storage root must be an absolute directory")
        return root


class Settings(ServiceSettings):
    mcp_discovery_token: SecretStr | None = Field(default=None, repr=False)
    mcp_signing_key_path: Path | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: SecretStr | None = None
    gmail_master_key: SecretStr | None = None
    gmail_redirect_uri: str | None = None

    @model_validator(mode="after")
    def validate_gmail(self) -> "Settings":
        from base64 import b64decode

        if not any(
            (
                self.gmail_client_id,
                self.gmail_client_secret,
                self.gmail_master_key,
                self.gmail_redirect_uri,
            )
        ):
            return self
        if not (
            self.gmail_client_id
            and self.gmail_client_id.strip()
            and self.gmail_client_secret
            and self.gmail_client_secret.get_secret_value().strip()
            and self.gmail_master_key
            and self.gmail_redirect_uri
            and self.auth_allowed_origins
        ):
            raise ValueError("Incomplete Gmail configuration")
        if (
            len(b64decode(self.gmail_master_key.get_secret_value(), validate=True))
            != 32
        ):
            raise ValueError("Invalid Gmail master key")
        for uri, path in (
            (self.gmail_redirect_uri, "/api/v1/integrations/gmail/callback"),
            (self.auth_allowed_origins[0], ""),
        ):
            parts = urlsplit(uri)
            local = self.environment == "local" and parts.hostname in (
                "localhost",
                "127.0.0.1",
            )
            if (
                not parts.hostname
                or parts.username is not None
                or parts.port == 0
                or parts.scheme not in (("http", "https") if local else ("https",))
                or uri != f"{parts.scheme}://{parts.netloc}{path}"
                or any(c.isspace() or c in "\\%*" for c in uri)
            ):
                raise ValueError("Invalid Gmail redirect configuration")
        return self

    environment: Literal["local", "test", "production"] = Field(
        default="local", validation_alias="CONTEXTOPS_ENV"
    )
    postgres_user: Literal["contextops_app"] = "contextops_app"
    postgres_password: SecretStr | None = Field(
        default=None, repr=False, validation_alias="CONTEXTOPS_APP_PASSWORD"
    )
    valkey_host: Host | None = None
    readiness_timeout_seconds: Annotated[float, Field(ge=0.05, le=5)] = 1.0

    auth_tenant_slug: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    auth_csrf_secret: SecretStr | None = Field(default=None, repr=False)
    auth_allowed_origins: list[str] = Field(default_factory=list)
    auth_allow_insecure_cookie: bool = False
    retrieval_enabled: bool = False
    retrieval_bge_models_root: Path | None = None
    retrieval_rerank_enabled: bool = False
    retrieval_minilm_models_root: Path | None = None
    retrieval_warmup_timeout_seconds: Annotated[float, Field(ge=1, le=120)] = 60.0

    @model_validator(mode="after")
    def validate_retrieval(self) -> "Settings":
        if self.retrieval_rerank_enabled and not self.retrieval_enabled:
            raise ValueError("Reranking requires retrieval to be enabled")
        if self.retrieval_enabled:
            if (
                self.postgres_password is None
                or self.auth_tenant_slug is None
                or self.valkey_host is None
            ):
                raise ValueError(
                    "Retrieval requires PostgreSQL, authentication and Valkey"
                )
            roots = [self.retrieval_bge_models_root]
            if self.retrieval_rerank_enabled:
                roots.append(self.retrieval_minilm_models_root)
            if any(root is None or not root.is_absolute() for root in roots):
                raise ValueError("Retrieval model directories must be absolute")
        return self

    @model_validator(mode="after")
    def validate_auth(self) -> "Settings":
        if self.auth_allow_insecure_cookie and self.environment != "local":
            raise ValueError(
                "Insecure authentication cookies require the local environment"
            )
        if (
            self.auth_csrf_secret is not None
            and len(self.auth_csrf_secret.get_secret_value().encode()) < 32
        ):
            raise ValueError(
                "Authentication CSRF secret must contain at least 32 bytes"
            )
        if (self.auth_tenant_slug is None) != (self.auth_csrf_secret is None):
            raise ValueError(
                "Configure both authentication tenant slug and CSRF secret"
            )
        for origin in self.auth_allowed_origins:
            parts = urlsplit(origin)
            if (
                parts.scheme not in ("http", "https")
                or not parts.hostname
                or parts.username is not None
                or origin != f"{parts.scheme}://{parts.netloc}"
                or "*" in origin
                or any(char.isspace() for char in origin)
            ):
                raise ValueError(
                    "Authentication origins must be explicit HTTP(S) origins"
                )
        return self


class WorkerSettings(ServiceSettings):
    ingestion_enabled: bool = False
    ingestion_models_root: Path | None = None
    postgres_user: Literal["contextops_worker"] = "contextops_worker"
    postgres_password: SecretStr = Field(
        repr=False, min_length=1, validation_alias="CONTEXTOPS_WORKER_PASSWORD"
    )
    postgres_pool_size: Annotated[int, Field(ge=1, le=50)] = 2
    postgres_max_overflow: Annotated[int, Field(ge=0, le=50)] = 1
    valkey_host: Host
    document_storage_root: Path


class InteractiveSettings(WorkerSettings):
    interactive_enabled: bool = False
    actions_enabled: bool = False
    checkpoint_password: SecretStr | None = Field(
        default=None, repr=False, validation_alias="CONTEXTOPS_CHECKPOINTER_PASSWORD"
    )
    mcp_discovery_token: SecretStr | None = None
    mcp_signing_key_path: Path | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: SecretStr | None = None
    gmail_master_key: SecretStr | None = None
    gmail_redirect_uri: str | None = None
    environment: Literal["local", "test", "production"] = Field(
        default="local", validation_alias="CONTEXTOPS_ENV"
    )
    retrieval_bge_models_root: Path | None = None
    retrieval_minilm_models_root: Path | None = None
    retrieval_rerank_enabled: bool = False
    retrieval_warmup_timeout_seconds: Annotated[float, Field(ge=1, le=120)] = 60


class DispatcherSettings(ServiceSettings):
    interactive_enabled: bool = False
    actions_enabled: bool = False
    ingestion_enabled: bool = False
    postgres_user: Literal["contextops_dispatcher"] = "contextops_dispatcher"
    postgres_password: SecretStr = Field(
        repr=False, min_length=1, validation_alias="CONTEXTOPS_DISPATCHER_PASSWORD"
    )
    postgres_pool_size: Annotated[int, Field(ge=1, le=50)] = 2
    postgres_max_overflow: Annotated[int, Field(ge=0, le=50)] = 1
    valkey_host: Host
