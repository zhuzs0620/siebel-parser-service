import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import psycopg2
from psycopg2.extras import Json

from .config import Settings
from .id_generator import IdGenerator
from .models import ExtractedObject


class SiebelRepository:
    REQUIRED_TABLES = (
        "siebel_graph_version_clock",
        "siebel_object_identity",
        "siebel_source_artifact",
        "siebel_source_object_snapshot",
        "siebel_source_artifact_object",
        "siebel_structure_parse_task",
        "siebel_structure_parse_task_item",
        "siebel_structure_parse_result",
        "siebel_bc",
        "siebel_bs",
        "siebel_workflow",
    )

    def __init__(self, settings: Settings, ids: IdGenerator):
        self.settings = settings
        self.ids = ids

    @contextmanager
    def connection(self) -> Iterator:
        connection = psycopg2.connect(**self.settings.database_kwargs())
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def check_connection(self) -> None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_name = ANY(%s)
                """,
                (list(self.REQUIRED_TABLES),),
            )
            existing = {row[0] for row in cursor.fetchall()}
            missing = sorted(set(self.REQUIRED_TABLES).difference(existing))
            if missing:
                raise RuntimeError(f"database schema is incomplete; missing tables: {', '.join(missing)}")
            cursor.execute(
                "SELECT current_version FROM siebel_graph_version_clock WHERE clock_id = 1"
            )
            if cursor.fetchone() is None:
                raise RuntimeError("database schema is incomplete; graph version clock row is missing")

    def register_artifact(
        self,
        connection,
        sif_path: Path,
        sha256: str,
        repository_name: str | None,
        project_name: str | None,
        source_version: str | None,
        operator_id: str,
    ) -> str:
        row_id = self.ids.next_id()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO siebel_source_artifact (
                    row_id, company_id, artifact_name, storage_uri, repository_name,
                    project_name, source_version, file_size, sha256, import_status,
                    object_count, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'IMPORTING', 0, %s)
                ON CONFLICT (company_id, sha256) DO UPDATE SET
                    artifact_name = EXCLUDED.artifact_name,
                    storage_uri = EXCLUDED.storage_uri,
                    repository_name = COALESCE(EXCLUDED.repository_name, siebel_source_artifact.repository_name),
                    project_name = COALESCE(EXCLUDED.project_name, siebel_source_artifact.project_name),
                    source_version = COALESCE(EXCLUDED.source_version, siebel_source_artifact.source_version),
                    import_status = 'IMPORTING',
                    updated = CURRENT_TIMESTAMP,
                    updated_by = EXCLUDED.created_by,
                    rec_ver_num = siebel_source_artifact.rec_ver_num + 1,
                    delete_ind = FALSE
                RETURNING row_id
                """,
                (
                    row_id,
                    self.settings.company_id,
                    sif_path.name,
                    str(sif_path.resolve()),
                    repository_name,
                    project_name,
                    source_version,
                    sif_path.stat().st_size,
                    sha256,
                    operator_id,
                ),
            )
            return cursor.fetchone()[0]

    def complete_artifact(
        self,
        connection,
        artifact_id: str,
        status: str,
        object_count: int,
        operator_id: str,
    ) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_source_artifact
                SET import_status = %s,
                    object_count = %s,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s
                """,
                (status, object_count, operator_id, artifact_id),
            )

    def ensure_identity(
        self,
        connection,
        extracted: ExtractedObject,
        operator_id: str,
    ) -> str:
        object_key = f"{extracted.object_type}:{quote(extracted.object_name, safe='-._~')}"
        row_id = self.ids.next_id()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO siebel_object_identity (
                    row_id, company_id, object_type, object_name, object_key,
                    status_cd, created_by
                ) VALUES (%s, %s, %s, %s, %s, 'ACTIVE', %s)
                ON CONFLICT (company_id, object_key) DO UPDATE SET
                    object_name = EXCLUDED.object_name,
                    status_cd = 'ACTIVE',
                    updated = CURRENT_TIMESTAMP,
                    updated_by = EXCLUDED.created_by,
                    rec_ver_num = siebel_object_identity.rec_ver_num + 1,
                    delete_ind = FALSE
                RETURNING row_id
                """,
                (
                    row_id,
                    self.settings.company_id,
                    extracted.object_type,
                    extracted.object_name,
                    object_key,
                    operator_id,
                ),
            )
            return cursor.fetchone()[0]

    def ensure_revision(
        self,
        connection,
        identity_id: str,
        extracted: ExtractedObject,
        operator_id: str,
    ) -> str:
        row_id = self.ids.next_id()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO siebel_source_object_snapshot (
                    row_id, company_id, object_identity_id, source_hash,
                    raw_format, raw_content, metadata_json, created_by
                ) VALUES (%s, %s, %s, %s, 'XML', %s, %s, %s)
                ON CONFLICT (object_identity_id, source_hash) DO NOTHING
                RETURNING row_id
                """,
                (
                    row_id,
                    self.settings.company_id,
                    identity_id,
                    extracted.source_hash,
                    extracted.raw_xml,
                    Json(extracted.metadata),
                    operator_id,
                ),
            )
            inserted = cursor.fetchone()
            if inserted is not None:
                return inserted[0]
            cursor.execute(
                """
                SELECT row_id
                FROM siebel_source_object_snapshot
                WHERE object_identity_id = %s AND source_hash = %s
                """,
                (identity_id, extracted.source_hash),
            )
            return cursor.fetchone()[0]

    def link_artifact_revision(
        self,
        connection,
        artifact_id: str,
        revision_id: str,
        project_name: str | None,
        source_locator: str,
        operator_id: str,
    ) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO siebel_source_artifact_object (
                    row_id, company_id, artifact_id, object_revision_id,
                    project_name, source_locator, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (artifact_id, object_revision_id, source_locator) DO NOTHING
                """,
                (
                    self.ids.next_id(),
                    self.settings.company_id,
                    artifact_id,
                    revision_id,
                    project_name,
                    source_locator,
                    operator_id,
                ),
            )

    def activate_revision(
        self,
        identity_id: str,
        revision_id: str,
        extracted: ExtractedObject,
        operator_id: str,
        reason: str,
    ) -> int:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_version FROM siebel_graph_version_clock WHERE clock_id = 1 FOR UPDATE"
            )
            current_version = cursor.fetchone()[0]
            next_version = current_version + 1

            cursor.execute(
                """
                SELECT current_revision_id, current_parse_result_id, rec_ver_num
                FROM siebel_object_identity
                WHERE row_id = %s AND company_id = %s AND delete_ind = FALSE
                FOR UPDATE
                """,
                (identity_id, self.settings.company_id),
            )
            identity = cursor.fetchone()
            if identity is None:
                raise ValueError(f"object identity not found: {identity_id}")
            previous_result_id = identity[1]
            expected_version = identity[2]

            self._refresh_projection(
                cursor,
                identity_id,
                extracted,
                operator_id,
            )

            cursor.execute(
                """
                UPDATE siebel_object_identity
                SET current_revision_id = %s,
                    current_parse_result_id = NULL,
                    selection_mode = 'AUTO',
                    pinned_by = NULL,
                    pinned_at = NULL,
                    pin_reason = NULL,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s AND rec_ver_num = %s
                """,
                (revision_id, operator_id, identity_id, expected_version),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("object identity changed concurrently")

            cursor.execute(
                """
                INSERT INTO siebel_parse_result_selection_event (
                    activation_seq, company_id, object_identity_id, object_revision_id,
                    selected_parse_result_id, previous_parse_result_id,
                    selection_mode_after, action_type, reason, operator_id
                ) VALUES (%s, %s, %s, %s, NULL, %s, 'AUTO', 'REVISION_CHANGED', %s, %s)
                """,
                (
                    next_version,
                    self.settings.company_id,
                    identity_id,
                    revision_id,
                    previous_result_id,
                    reason,
                    operator_id,
                ),
            )
            cursor.execute(
                """
                UPDATE siebel_graph_version_clock
                SET current_version = %s, updated = CURRENT_TIMESTAMP, updated_by = %s
                WHERE clock_id = 1
                """,
                (next_version, operator_id),
            )
            return next_version

    def _refresh_projection(
        self,
        cursor,
        identity_id: str,
        extracted: ExtractedObject,
        operator_id: str,
    ) -> None:
        metadata = extracted.metadata
        common = (self.ids.next_id(), self.settings.company_id, identity_id)
        if extracted.object_type == "BC":
            cursor.execute(
                """
                INSERT INTO siebel_bc (
                    row_id, company_id, object_identity_id, bc_name, table_name,
                    fields, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (object_identity_id) DO UPDATE SET
                    bc_name = EXCLUDED.bc_name,
                    table_name = EXCLUDED.table_name,
                    fields = EXCLUDED.fields,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = EXCLUDED.created_by,
                    rec_ver_num = siebel_bc.rec_ver_num + 1,
                    delete_ind = FALSE
                """,
                common + (
                    extracted.object_name,
                    metadata.get("table_name"),
                    json.dumps(metadata.get("fields", []), ensure_ascii=False),
                    operator_id,
                ),
            )
        elif extracted.object_type == "BS":
            cursor.execute(
                """
                INSERT INTO siebel_bs (
                    row_id, company_id, object_identity_id, bs_name, class_name,
                    cache, external_use, methods, script_code, script_language, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (object_identity_id) DO UPDATE SET
                    bs_name = EXCLUDED.bs_name,
                    class_name = EXCLUDED.class_name,
                    cache = EXCLUDED.cache,
                    external_use = EXCLUDED.external_use,
                    methods = EXCLUDED.methods,
                    script_code = EXCLUDED.script_code,
                    script_language = EXCLUDED.script_language,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = EXCLUDED.created_by,
                    rec_ver_num = siebel_bs.rec_ver_num + 1,
                    delete_ind = FALSE
                """,
                common + (
                    extracted.object_name,
                    metadata.get("class_name"),
                    metadata.get("cache"),
                    metadata.get("external_use"),
                    json.dumps(metadata.get("methods", []), ensure_ascii=False),
                    json.dumps(metadata.get("scripts", []), ensure_ascii=False),
                    metadata.get("script_language"),
                    operator_id,
                ),
            )
        elif extracted.object_type == "WORKFLOW":
            cursor.execute(
                """
                INSERT INTO siebel_workflow (
                    row_id, company_id, object_identity_id, workflow_name, process_name,
                    workflow_mode, status, properties, steps, connectors, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (object_identity_id) DO UPDATE SET
                    workflow_name = EXCLUDED.workflow_name,
                    process_name = EXCLUDED.process_name,
                    workflow_mode = EXCLUDED.workflow_mode,
                    status = EXCLUDED.status,
                    properties = EXCLUDED.properties,
                    steps = EXCLUDED.steps,
                    connectors = EXCLUDED.connectors,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = EXCLUDED.created_by,
                    rec_ver_num = siebel_workflow.rec_ver_num + 1,
                    delete_ind = FALSE
                """,
                common + (
                    extracted.object_name,
                    metadata.get("process_name"),
                    metadata.get("workflow_mode"),
                    metadata.get("status"),
                    json.dumps(metadata.get("properties", []), ensure_ascii=False),
                    json.dumps(metadata.get("steps", []), ensure_ascii=False),
                    json.dumps(metadata.get("connectors", []), ensure_ascii=False),
                    operator_id,
                ),
            )
