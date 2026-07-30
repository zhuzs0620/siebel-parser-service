from pathlib import Path

import pytest
from pydantic import ValidationError

from siebel_parser_service.config import Settings


def test_settings_load_dotenv_without_overriding_explicit_values(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("DB_PORT=6432\nAPP_ENV=test\n", encoding="utf-8")

    settings = Settings(_env_file=env_file, db_port=7432)

    assert settings.environment == "test"
    assert settings.db_port == 7432


def test_safe_summary_never_contains_password():
    settings = Settings(db_password="secret")

    assert "secret" not in str(settings.safe_summary())


def test_worker_identity_is_separate_from_database_audit_actor():
    settings = Settings(
        worker_id="siebel-parser-worker-instance-01",
        audit_actor_id="0-SYSTEM",
    )

    assert settings.worker_id == "siebel-parser-worker-instance-01"
    assert settings.audit_actor_id == "0-SYSTEM"


def test_audit_actor_must_fit_database_audit_columns():
    with pytest.raises(ValidationError):
        Settings(audit_actor_id="x" * 21)
