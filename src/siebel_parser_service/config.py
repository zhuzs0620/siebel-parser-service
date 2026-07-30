import hashlib
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_DIR / ".env"


def _source_fingerprint() -> str:
    digest = hashlib.sha256()
    package_dir = Path(__file__).resolve().parent
    sources = list(package_dir.rglob("*.py"))
    sources.extend((PROJECT_DIR / "grammars").rglob("*.g4"))
    for source in sorted(sources):
        relative_path = source.relative_to(PROJECT_DIR)
        digest.update(str(relative_path).encode("utf-8"))
        digest.update(source.read_bytes())
    return digest.hexdigest()


class Settings(BaseSettings):
    """Validated process configuration shared by API, CLI, and Worker."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    service_name: str = Field("siebel-parser-service", validation_alias="SERVICE_NAME")
    environment: Literal["local", "dev", "test", "staging", "prod"] = Field(
        "local", validation_alias="APP_ENV"
    )
    log_level: str = Field("INFO", validation_alias="LOG_LEVEL")
    log_format: Literal["console", "json"] = Field("console", validation_alias="LOG_FORMAT")

    db_name: str = Field("siebel_migration", min_length=1, validation_alias="DB_NAME")
    db_user: str = Field("postgres", min_length=1, validation_alias="DB_USER")
    db_password: str = Field("", validation_alias="DB_PASSWORD")
    db_host: str = Field("localhost", min_length=1, validation_alias="DB_HOST")
    db_port: int = Field(5432, ge=1, le=65535, validation_alias="DB_PORT")
    db_connect_timeout: int = Field(10, ge=1, le=120, validation_alias="DB_CONNECT_TIMEOUT")

    company_id: str = Field(
        "0-C001", min_length=1, max_length=20, validation_alias="COMPANY_ID"
    )
    migration_project_id: str = Field(
        "PROJECT-DEFAULT",
        min_length=1,
        max_length=20,
        validation_alias="MIGRATION_PROJECT_ID",
    )
    trace_namespace: str = Field(
        "0-C001/siebel-loyalty-migration",
        min_length=1,
        max_length=255,
        validation_alias="TRACE_NAMESPACE",
    )
    worker_id: str = Field(
        "sif-worker-1",
        min_length=1,
        max_length=100,
        validation_alias="SIEBEL_PARSER_WORKER_ID",
    )
    audit_actor_id: str = Field(
        "0-SYSTEM",
        min_length=1,
        max_length=20,
        validation_alias="SIEBEL_PARSER_AUDIT_ACTOR_ID",
    )
    id_worker: int = Field(1, ge=0, le=31, validation_alias="SIEBEL_PARSER_ID_WORKER")
    parser_version: str = Field("0.6.0", min_length=1, validation_alias="SIEBEL_PARSER_VERSION")
    parser_fingerprint: str = Field(
        default_factory=_source_fingerprint,
        validation_alias="SIEBEL_PARSER_FINGERPRINT",
    )
    grammar_version: str = Field(
        "escript-1.0.0+antlr4.13.2",
        validation_alias="SIEBEL_GRAMMAR_VERSION",
    )
    ast_schema_version: str = Field("1.0.0", validation_alias="SIEBEL_AST_SCHEMA_VERSION")
    ir_schema_version: str = Field("1.0.0", validation_alias="SIEBEL_IR_SCHEMA_VERSION")
    graph_schema_version: str = Field("2.0.0", validation_alias="SIEBEL_GRAPH_SCHEMA_VERSION")

    api_host: str = Field("0.0.0.0", validation_alias="API_HOST")
    api_port: int = Field(8331, ge=1, le=65535, validation_alias="API_PORT")
    poll_interval_seconds: float = Field(
        3.0, gt=0, le=300, validation_alias="SIEBEL_PARSER_POLL_INTERVAL"
    )
    lease_seconds: int = Field(
        120, ge=30, le=3600, validation_alias="SIEBEL_PARSER_LEASE_SECONDS"
    )

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
        return normalized

    def database_kwargs(self) -> dict[str, Any]:
        return {
            "dbname": self.db_name,
            "user": self.db_user,
            "password": self.db_password,
            "host": self.db_host,
            "port": self.db_port,
            "connect_timeout": self.db_connect_timeout,
            "application_name": self.service_name,
        }

    def safe_summary(self) -> dict[str, object]:
        return {
            "service_name": self.service_name,
            "environment": self.environment,
            "database": f"{self.db_host}:{self.db_port}/{self.db_name}",
            "company_id": self.company_id,
            "migration_project_id": self.migration_project_id,
            "trace_namespace": self.trace_namespace,
            "parser_version": self.parser_version,
            "worker_id": self.worker_id,
            "audit_actor_id": self.audit_actor_id,
        }


settings = Settings()  # type: ignore[call-arg]  # Values are supplied by BaseSettings sources.
