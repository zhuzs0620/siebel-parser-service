import hashlib
from dataclasses import replace

from psycopg2.extras import Json, execute_values

from .models import CallGraphEdge, ParseOutcome, TaskContext
from .repository import SiebelRepository
from .trace_contract import TracePublication, build_trace_publication


class ParseTaskRepository(SiebelRepository):
    def reject_incompatible_tasks(self) -> int:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task
                SET status_cd = 'FAILED', current_stage = 'VERSION_CHECK', progress = 100,
                    error_code = 'PARSER_VERSION_UNAVAILABLE',
                    error_message = CONCAT(
                        'Task requires parser ', parser_version,
                        ', worker provides ', %s
                    ),
                    finished_at = CURRENT_TIMESTAMP, updated = CURRENT_TIMESTAMP,
                    updated_by = %s, rec_ver_num = rec_ver_num + 1
                WHERE company_id = %s AND status_cd = 'PENDING'
                  AND parser_version <> %s
                """,
                (
                    self.settings.parser_version,
                    self.settings.audit_actor_id,
                    self.settings.company_id,
                    self.settings.parser_version,
                ),
            )
            return cursor.rowcount

    def recover_expired_tasks(self) -> int:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task
                SET status_cd = CASE
                        WHEN attempt_count + 1 >= max_attempts THEN 'FAILED'
                        ELSE 'PENDING'
                    END,
                    current_stage = CASE
                        WHEN attempt_count + 1 >= max_attempts THEN 'LEASE_EXPIRED'
                        ELSE 'RETRY_WAIT'
                    END,
                    attempt_count = attempt_count + 1,
                    next_retry_at = CASE
                        WHEN attempt_count + 1 >= max_attempts THEN NULL
                        ELSE CURRENT_TIMESTAMP + make_interval(secs => LEAST(300, POWER(2, attempt_count + 1)::INTEGER))
                    END,
                    worker_id = NULL,
                    lease_until = NULL,
                    heartbeat_at = NULL,
                    error_code = 'WORKER_LEASE_EXPIRED',
                    error_message = 'Parser worker lease expired',
                    finished_at = CASE
                        WHEN attempt_count + 1 >= max_attempts THEN CURRENT_TIMESTAMP
                        ELSE NULL
                    END,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE company_id = %s
                  AND status_cd = 'RUNNING'
                  AND lease_until < CURRENT_TIMESTAMP
                RETURNING row_id, status_cd
                """,
                (self.settings.audit_actor_id, self.settings.company_id),
            )
            recovered = cursor.fetchall()
            for task_id, task_status in recovered:
                item_status = "FAILED" if task_status == "FAILED" else "PENDING"
                cursor.execute(
                    """
                    UPDATE siebel_structure_parse_task_item
                    SET status_cd = %s,
                        current_stage = %s,
                        progress = CASE WHEN %s = 'FAILED' THEN 100 ELSE 0 END,
                        error_code = 'WORKER_LEASE_EXPIRED',
                        error_message = 'Parser worker lease expired while processing item',
                        finished_at = CASE WHEN %s = 'FAILED' THEN CURRENT_TIMESTAMP ELSE NULL END,
                        updated = CURRENT_TIMESTAMP,
                        updated_by = %s,
                        rec_ver_num = rec_ver_num + 1
                    WHERE task_id = %s AND status_cd = 'RUNNING'
                    """,
                    (
                        item_status,
                        "FAILED" if item_status == "FAILED" else "RETRY_WAIT",
                        item_status,
                        item_status,
                        self.settings.audit_actor_id,
                        task_id,
                    ),
                )
            return len(recovered)

    def claim_task(self, task_id: str | None = None) -> str | None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                WITH candidate AS (
                    SELECT row_id
                    FROM siebel_structure_parse_task
                    WHERE company_id = %s
                      AND status_cd = 'PENDING'
                      AND cancel_requested = FALSE
                      AND attempt_count < max_attempts
                      AND parser_version = %s
                      AND (next_retry_at IS NULL OR next_retry_at <= CURRENT_TIMESTAMP)
                      AND (%s IS NULL OR row_id = %s)
                    ORDER BY created
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE siebel_structure_parse_task task
                SET status_cd = 'RUNNING',
                    current_stage = 'LOAD_SOURCE',
                    progress = 0,
                    started_at = COALESCE(started_at, CURRENT_TIMESTAMP),
                    finished_at = NULL,
                    worker_id = %s,
                    lease_until = CURRENT_TIMESTAMP + make_interval(secs => %s),
                    heartbeat_at = CURRENT_TIMESTAMP,
                    error_code = NULL,
                    error_message = NULL,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = task.rec_ver_num + 1
                FROM candidate
                WHERE task.row_id = candidate.row_id
                RETURNING task.row_id
                """,
                (
                    self.settings.company_id,
                    self.settings.parser_version,
                    task_id,
                    task_id,
                    self.settings.worker_id,
                    self.settings.lease_seconds,
                    self.settings.audit_actor_id,
                ),
            )
            claimed = cursor.fetchone()
            return claimed[0] if claimed else None

    def load_task_items(self, task_id: str) -> list[TaskContext]:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT item.task_id,
                       item.row_id,
                       item.object_identity_id,
                       item.object_revision_id,
                       item.object_type,
                       item.object_name,
                       revision.raw_content,
                       revision.metadata_json,
                       revision.source_hash
                FROM siebel_structure_parse_task_item item
                JOIN siebel_source_object_snapshot revision
                  ON revision.row_id = item.object_revision_id
                 AND revision.object_identity_id = item.object_identity_id
                WHERE item.task_id = %s
                  AND item.status_cd = 'PENDING'
                  AND item.delete_ind = FALSE
                ORDER BY item.depth, item.created
                """,
                (task_id,),
            )
            return [
                TaskContext(
                    task_id=row[0],
                    task_item_id=row[1],
                    object_identity_id=row[2],
                    object_revision_id=row[3],
                    object_type=row[4],
                    object_name=row[5],
                    raw_content=row[6],
                    metadata=row[7] or {},
                    source_hash=row[8] or "",
                )
                for row in cursor.fetchall()
            ]

    def start_item(self, context: TaskContext) -> bool:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task_item item
                SET status_cd = 'RUNNING',
                    current_stage = 'PARSE_SYNTAX',
                    progress = 10,
                    attempt_count = attempt_count + 1,
                    started_at = CURRENT_TIMESTAMP,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE item.row_id = %s
                  AND item.status_cd = 'PENDING'
                  AND EXISTS (
                      SELECT 1 FROM siebel_structure_parse_task task
                      WHERE task.row_id = item.task_id
                        AND task.status_cd = 'RUNNING'
                        AND task.worker_id = %s
                        AND task.cancel_requested = FALSE
                        AND task.lease_until > CURRENT_TIMESTAMP
                  )
                """,
                (
                    self.settings.audit_actor_id,
                    context.task_item_id,
                    self.settings.worker_id,
                ),
            )
            return cursor.rowcount == 1

    def heartbeat(self, task_id: str) -> bool:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task
                SET heartbeat_at = CURRENT_TIMESTAMP,
                    lease_until = CURRENT_TIMESTAMP + make_interval(secs => %s),
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s AND status_cd = 'RUNNING' AND worker_id = %s
                """,
                (
                    self.settings.lease_seconds,
                    self.settings.audit_actor_id,
                    task_id,
                    self.settings.worker_id,
                ),
            )
            return cursor.rowcount == 1

    def update_task_progress(self, task_id: str) -> None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                WITH progress AS (
                    SELECT COUNT(*) AS total,
                           COUNT(*) FILTER (
                               WHERE status_cd IN ('SUCCESS', 'PARTIAL_SUCCESS', 'FAILED', 'CANCELLED')
                           ) AS completed
                    FROM siebel_structure_parse_task_item
                    WHERE task_id = %s AND delete_ind = FALSE
                )
                UPDATE siebel_structure_parse_task task
                SET progress = CASE
                        WHEN progress.total = 0 THEN 0
                        ELSE ROUND(progress.completed * 100.0 / progress.total, 2)
                    END,
                    current_stage = 'PERSIST_RESULT',
                    heartbeat_at = CURRENT_TIMESTAMP,
                    lease_until = CURRENT_TIMESTAMP + make_interval(secs => %s),
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = task.rec_ver_num + 1
                FROM progress
                WHERE task.row_id = %s AND task.status_cd = 'RUNNING' AND task.worker_id = %s
                """,
                (
                    task_id,
                    self.settings.lease_seconds,
                    self.settings.audit_actor_id,
                    task_id,
                    self.settings.worker_id,
                ),
            )

    def reuse_result(self, context: TaskContext) -> str | None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_version FROM siebel_graph_version_clock WHERE clock_id = 1 FOR UPDATE"
            )
            graph_version = cursor.fetchone()[0]
            cursor.execute(
                """
                SELECT row_id, parser_fingerprint, status_cd, usage_status
                FROM siebel_structure_parse_result
                WHERE object_revision_id = %s
                  AND parser_version = %s
                  AND delete_ind = FALSE
                ORDER BY created DESC
                LIMIT 1
                """,
                (context.object_revision_id, self.settings.parser_version),
            )
            reusable = cursor.fetchone()
            if reusable is None:
                return None
            result_id, fingerprint, parse_status, usage_status = reusable
            if fingerprint.strip() != self.settings.parser_fingerprint:
                raise RuntimeError(
                    "PARSER_VERSION_COLLISION: parser source changed without version bump"
                )

            cursor.execute(
                """
                SELECT current_revision_id, current_parse_result_id, selection_mode, rec_ver_num
                FROM siebel_object_identity
                WHERE row_id = %s AND company_id = %s AND delete_ind = FALSE
                FOR UPDATE
                """,
                (context.object_identity_id, self.settings.company_id),
            )
            identity = cursor.fetchone()
            if identity is None:
                raise ValueError(f"object identity not found: {context.object_identity_id}")

            cursor.execute(
                """
                UPDATE siebel_structure_parse_task_item
                SET status_cd = %s, current_stage = 'REUSED', progress = 100,
                    diagnostic_count = (
                        SELECT COUNT(*) FROM siebel_parse_diagnostic
                        WHERE parse_result_id = %s AND delete_ind = FALSE
                    ),
                    finished_at = CURRENT_TIMESTAMP, updated = CURRENT_TIMESTAMP,
                    updated_by = %s, rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s AND status_cd = 'RUNNING'
                """,
                (
                    parse_status,
                    result_id,
                    self.settings.audit_actor_id,
                    context.task_item_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("task item state changed while reusing parse result")

            current_revision_id, current_result_id, selection_mode, identity_version = identity
            should_select = (
                current_revision_id == context.object_revision_id
                and selection_mode == "AUTO"
                and usage_status != "BLOCKED"
                and (
                    parse_status == "SUCCESS"
                    or (parse_status == "PARTIAL_SUCCESS" and current_result_id is None)
                )
            )
            if should_select and current_result_id != result_id:
                cursor.execute(
                    """
                    UPDATE siebel_object_identity
                    SET current_parse_result_id = %s, updated = CURRENT_TIMESTAMP,
                        updated_by = %s, rec_ver_num = rec_ver_num + 1
                    WHERE row_id = %s AND rec_ver_num = %s AND selection_mode = 'AUTO'
                    """,
                    (
                        result_id,
                        self.settings.audit_actor_id,
                        context.object_identity_id,
                        identity_version,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("object selection changed concurrently")
                graph_version += 1
                cursor.execute(
                    """
                    INSERT INTO siebel_parse_result_selection_event (
                        activation_seq, company_id, object_identity_id, object_revision_id,
                        selected_parse_result_id, previous_parse_result_id,
                        selection_mode_after, action_type, reason, operator_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'AUTO', 'AUTO_SELECTED', %s, %s)
                    """,
                    (
                        graph_version,
                        self.settings.company_id,
                        context.object_identity_id,
                        context.object_revision_id,
                        result_id,
                        current_result_id,
                        f"Reused parser result from version {self.settings.parser_version}",
                        self.settings.audit_actor_id,
                    ),
                )
                cursor.execute(
                    """
                    UPDATE siebel_graph_version_clock
                    SET current_version = %s, updated = CURRENT_TIMESTAMP, updated_by = %s
                    WHERE clock_id = 1
                    """,
                    (graph_version, self.settings.audit_actor_id),
                )
            return result_id

    def persist_outcome(self, context: TaskContext, outcome: ParseOutcome) -> str:
        result_id = self.ids.next_id()
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_version FROM siebel_graph_version_clock WHERE clock_id = 1 FOR UPDATE"
            )
            graph_version = cursor.fetchone()[0]
            cursor.execute(
                """
                SELECT current_revision_id, current_parse_result_id, selection_mode, rec_ver_num
                FROM siebel_object_identity
                WHERE row_id = %s AND company_id = %s AND delete_ind = FALSE
                FOR UPDATE
                """,
                (context.object_identity_id, self.settings.company_id),
            )
            identity = cursor.fetchone()
            if identity is None:
                raise ValueError(f"object identity not found: {context.object_identity_id}")

            cursor.execute(
                """
                INSERT INTO siebel_structure_parse_result (
                    row_id, company_id, object_identity_id, object_revision_id,
                    task_item_id, parser_version, parser_fingerprint, grammar_version,
                    ast_schema_version, ir_schema_version, graph_schema_version,
                    status_cd, usage_status, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    result_id,
                    self.settings.company_id,
                    context.object_identity_id,
                    context.object_revision_id,
                    context.task_item_id,
                    self.settings.parser_version,
                    self.settings.parser_fingerprint,
                    self.settings.grammar_version,
                    self.settings.ast_schema_version,
                    self.settings.ir_schema_version,
                    self.settings.graph_schema_version,
                    outcome.status,
                    outcome.usage_status,
                    self.settings.audit_actor_id,
                ),
            )

            graph_nodes = {node.node_key: node for node in outcome.call_nodes}
            graph_edges: dict[
                tuple[str, str, str],
                tuple[CallGraphEdge, list[dict]],
            ] = {}
            for edge in outcome.call_edges:
                edge_key = (edge.source_node_key, edge.target_node_key, edge.edge_type)
                evidence = list(edge.evidence)
                evidence.append({
                    "object_type": context.object_type,
                    "object_name": context.object_name,
                    "object_revision_id": context.object_revision_id,
                })
                graph_edges[edge_key] = (edge, evidence)
            script_unit_ids: dict[str, str] = {}
            for script in outcome.scripts:
                script_unit_id = self.ids.next_id()
                script_unit_ids[script.script_name] = script_unit_id
                cursor.execute(
                    """
                    INSERT INTO siebel_script_unit (
                        row_id, company_id, parse_result_id, object_revision_id,
                        object_type, script_name, method_name, language,
                        source_code, source_hash, start_line, end_line, created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        script_unit_id, self.settings.company_id, result_id,
                        context.object_revision_id, context.object_type,
                        script.script_name, script.method_name, script.language,
                        script.source_code,
                        hashlib.sha256(script.source_code.encode("utf-8")).hexdigest(),
                        script.start_line,
                        script.end_line,
                        self.settings.audit_actor_id,
                    ),
                )

                if script.ast_nodes:
                    execute_values(
                        cursor,
                        """
                        INSERT INTO siebel_script_ast (
                            row_id, company_id, parse_result_id, script_unit_id,
                            node_key, parent_node_key, node_type, child_index,
                            start_line, start_column, end_line, end_column,
                            payload_json, created_by
                        ) VALUES %s
                        """,
                        [(
                            self.ids.next_id(), self.settings.company_id, result_id,
                            script_unit_id, node.node_key, node.parent_node_key,
                            node.node_type, node.child_index, node.start_line,
                            node.start_column, node.end_line, node.end_column,
                            Json(node.payload), self.settings.audit_actor_id,
                        ) for node in script.ast_nodes],
                        page_size=500,
                    )

                if script.operations:
                    execute_values(
                        cursor,
                        """
                        INSERT INTO siebel_semantic_operation (
                            row_id, company_id, parse_result_id, script_unit_id,
                            operation_seq, operation_type, target_type, target_name,
                            method_name, condition_text, input_mappings, output_mappings,
                            attributes_json, source_line, source_column, created_by
                        ) VALUES %s
                        """,
                        [(
                            self.ids.next_id(), self.settings.company_id, result_id,
                            script_unit_id, operation.operation_seq,
                            operation.operation_type, operation.target_type,
                            operation.target_name, operation.method_name,
                            operation.condition_text, Json(list(operation.input_mappings)),
                            Json(list(operation.output_mappings)), Json(operation.attributes),
                            operation.source_line, operation.source_column,
                            self.settings.audit_actor_id,
                        ) for operation in script.operations],
                        page_size=500,
                    )

                for node in script.call_nodes:
                    existing_node = graph_nodes.get(node.node_key)
                    if existing_node is None:
                        graph_nodes[node.node_key] = node
                    else:
                        graph_nodes[node.node_key] = replace(
                            node,
                            metadata={**existing_node.metadata, **node.metadata},
                        )
                for edge in script.call_edges:
                    edge_key = (
                        edge.source_node_key,
                        edge.target_node_key,
                        edge.edge_type,
                    )
                    evidence = list(edge.evidence)
                    evidence.append({
                        "script_unit_id": script_unit_id,
                        "script_name": script.script_name,
                    })
                    existing = graph_edges.get(edge_key)
                    if existing is None:
                        graph_edges[edge_key] = (edge, evidence)
                    else:
                        existing[1].extend(evidence)

            if graph_nodes:
                resolvable_types = {
                    "BS": "BS",
                    "BS_METHOD": "BS",
                    "WORKFLOW": "WORKFLOW",
                    "BC": "BC",
                    "BO": "BO",
                    "TABLE": "TABLE",
                    "INTEGRATION_OBJECT": "INTEGRATION_OBJECT",
                }
                identity_lookup: dict[tuple[str | None, str], str] = {
                    (context.object_type, context.object_name): context.object_identity_id,
                }
                cursor.execute(
                    """
                    SELECT object_type, object_name, row_id
                    FROM siebel_object_identity
                    WHERE company_id = %s
                      AND object_type = ANY(%s)
                      AND object_name = ANY(%s)
                      AND delete_ind = FALSE
                    """,
                    (
                        self.settings.company_id,
                        list(set(resolvable_types.values())),
                        list({node.object_name for node in graph_nodes.values()}),
                    ),
                )
                identity_lookup.update({(row[0], row[1]): row[2] for row in cursor.fetchall()})
                execute_values(
                    cursor,
                    """
                    INSERT INTO siebel_call_graph_node (
                        row_id, company_id, parse_result_id, object_revision_id,
                        node_key, node_type, object_name, method_name,
                        resolved_identity_id, dynamic_target, metadata_json, created_by
                    ) VALUES %s
                    ON CONFLICT (parse_result_id, node_key) DO NOTHING
                    """,
                    [(
                        self.ids.next_id(), self.settings.company_id, result_id,
                        context.object_revision_id, node.node_key, node.node_type,
                        node.object_name, node.method_name,
                        identity_lookup.get((resolvable_types.get(node.node_type), node.object_name)),
                        node.dynamic_target, Json(node.metadata),
                        self.settings.audit_actor_id,
                    ) for node in graph_nodes.values()],
                    page_size=500,
                )

            if graph_edges:
                execute_values(
                    cursor,
                    """
                    INSERT INTO siebel_call_graph_edge (
                        row_id, company_id, source_parse_result_id,
                        source_node_key, target_node_key, edge_type,
                        condition_text, input_mappings, output_mappings,
                        evidence_json, dynamic_target, created_by
                    ) VALUES %s
                    ON CONFLICT (
                        source_parse_result_id, source_node_key, target_node_key, edge_type
                    ) DO NOTHING
                    """,
                    [(
                        self.ids.next_id(), self.settings.company_id, result_id,
                        edge.source_node_key, edge.target_node_key, edge.edge_type,
                        edge.condition_text, Json(list(edge.input_mappings)),
                        Json(list(edge.output_mappings)), Json(evidence),
                        edge.dynamic_target, self.settings.audit_actor_id,
                    ) for edge, evidence in graph_edges.values()],
                    page_size=500,
                )

            if outcome.workflow_graph is not None:
                cursor.execute(
                    """
                    INSERT INTO siebel_workflow_graph (
                        row_id, company_id, parse_result_id, object_revision_id,
                        graph_json, mermaid_text, validation_json, created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.ids.next_id(), self.settings.company_id, result_id,
                        context.object_revision_id, Json(outcome.workflow_graph),
                        outcome.mermaid_text,
                        Json({"diagnostic_count": len(outcome.diagnostics)}),
                        self.settings.audit_actor_id,
                    ),
                )

            for candidate in outcome.schema_candidates:
                cursor.execute(
                    """
                    INSERT INTO siebel_schema_candidate (
                        row_id, company_id, parse_result_id, object_revision_id,
                        source_type, source_name, table_name, entity_name,
                        field_mappings, confidence, status_cd, created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'CANDIDATE', %s)
                    """,
                    (
                        self.ids.next_id(), self.settings.company_id, result_id,
                        context.object_revision_id, candidate.source_type,
                        candidate.source_name, candidate.table_name, candidate.entity_name,
                        Json(list(candidate.field_mappings)), candidate.confidence,
                        self.settings.audit_actor_id,
                    ),
                )

            for diagnostic in outcome.diagnostics:
                diagnostic_script_unit_id = script_unit_ids.get(
                    str(diagnostic.details.get("script_name", ""))
                )
                cursor.execute(
                    """
                    INSERT INTO siebel_parse_diagnostic (
                        row_id, company_id, parse_result_id, object_revision_id,
                        script_unit_id, severity, diagnostic_code, category, message,
                        source_line, source_column, details_json, created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.ids.next_id(), self.settings.company_id, result_id,
                        context.object_revision_id, diagnostic_script_unit_id, diagnostic.severity,
                        diagnostic.code, diagnostic.category, diagnostic.message,
                        diagnostic.details.get("line"),
                        diagnostic.details.get("column"),
                        Json(diagnostic.details), self.settings.audit_actor_id,
                    ),
                )

            publication = build_trace_publication(
                context,
                outcome,
                result_id=result_id,
                project_id=self.settings.migration_project_id,
                namespace=self.settings.trace_namespace,
                parser_version=self.settings.parser_version,
            )
            self._persist_trace_publication(cursor, context, result_id, outcome, publication)

            cursor.execute(
                """
                UPDATE siebel_structure_parse_task_item
                SET status_cd = %s,
                    current_stage = 'PERSIST_RESULT',
                    progress = 100,
                    diagnostic_count = %s,
                    finished_at = CURRENT_TIMESTAMP,
                    updated = CURRENT_TIMESTAMP,
                    updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s AND status_cd = 'RUNNING'
                """,
                (
                    outcome.status,
                    len(outcome.diagnostics),
                    self.settings.audit_actor_id,
                    context.task_item_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("task item lease or state changed while persisting result")

            current_revision_id, current_result_id, selection_mode, identity_version = identity
            should_select = (
                current_revision_id == context.object_revision_id
                and selection_mode == "AUTO"
                and (
                    outcome.status == "SUCCESS"
                    or (outcome.status == "PARTIAL_SUCCESS" and current_result_id is None)
                )
            )
            if should_select and current_result_id != result_id:
                cursor.execute(
                    """
                    UPDATE siebel_object_identity
                    SET current_parse_result_id = %s,
                        updated = CURRENT_TIMESTAMP,
                        updated_by = %s,
                        rec_ver_num = rec_ver_num + 1
                    WHERE row_id = %s AND rec_ver_num = %s AND selection_mode = 'AUTO'
                    """,
                    (
                        result_id,
                        self.settings.audit_actor_id,
                        context.object_identity_id,
                        identity_version,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("object selection changed concurrently")
                graph_version += 1
                cursor.execute(
                    """
                    INSERT INTO siebel_parse_result_selection_event (
                        activation_seq, company_id, object_identity_id, object_revision_id,
                        selected_parse_result_id, previous_parse_result_id,
                        selection_mode_after, action_type, reason, operator_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'AUTO', 'AUTO_SELECTED', %s, %s)
                    """,
                    (
                        graph_version, self.settings.company_id,
                        context.object_identity_id, context.object_revision_id,
                        result_id, current_result_id,
                        f"Parser {self.settings.parser_version} completed with {outcome.status}",
                        self.settings.audit_actor_id,
                    ),
                )
                cursor.execute(
                    """
                    UPDATE siebel_graph_version_clock
                    SET current_version = %s, updated = CURRENT_TIMESTAMP, updated_by = %s
                    WHERE clock_id = 1
                    """,
                    (graph_version, self.settings.audit_actor_id),
                )
        return result_id

    def expand_closure(self, context: TaskContext, result_id: str) -> int:
        """Append resolved call targets to a requirement closure task.

        Expansion happens after parsing so BS eScript calls, Workflow steps and
        nested dependencies all use the same semantic call graph. The unique
        task/revision key makes cycles idempotent.
        """
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT task.task_type, task.dependency_depth, task.max_objects,
                       item.depth, item.root_item_id
                FROM siebel_structure_parse_task task
                JOIN siebel_structure_parse_task_item item ON item.task_id = task.row_id
                WHERE task.row_id = %s AND item.row_id = %s
                  AND task.status_cd = 'RUNNING' AND task.delete_ind = FALSE
                  AND item.delete_ind = FALSE
                FOR UPDATE OF task
                """,
                (context.task_id, context.task_item_id),
            )
            scope = cursor.fetchone()
            if scope is None or scope[0] != "PARSE_CLOSURE":
                return 0
            _, dependency_depth, max_objects, current_depth, root_item_id = scope
            if current_depth >= dependency_depth:
                return 0

            cursor.execute(
                """
                SELECT DISTINCT identity.row_id, identity.current_revision_id,
                       identity.object_type, identity.object_name
                FROM siebel_call_graph_node node
                JOIN siebel_object_identity identity
                  ON identity.row_id = node.resolved_identity_id
                 AND identity.company_id = %s
                 AND identity.delete_ind = FALSE
                 AND identity.status_cd = 'ACTIVE'
                 AND identity.current_revision_id IS NOT NULL
                WHERE node.parse_result_id = %s
                  AND node.delete_ind = FALSE
                  AND node.dynamic_target = FALSE
                  AND node.resolved_identity_id IS NOT NULL
                  AND identity.row_id <> %s
                ORDER BY identity.object_type, identity.object_name
                """,
                (self.settings.company_id, result_id, context.object_identity_id),
            )
            dependencies = cursor.fetchall()
            cursor.execute(
                """
                SELECT COUNT(*) FROM siebel_structure_parse_task_item
                WHERE task_id = %s AND delete_ind = FALSE
                """,
                (context.task_id,),
            )
            item_count = cursor.fetchone()[0]
            inserted = 0
            limit_reached = False
            for identity_id, revision_id, object_type, object_name in dependencies:
                if item_count >= max_objects:
                    limit_reached = True
                    break
                cursor.execute(
                    """
                    INSERT INTO siebel_structure_parse_task_item (
                        row_id, company_id, task_id, object_identity_id,
                        object_revision_id, object_type, object_name, item_origin,
                        parent_item_id, root_item_id, depth, status_cd,
                        current_stage, progress, attempt_count, diagnostic_count,
                        created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'CLOSURE_EXPANDED',
                              %s, %s, %s, 'PENDING', 'QUEUED', 0, 0, 0, %s)
                    ON CONFLICT (task_id, object_revision_id) DO NOTHING
                    RETURNING row_id
                    """,
                    (
                        self.ids.next_id(), self.settings.company_id, context.task_id,
                        identity_id, revision_id, object_type, object_name,
                        context.task_item_id, root_item_id, current_depth + 1,
                        self.settings.audit_actor_id,
                    ),
                )
                if cursor.fetchone() is not None:
                    inserted += 1
                    item_count += 1
            if limit_reached:
                cursor.execute(
                    """
                    UPDATE siebel_structure_parse_task
                    SET error_code = 'CLOSURE_MAX_OBJECTS_REACHED',
                        error_message = CONCAT('Closure reached max_objects=', max_objects),
                        updated = CURRENT_TIMESTAMP, updated_by = %s,
                        rec_ver_num = rec_ver_num + 1
                    WHERE row_id = %s
                    """,
                    (self.settings.audit_actor_id, context.task_id),
                )
            return inserted

    def _persist_trace_publication(
        self,
        cursor,
        context: TaskContext,
        result_id: str,
        outcome: ParseOutcome,
        publication: TracePublication,
    ) -> None:
        cursor.execute(
            """
            SELECT namespace
            FROM migration_project
            WHERE row_id = %s AND company_id = %s
              AND status_cd = 'ACTIVE' AND delete_ind = FALSE
            """,
            (self.settings.migration_project_id, self.settings.company_id),
        )
        project = cursor.fetchone()
        if project is None:
            raise RuntimeError(
                "TRACE_PROJECT_NOT_CONFIGURED: run 02_init_data.sql or configure "
                "MIGRATION_PROJECT_ID"
            )
        if project[0] != self.settings.trace_namespace:
            raise RuntimeError(
                "TRACE_NAMESPACE_MISMATCH: TRACE_NAMESPACE must equal "
                "migration_project.namespace"
            )

        version_row_ids: dict[str, str] = {}
        for record in publication.code_elements:
            node = record.node
            identity_id = self.ids.next_id()
            cursor.execute(
                """
                INSERT INTO trace_node_identity (
                    row_id, company_id, project_id, namespace, logical_id,
                    node_kind, created_by
                ) VALUES (%s, %s, %s, %s, %s, 'CODE_ELEMENT', %s)
                ON CONFLICT (namespace, logical_id) DO NOTHING
                """,
                (
                    identity_id,
                    self.settings.company_id,
                    self.settings.migration_project_id,
                    self.settings.trace_namespace,
                    node["logicalId"],
                    self.settings.audit_actor_id,
                ),
            )
            cursor.execute(
                """
                SELECT row_id, project_id, node_kind, current_version_id
                FROM trace_node_identity
                WHERE namespace = %s AND logical_id = %s AND delete_ind = FALSE
                FOR UPDATE
                """,
                (self.settings.trace_namespace, node["logicalId"]),
            )
            identity = cursor.fetchone()
            if identity is None:
                raise RuntimeError("TRACE_IDENTITY_INSERT_FAILED")
            identity_id, project_id, node_kind, current_version_id = identity
            if project_id != self.settings.migration_project_id or node_kind != "CODE_ELEMENT":
                raise RuntimeError(
                    f"TRACE_IDENTITY_CONFLICT: {node['logicalId']} belongs to another kind/project"
                )

            content_hash = node["versionId"].rsplit("@sha256:", 1)[1]
            cursor.execute(
                """
                SELECT row_id
                FROM trace_node_version
                WHERE identity_id = %s AND content_hash = %s
                """,
                (identity_id, content_hash),
            )
            existing = cursor.fetchone()
            if existing is None:
                version_row_id = self.ids.next_id()
                approved = node["lifecycle"]["status"] == "approved"
                cursor.execute(
                    """
                    INSERT INTO trace_node_version (
                        row_id, company_id, identity_id, version_id, schema_version,
                        node_kind, title, lifecycle_status, business_version,
                        payload_json, content_hash, supersedes_version_id,
                        approved_by, approved_at, created_by
                    ) VALUES (
                        %s, %s, %s, %s, '1.0', 'CODE_ELEMENT', %s, %s, %s,
                        %s, %s, %s, %s,
                        CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE NULL END,
                        %s
                    )
                    """,
                    (
                        version_row_id,
                        self.settings.company_id,
                        identity_id,
                        node["versionId"],
                        node["title"][:1000],
                        "APPROVED" if approved else "CANDIDATE",
                        self.settings.parser_version,
                        Json(node["payload"]),
                        content_hash,
                        current_version_id,
                        self.settings.audit_actor_id if approved else None,
                        approved,
                        self.settings.audit_actor_id,
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO code_element (
                        node_version_id, code_system, language, element_type,
                        qualified_name, parser_result_ref, source_object_ref,
                        start_line, end_line, signature_json
                    ) VALUES (%s, 'SIEBEL', %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        version_row_id,
                        record.language,
                        record.element_type,
                        record.qualified_name[:1000],
                        result_id,
                        record.source_object_ref[:1000],
                        record.start_line,
                        record.end_line,
                        Json(record.signature or {}),
                    ),
                )
                provenance = node["provenance"][0]
                cursor.execute(
                    """
                    INSERT INTO trace_provenance (
                        row_id, company_id, node_version_id, source_uri,
                        source_revision, content_hash, source_role,
                        extraction_method, parser_id, parser_version,
                        locations_json, created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'PRIMARY',
                              'DETERMINISTIC', %s, %s, %s, %s)
                    """,
                    (
                        self.ids.next_id(),
                        self.settings.company_id,
                        version_row_id,
                        provenance["sourceUri"],
                        provenance["sourceRevision"],
                        provenance["contentHash"].removeprefix("sha256:"),
                        provenance.get("parserId"),
                        provenance.get("parserVersion"),
                        Json(provenance.get("locations") or []),
                        self.settings.audit_actor_id,
                    ),
                )
            else:
                version_row_id = existing[0]
            version_row_ids[node["versionId"]] = version_row_id

            if node["lifecycle"]["status"] == "approved":
                cursor.execute(
                    """
                    UPDATE trace_node_identity
                    SET current_version_id = %s, updated = CURRENT_TIMESTAMP,
                        updated_by = %s, rec_ver_num = rec_ver_num + 1
                    WHERE row_id = %s AND current_version_id IS DISTINCT FROM %s
                    """,
                    (
                        version_row_id,
                        self.settings.audit_actor_id,
                        identity_id,
                        version_row_id,
                    ),
                )

        fact_sequences: dict[str, int] = {}
        for record in publication.semantic_facts:
            owner_row_id = version_row_ids.get(record.owner_version_id)
            if owner_row_id is None:
                raise RuntimeError(
                    f"TRACE_FACT_OWNER_NOT_FOUND: {record.owner_version_id}"
                )
            fact_sequences[owner_row_id] = fact_sequences.get(owner_row_id, 0) + 1
            fact = record.fact
            cursor.execute(
                """
                INSERT INTO semantic_fact (
                    row_id, company_id, node_version_id, fact_seq, subject,
                    fact_type, property_name, condition_expr, operator_cd,
                    value_json, unit_name, source_node, normalization_key,
                    context_version_ids, created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                          %s, %s, %s, %s, %s, %s)
                ON CONFLICT (node_version_id, normalization_key) DO NOTHING
                """,
                (
                    self.ids.next_id(),
                    self.settings.company_id,
                    owner_row_id,
                    fact_sequences[owner_row_id],
                    fact["subject"][:1000],
                    fact["factType"][:100],
                    fact["property"][:500],
                    fact.get("condition"),
                    fact["operator"].upper(),
                    Json(fact.get("value")),
                    fact.get("unit"),
                    fact["sourceNode"][:1000],
                    fact["normalizationKey"][:2000],
                    Json(fact.get("contextVersionIds") or []),
                    self.settings.audit_actor_id,
                ),
            )

        cursor.execute(
            """
            INSERT INTO siebel_trace_publication (
                row_id, company_id, project_id, parse_result_id,
                contract_version, package_hash, payload_json,
                code_element_count, semantic_fact_count, candidate_edge_count,
                status_cd, created_by
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                self.ids.next_id(),
                self.settings.company_id,
                self.settings.migration_project_id,
                result_id,
                publication.package["contractVersion"],
                publication.package_hash,
                Json(publication.package),
                len(publication.code_elements),
                len(publication.semantic_facts),
                len(publication.package["candidateEdges"]),
                "PUBLISHED" if outcome.status == "SUCCESS" else "REVIEW_REQUIRED",
                self.settings.audit_actor_id,
            ),
        )

    def fail_item(self, context: TaskContext, error: Exception) -> None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task_item
                SET status_cd = 'FAILED', current_stage = 'FAILED', progress = 100,
                    error_code = 'PARSER_ITEM_FAILED', error_message = %s,
                    finished_at = CURRENT_TIMESTAMP, updated = CURRENT_TIMESTAMP,
                    updated_by = %s, rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s
                """,
                (str(error)[:4000], self.settings.audit_actor_id, context.task_item_id),
            )

    def finish_task(self, task_id: str) -> str:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task_item item
                SET status_cd = 'CANCELLED', current_stage = 'CANCELLED', progress = 100,
                    finished_at = CURRENT_TIMESTAMP, updated = CURRENT_TIMESTAMP,
                    updated_by = %s, rec_ver_num = rec_ver_num + 1
                WHERE item.task_id = %s AND item.status_cd = 'PENDING'
                  AND EXISTS (
                      SELECT 1 FROM siebel_structure_parse_task task
                      WHERE task.row_id = item.task_id AND task.cancel_requested = TRUE
                  )
                """,
                (self.settings.audit_actor_id, task_id),
            )
            cursor.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE status_cd = 'FAILED'),
                       COUNT(*) FILTER (WHERE status_cd = 'PARTIAL_SUCCESS'),
                       COUNT(*) FILTER (WHERE status_cd = 'CANCELLED')
                FROM siebel_structure_parse_task_item
                WHERE task_id = %s AND delete_ind = FALSE
                """,
                (task_id,),
            )
            total, failed, partial, cancelled = cursor.fetchone()
            if total == 0 or failed == total:
                status = "FAILED"
            elif cancelled == total:
                status = "CANCELLED"
            elif failed or partial or cancelled:
                status = "PARTIAL_SUCCESS"
            else:
                status = "SUCCESS"
            cursor.execute(
                "SELECT error_code FROM siebel_structure_parse_task WHERE row_id = %s",
                (task_id,),
            )
            task_error = cursor.fetchone()
            if status == "SUCCESS" and task_error and task_error[0]:
                status = "PARTIAL_SUCCESS"
            cursor.execute(
                """
                UPDATE siebel_structure_parse_task
                SET status_cd = %s, current_stage = 'FINISHED', progress = 100,
                    finished_at = CURRENT_TIMESTAMP, worker_id = NULL,
                    lease_until = NULL, heartbeat_at = CURRENT_TIMESTAMP,
                    updated = CURRENT_TIMESTAMP, updated_by = %s,
                    rec_ver_num = rec_ver_num + 1
                WHERE row_id = %s AND status_cd = 'RUNNING' AND worker_id = %s
                """,
                (status, self.settings.audit_actor_id, task_id, self.settings.worker_id),
            )
            return status
