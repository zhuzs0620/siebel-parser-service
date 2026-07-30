"""Publish parser outcomes as versioned unified Code IR contracts.

This module deliberately contains no database code.  It is the anti-corruption
layer between Siebel-specific parsing models and the platform-wide trace model.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote

from .models import CallGraphEdge, ParseOutcome, SemanticOperation, TaskContext

CONTRACT_VERSION = "1.0.0"


@dataclass(frozen=True)
class CodeElementRecord:
    node: dict[str, Any]
    element_type: str
    qualified_name: str
    language: str
    source_object_ref: str
    start_line: int | None = None
    end_line: int | None = None
    signature: dict[str, Any] | None = None


@dataclass(frozen=True)
class SemanticFactRecord:
    owner_version_id: str
    fact: dict[str, Any]


@dataclass(frozen=True)
class TracePublication:
    package: dict[str, Any]
    code_elements: tuple[CodeElementRecord, ...]
    semantic_facts: tuple[SemanticFactRecord, ...]
    package_hash: str


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: Any) -> str:
    serialized = value if isinstance(value, str) else _canonical_json(value)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _safe_segment(value: str) -> str:
    return quote(value.strip(), safe="-._~")


def _logical_id(*parts: str) -> str:
    logical_id = ":".join(_safe_segment(part) for part in parts if part)
    if len(logical_id) <= 255:
        return logical_id
    suffix = _sha256(logical_id)[:24]
    return f"{logical_id[:230]}:{suffix}"


def _source_hash(context: TaskContext) -> str:
    if context.source_hash:
        return context.source_hash
    return _sha256(context.raw_content or _canonical_json(context.metadata))


def _provenance(
    context: TaskContext,
    parser_version: str,
    *,
    symbol: str,
    line_start: int | None = None,
    line_end: int | None = None,
) -> dict[str, Any]:
    location: dict[str, Any] = {
        "symbol": symbol,
        "sourceObjectKey": f"{context.object_type}:{context.object_name}",
    }
    if line_start and line_start > 0:
        location["lineStart"] = line_start
    if line_end and line_end > 0:
        location["lineEnd"] = line_end
    return {
        "sourceUri": (
            f"sif://{_safe_segment(context.object_type)}/"
            f"{_safe_segment(context.object_name)}"
        ),
        "sourceRevision": context.object_revision_id,
        "contentHash": f"sha256:{_source_hash(context)}",
        "sourceRole": "primary",
        "extractionMethod": "deterministic",
        "parserId": "siebel-parser-service",
        "parserVersion": parser_version,
        "locations": [location],
    }


def _operation_dict(operation: SemanticOperation) -> dict[str, Any]:
    return {
        "operationSeq": operation.operation_seq,
        "operationType": operation.operation_type,
        "targetType": operation.target_type,
        "targetName": operation.target_name,
        "methodName": operation.method_name,
        "condition": operation.condition_text,
        "inputMappings": list(operation.input_mappings),
        "outputMappings": list(operation.output_mappings),
        "attributes": operation.attributes,
        "sourceLine": operation.source_line,
        "sourceColumn": operation.source_column,
    }


def _comparison_mappings(values: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = (
        "name", "property_name", "propertyName", "input_argument", "inputArgument",
        "output_argument", "outputArgument", "type", "value", "kind",
    )
    result = []
    for mapping in values:
        normalized = {key: mapping[key] for key in keys if mapping.get(key) is not None}
        if normalized:
            result.append(normalized)
    return result


def _operation_comparison_value(operation: SemanticOperation) -> dict[str, Any]:
    return {
        "targetType": operation.target_type,
        "targetName": operation.target_name,
        "methodName": operation.method_name,
        "inputMappings": _comparison_mappings(operation.input_mappings),
        "outputMappings": _comparison_mappings(operation.output_mappings),
        "attributes": {
            key: value
            for key, value in operation.attributes.items()
            if key in {"property_name", "error_text"} and value is not None
        },
    }


def _code_node(
    *,
    namespace: str,
    logical_id: str,
    title: str,
    parser_version: str,
    approved: bool,
    provenance: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    material = {
        "namespace": namespace,
        "logicalId": logical_id,
        "kind": "code_element",
        "title": title,
        "payload": payload,
        "provenance": [provenance],
    }
    content_hash = _sha256(material)
    return {
        "schemaVersion": "1.0",
        "namespace": namespace,
        "logicalId": logical_id,
        "versionId": f"{logical_id}@sha256:{content_hash}",
        "kind": "code_element",
        "title": title,
        "lifecycle": {
            "status": "approved" if approved else "candidate",
            "version": parser_version,
        },
        "provenance": [provenance],
        "payload": payload,
    }


def _operator_for_operation(operation_type: str) -> str:
    if operation_type in {"RUN_WORKFLOW", "INVOKE_BUSINESS_SERVICE", "INVOKE_BUSINESS_COMPONENT_METHOD"}:
        return "invokes"
    if operation_type in {
        "READ_PROPERTY",
        "PREPARE_QUERY",
        "SET_SEARCH_SPEC",
        "SET_SEARCH_EXPRESSION",
        "QUERY_BUSINESS_COMPONENT",
        "NAVIGATE_FIRST_RECORD",
        "NAVIGATE_NEXT_RECORD",
        "READ_FIELD",
        "ACTIVATE_FIELD",
    }:
        return "reads"
    if operation_type in {
        "WRITE_PROPERTY",
        "INSERT_BUSINESS_COMPONENT",
        "WRITE_FIELD",
        "PERSIST_BUSINESS_COMPONENT",
        "DELETE_BUSINESS_COMPONENT",
    }:
        return "writes"
    return "exists"


def _semantic_fact(
    *,
    owner_version_id: str,
    subject: str,
    fact_type: str,
    property_name: str,
    condition: str | None,
    operator: str,
    value: Any,
    source_node: str,
    provenance: dict[str, Any],
) -> SemanticFactRecord:
    comparison_material = {
        "subject": subject,
        "factType": fact_type,
        "property": property_name,
        "condition": (condition or "").strip(),
        "operator": operator,
        "value": value,
    }
    normalization_key = _sha256("|".join((
        subject,
        fact_type,
        property_name,
        (condition or "").strip(),
        operator.upper(),
    )))
    return SemanticFactRecord(
        owner_version_id=owner_version_id,
        fact={
            **comparison_material,
            "unit": None,
            "sourceNode": source_node,
            "provenance": [provenance],
            "contextVersionIds": [owner_version_id],
            "normalizationKey": normalization_key,
        },
    )


def _edge_relation(edge: CallGraphEdge) -> str:
    if edge.edge_type == "TRANSITIONS_TO":
        return "transitionsTo"
    if edge.edge_type == "CONTAINS_STEP":
        return "contains"
    return "calls"


def build_trace_publication(
    context: TaskContext,
    outcome: ParseOutcome,
    *,
    result_id: str,
    project_id: str,
    namespace: str,
    parser_version: str,
) -> TracePublication:
    """Create a deterministic, content-addressed Code IR publication."""
    approved = outcome.status == "SUCCESS" and outcome.usage_status == "READY"
    source_object_ref = f"{context.object_type}:{context.object_name}"
    root_logical_id = _logical_id("siebel", context.object_type, context.object_name)
    root_language = "Siebel Workflow XML" if context.object_type == "WORKFLOW" else "Siebel Metadata XML"
    root_kind = "workflow" if context.object_type == "WORKFLOW" else "object"
    root_element_type = {
        "WORKFLOW": "WORKFLOW",
        "BS": "SERVICE",
    }.get(context.object_type, "OBJECT")
    root_operations = [
        _operation_dict(operation)
        for script in outcome.scripts
        for operation in script.operations
    ]
    root_provenance = _provenance(
        context,
        parser_version,
        symbol=context.object_name,
    )
    root_payload = {
        "platform": "siebel",
        "symbolKind": root_kind,
        "repository": None,
        "language": root_language,
        "revision": context.object_revision_id,
        "symbols": [context.object_name],
        "symbolFingerprint": f"sha256:{_source_hash(context)}",
        "sourceObjectKey": source_object_ref,
        "parserResultId": result_id,
        "operationIr": root_operations,
    }
    root_node = _code_node(
        namespace=namespace,
        logical_id=root_logical_id,
        title=context.object_name,
        parser_version=parser_version,
        approved=approved,
        provenance=root_provenance,
        payload=root_payload,
    )
    elements: list[CodeElementRecord] = [
        CodeElementRecord(
            node=root_node,
            element_type=root_element_type,
            qualified_name=context.object_name,
            language=root_language,
            source_object_ref=source_object_ref,
            signature={
                "objectType": context.object_type,
                "objectIdentityId": context.object_identity_id,
                "objectRevisionId": context.object_revision_id,
            },
        )
    ]
    facts: list[SemanticFactRecord] = []
    graph_source_versions: dict[str, str] = {}
    workflow_step_versions: dict[str, str] = {}

    for script in outcome.scripts:
        symbol = script.method_name or script.script_name
        logical_id = _logical_id(
            "siebel",
            context.object_type,
            context.object_name,
            "method" if script.method_name else "script",
            symbol,
        )
        operations = [_operation_dict(operation) for operation in script.operations]
        provenance = _provenance(
            context,
            parser_version,
            symbol=symbol,
            line_start=script.start_line,
            line_end=script.end_line,
        )
        payload = {
            "platform": "siebel",
            "symbolKind": "method" if script.method_name else "operation",
            "repository": None,
            "language": script.language or "Siebel eScript",
            "revision": context.object_revision_id,
            "symbols": [symbol],
            "symbolFingerprint": f"sha256:{_sha256(script.source_code)}",
            "sourceObjectKey": source_object_ref,
            "parserResultId": result_id,
            "operationIr": operations,
        }
        node = _code_node(
            namespace=namespace,
            logical_id=logical_id,
            title=f"{context.object_name}.{symbol}",
            parser_version=parser_version,
            approved=approved,
            provenance=provenance,
            payload=payload,
        )
        elements.append(CodeElementRecord(
            node=node,
            element_type="METHOD" if script.method_name else "SCRIPT_UNIT",
            qualified_name=f"{context.object_name}.{symbol}",
            language=script.language or "Siebel eScript",
            source_object_ref=source_object_ref,
            start_line=script.start_line,
            end_line=script.end_line,
            signature={"scriptName": script.script_name, "methodName": script.method_name},
        ))
        for call_node in script.call_nodes:
            if (
                call_node.object_name == context.object_name
                and (call_node.method_name is None or call_node.method_name == script.method_name)
            ):
                graph_source_versions[call_node.node_key] = node["versionId"]
        for operation in script.operations:
            value = _operation_comparison_value(operation)
            fact_subject = (
                f"{operation.target_type}:{operation.target_name}"
                if operation.target_type and operation.target_name
                else source_object_ref
            )
            property_name = (
                str(operation.attributes.get("property_name") or "").strip()
                or operation.method_name
                or operation.operation_type
            )
            facts.append(_semantic_fact(
                owner_version_id=node["versionId"],
                subject=fact_subject,
                fact_type=operation.operation_type,
                property_name=property_name,
                condition=operation.condition_text,
                operator=_operator_for_operation(operation.operation_type),
                value=value,
                source_node=logical_id,
                provenance=_provenance(
                    context,
                    parser_version,
                    symbol=symbol,
                    line_start=operation.source_line,
                    line_end=operation.source_line,
                ),
            ))

    workflow_graph = outcome.workflow_graph or {}
    for step in workflow_graph.get("nodes") or []:
        name = str(step.get("name") or "").strip()
        if not name:
            continue
        logical_id = _logical_id("siebel", "WORKFLOW", context.object_name, "step", name)
        provenance = _provenance(context, parser_version, symbol=name)
        step_operation = {
            "operationSeq": step.get("flow_order"),
            "operationType": "WORKFLOW_STEP",
            "targetType": step.get("type"),
            "targetName": step.get("business_service_name") or step.get("subprocess_name"),
            "methodName": step.get("business_service_method"),
            "condition": None,
            "inputMappings": step.get("input_arguments") or [],
            "outputMappings": step.get("output_arguments") or [],
            "attributes": {
                "workflowName": context.object_name,
                "stepName": name,
                "flowOrder": step.get("flow_order"),
                "flowDepth": step.get("flow_depth"),
                "inactive": step.get("inactive"),
            },
        }
        payload = {
            "platform": "siebel",
            "symbolKind": "step",
            "repository": None,
            "language": "Siebel Workflow XML",
            "revision": context.object_revision_id,
            "symbols": [name],
            "symbolFingerprint": f"sha256:{_sha256(step)}",
            "sourceObjectKey": source_object_ref,
            "parserResultId": result_id,
            "operationIr": [step_operation],
        }
        node = _code_node(
            namespace=namespace,
            logical_id=logical_id,
            title=f"{context.object_name} / {name}",
            parser_version=parser_version,
            approved=approved,
            provenance=provenance,
            payload=payload,
        )
        elements.append(CodeElementRecord(
            node=node,
            element_type="STEP",
            qualified_name=f"{context.object_name}/{name}",
            language="Siebel Workflow XML",
            source_object_ref=source_object_ref,
            signature={
                "stepType": step.get("type"),
                "businessService": step.get("business_service_name"),
                "businessServiceMethod": step.get("business_service_method"),
                "subprocess": step.get("subprocess_name"),
                "flowOrder": step.get("flow_order"),
            },
        ))
        workflow_step_versions[name] = node["versionId"]
        target_name = step.get("business_service_name") or step.get("subprocess_name")
        facts.append(_semantic_fact(
            owner_version_id=node["versionId"],
            subject=source_object_ref,
            fact_type="WORKFLOW_STEP",
            property_name=name,
            condition=None,
            operator="invokes" if target_name else "exists",
            value={
                "stepType": step.get("type"),
                "targetType": "BS" if step.get("business_service_name") else (
                    "WORKFLOW" if step.get("subprocess_name") else None
                ),
                "targetName": target_name,
                "targetMethod": step.get("business_service_method"),
                "inputMappings": _comparison_mappings(step.get("input_arguments") or []),
                "outputMappings": _comparison_mappings(step.get("output_arguments") or []),
            },
            source_node=logical_id,
            provenance=provenance,
        ))
        for call_node in outcome.call_nodes:
            if (
                call_node.node_type == "WORKFLOW_STEP"
                and call_node.object_name == name
                and call_node.metadata.get("workflow_name") == context.object_name
            ):
                graph_source_versions[call_node.node_key] = node["versionId"]

    for connector in workflow_graph.get("edges") or []:
        source_name = str(connector.get("from_step") or "").strip()
        target_name = str(connector.get("to_step") or "").strip()
        if not source_name or not target_name:
            continue
        owner_version_id = workflow_step_versions.get(source_name, root_node["versionId"])
        facts.append(_semantic_fact(
            owner_version_id=owner_version_id,
            subject=source_object_ref,
            fact_type="WORKFLOW_TRANSITION",
            property_name=f"{source_name}->{target_name}",
            condition=connector.get("condition") or connector.get("branch_name"),
            operator="transitions",
            value={
                "fromStep": source_name,
                "toStep": target_name,
                "branchName": connector.get("branch_name"),
                "branchType": connector.get("branch_type"),
                "criteria": connector.get("criteria") or [],
            },
            source_node=source_object_ref,
            provenance=root_provenance,
        ))

    for call_node in outcome.call_nodes:
        if call_node.object_name == context.object_name and call_node.node_type in {"WORKFLOW", "BS", "BC"}:
            graph_source_versions[call_node.node_key] = root_node["versionId"]

    candidate_edges = []
    seen_edges: set[tuple[str, str, str]] = set()
    for edge in outcome.call_edges:
        from_version_id = graph_source_versions.get(edge.source_node_key, root_node["versionId"])
        relation = _edge_relation(edge)
        key = (from_version_id, edge.target_node_key, relation)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        candidate_edges.append({
            "fromVersionId": from_version_id,
            "unresolvedToRef": edge.target_node_key,
            "relation": relation,
            "origin": "deterministic",
            "confidence": 1.0 if not edge.dynamic_target else 0.5,
            "condition": edge.condition_text,
            "inputMappings": list(edge.input_mappings),
            "outputMappings": list(edge.output_mappings),
            "evidence": list(edge.evidence),
        })

    unique_facts: dict[tuple[str, str], SemanticFactRecord] = {}
    for fact in facts:
        key = (fact.owner_version_id, fact.fact["normalizationKey"])
        unique_facts[key] = fact

    package = {
        "contractVersion": CONTRACT_VERSION,
        "projectId": project_id,
        "namespace": namespace,
        "parseResultId": result_id,
        "parser": {
            "id": "siebel-parser-service",
            "version": parser_version,
            "status": outcome.status,
            "usageStatus": outcome.usage_status,
        },
        "sourceObject": {
            "identityId": context.object_identity_id,
            "revisionId": context.object_revision_id,
            "type": context.object_type,
            "name": context.object_name,
            "contentHash": f"sha256:{_source_hash(context)}",
        },
        "codeElements": [record.node for record in elements],
        "semanticFacts": [record.fact for record in unique_facts.values()],
        "candidateEdges": candidate_edges,
        "diagnostics": [asdict(diagnostic) for diagnostic in outcome.diagnostics],
    }
    return TracePublication(
        package=package,
        code_elements=tuple(elements),
        semantic_facts=tuple(unique_facts.values()),
        package_hash=_sha256(package),
    )
