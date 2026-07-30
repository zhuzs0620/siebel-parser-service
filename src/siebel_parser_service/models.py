from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ExtractedObject:
    object_type: str
    object_name: str
    raw_xml: str
    source_hash: str
    source_locator: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ImportedObject:
    object_identity_id: str
    object_revision_id: str
    object_type: str
    object_name: str
    activated: bool


@dataclass(frozen=True)
class ImportResult:
    artifact_id: str
    artifact_name: str
    status: str
    objects: tuple[ImportedObject, ...]
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class TaskContext:
    task_id: str
    task_item_id: str
    object_identity_id: str
    object_revision_id: str
    object_type: str
    object_name: str
    raw_content: str | None
    metadata: dict[str, Any]
    source_hash: str = ""


@dataclass(frozen=True)
class ParseDiagnostic:
    severity: str
    code: str
    category: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AstNode:
    node_key: str
    parent_node_key: str | None
    node_type: str
    child_index: int
    start_line: int | None
    start_column: int | None
    end_line: int | None
    end_column: int | None
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SemanticOperation:
    operation_seq: int
    operation_type: str
    target_type: str | None
    target_name: str | None
    method_name: str | None
    condition_text: str | None
    input_mappings: tuple[dict[str, Any], ...] = ()
    output_mappings: tuple[dict[str, Any], ...] = ()
    attributes: dict[str, Any] = field(default_factory=dict)
    source_line: int | None = None
    source_column: int | None = None


@dataclass(frozen=True)
class CallGraphNode:
    node_key: str
    node_type: str
    object_name: str
    method_name: str | None
    dynamic_target: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CallGraphEdge:
    source_node_key: str
    target_node_key: str
    edge_type: str
    condition_text: str | None = None
    input_mappings: tuple[dict[str, Any], ...] = ()
    output_mappings: tuple[dict[str, Any], ...] = ()
    evidence: tuple[dict[str, Any], ...] = ()
    dynamic_target: bool = False


@dataclass(frozen=True)
class ScriptUnit:
    script_name: str
    method_name: str | None
    language: str | None
    source_code: str
    start_line: int | None = None
    end_line: int | None = None
    ast_nodes: tuple[AstNode, ...] = ()
    operations: tuple[SemanticOperation, ...] = ()
    call_nodes: tuple[CallGraphNode, ...] = ()
    call_edges: tuple[CallGraphEdge, ...] = ()


@dataclass(frozen=True)
class SchemaCandidate:
    source_type: str
    source_name: str
    table_name: str | None
    entity_name: str | None
    field_mappings: tuple[dict[str, Any], ...]
    confidence: float


@dataclass(frozen=True)
class ParseOutcome:
    status: str
    usage_status: str
    scripts: tuple[ScriptUnit, ...] = ()
    call_nodes: tuple[CallGraphNode, ...] = ()
    call_edges: tuple[CallGraphEdge, ...] = ()
    workflow_graph: dict[str, Any] | None = None
    mermaid_text: str | None = None
    schema_candidates: tuple[SchemaCandidate, ...] = ()
    diagnostics: tuple[ParseDiagnostic, ...] = ()
