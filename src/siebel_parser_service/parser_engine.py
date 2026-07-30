import re
from collections import defaultdict, deque
from dataclasses import replace
from typing import Any
from urllib.parse import quote

from .escript.parser import EScriptParser
from .models import (
    CallGraphEdge,
    CallGraphNode,
    ParseDiagnostic,
    ParseOutcome,
    SchemaCandidate,
    ScriptUnit,
    TaskContext,
)


def _java_name(value: str) -> str:
    parts = re.findall(r"[A-Za-z0-9]+", value)
    return "".join(part[:1].upper() + part[1:] for part in parts) or "SiebelEntity"


def _mermaid_id(index: int) -> str:
    return f"N{index}"


def _graph_node_key(
    node_type: str,
    object_name: str,
    method_name: str | None = None,
    revision_id: str | None = None,
) -> str:
    key = f"{node_type}:{quote(object_name, safe='-._~')}"
    if method_name:
        key += f":{quote(method_name, safe='-._~')}"
    return f"{key}@{revision_id}" if revision_id else key


def _criteria_text(criteria: list[dict[str, Any]]) -> str | None:
    expressions = []
    for criterion in criteria:
        values = [str(value.get("value")) for value in criterion.get("values") or [] if value.get("value")]
        expression = " ".join(filter(None, [
            criterion.get("property_name"),
            criterion.get("operation"),
            ", ".join(values),
        ]))
        if expression:
            expressions.append(expression)
    return " AND ".join(expressions) or None


def _ordered_workflow_steps(
    steps: list[dict[str, Any]],
    connectors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return a deterministic control-flow order while preserving every step."""
    named_steps: dict[str, dict[str, Any]] = {}
    for step in steps:
        name = step.get("name")
        if isinstance(name, str) and name:
            named_steps[name] = step
    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming_count = {name: 0 for name in named_steps}
    for connector in connectors:
        source = connector.get("from_step")
        target = connector.get("to_step")
        if (
            isinstance(source, str)
            and isinstance(target, str)
            and source in named_steps
            and target in named_steps
        ):
            outgoing[source].append(target)
            incoming_count[target] += 1

    starts = [
        name for name, step in named_steps.items()
        if str(step.get("type") or "").upper() == "START"
    ]
    if not starts:
        starts = [name for name in named_steps if incoming_count[name] == 0]
    if not starts and named_steps:
        starts = [next(iter(named_steps))]

    queue = deque((name, 0) for name in starts)
    visited: set[str] = set()
    ordered_names: list[tuple[str, int]] = []
    while queue:
        name, depth = queue.popleft()
        if name in visited:
            continue
        visited.add(name)
        ordered_names.append((name, depth))
        queue.extend((target, depth + 1) for target in outgoing.get(name, []))

    # Disconnected/deactivated steps remain inspectable after the reachable flow.
    for name in named_steps:
        if name not in visited:
            ordered_names.append((name, -1))

    result = []
    for index, (name, depth) in enumerate(ordered_names, start=1):
        result.append({**named_steps[name], "flow_order": index, "flow_depth": depth})
    return result


def _mermaid_text(value: Any) -> str:
    return str(value or "").replace("\\", "\\\\").replace('"', "'").replace("|", "&#124;").replace("\n", " ")


def _mermaid_node(node_id: str, step: dict[str, Any]) -> str:
    name = _mermaid_text(step.get("name"))
    implementation = step.get("business_service_name") or step.get("subprocess_name")
    method = step.get("business_service_method")
    if implementation:
        prefix = "子流程: " if step.get("subprocess_name") and not step.get("business_service_name") else ""
        name += f"<br/>{prefix}{_mermaid_text(implementation)}"
        if method:
            name += f".{_mermaid_text(method)}"

    step_type = str(step.get("type") or "TASK").upper()
    if step_type in {"START", "END", "STOP"}:
        return f'    {node_id}(["{name}"])'
    if step_type in {"DECISION_POINT", "DECISION", "CONDITION"}:
        return f'    {node_id}{{"{name}"}}'
    if step_type in {"SUB_PROCESS", "SUBPROCESS"}:
        return f'    {node_id}[["{name}"]]'
    return f'    {node_id}["{name}"]'


def _workflow_outcome(context: TaskContext) -> ParseOutcome:
    source_steps = context.metadata.get("steps") or []
    connectors = [
        {
            **connector,
            "condition": connector.get("condition") or _criteria_text(connector.get("criteria") or []),
        }
        for connector in (context.metadata.get("connectors") or [])
    ]
    steps = _ordered_workflow_steps(source_steps, connectors)
    node_ids = {
        step.get("name"): _mermaid_id(index)
        for index, step in enumerate(steps)
        if step.get("name")
    }
    mermaid = ["flowchart TD"]
    call_nodes: dict[str, CallGraphNode] = {}
    call_edges: dict[tuple[str, str, str], CallGraphEdge] = {}
    workflow_key = _graph_node_key(
        "WORKFLOW", context.object_name, revision_id=context.object_revision_id
    )
    call_nodes[workflow_key] = CallGraphNode(
        node_key=workflow_key,
        node_type="WORKFLOW",
        object_name=context.object_name,
        method_name=None,
        metadata={
            "object_revision_id": context.object_revision_id,
            "process_properties": context.metadata.get("properties") or [],
        },
    )
    for step in steps:
        name = step.get("name")
        if name:
            mermaid.append(_mermaid_node(node_ids[name], step))
            step_key = _graph_node_key(
                "WORKFLOW_STEP",
                f"{context.object_name}/{name}",
                revision_id=context.object_revision_id,
            )
            input_mappings = tuple(step.get("input_arguments") or [])
            output_mappings = tuple(step.get("output_arguments") or [])
            call_nodes[step_key] = CallGraphNode(
                node_key=step_key,
                node_type="WORKFLOW_STEP",
                object_name=name,
                method_name=None,
                metadata={
                    "workflow_name": context.object_name,
                    "step_type": step.get("type"),
                    "inactive": step.get("inactive"),
                    "business_service_name": step.get("business_service_name"),
                    "business_service_method": step.get("business_service_method"),
                    "subprocess_name": step.get("subprocess_name"),
                    "flow_order": step.get("flow_order"),
                    "flow_depth": step.get("flow_depth"),
                    "input_arguments": list(input_mappings),
                    "output_arguments": list(output_mappings),
                },
            )
            call_edges[(workflow_key, step_key, "CONTAINS_STEP")] = CallGraphEdge(
                source_node_key=workflow_key,
                target_node_key=step_key,
                edge_type="CONTAINS_STEP",
                evidence=({"workflow_name": context.object_name, "step_name": name},),
            )

            target_name = step.get("business_service_name")
            target_method = step.get("business_service_method")
            target_type = "BS_METHOD" if target_method else "BS"
            edge_type = "INVOKES_BUSINESS_SERVICE"
            if not target_name and step.get("subprocess_name"):
                target_name = step.get("subprocess_name")
                target_method = None
                target_type = "WORKFLOW"
                edge_type = "RUNS_SUBPROCESS"
            if target_name:
                target_key = _graph_node_key(target_type, target_name, target_method)
                call_nodes[target_key] = CallGraphNode(
                    node_key=target_key,
                    node_type=target_type,
                    object_name=target_name,
                    method_name=target_method,
                    metadata={"resolution_status": "UNRESOLVED"},
                )
                call_edges[(step_key, target_key, edge_type)] = CallGraphEdge(
                    source_node_key=step_key,
                    target_node_key=target_key,
                    edge_type=edge_type,
                    input_mappings=input_mappings,
                    output_mappings=output_mappings,
                    evidence=({
                        "workflow_name": context.object_name,
                        "step_name": name,
                        "step_type": step.get("type"),
                    },),
                )
    for connector in connectors:
        source = node_ids.get(connector.get("from_step"))
        target = node_ids.get(connector.get("to_step"))
        if not source or not target:
            continue
        condition = _mermaid_text(connector.get("condition") or connector.get("branch_name"))
        edge_label = f'|"{condition}"|' if condition else ""
        mermaid.append(f"    {source} -->{edge_label} {target}")
        source_key = _graph_node_key(
            "WORKFLOW_STEP",
            f"{context.object_name}/{connector.get('from_step')}",
            revision_id=context.object_revision_id,
        )
        target_key = _graph_node_key(
            "WORKFLOW_STEP",
            f"{context.object_name}/{connector.get('to_step')}",
            revision_id=context.object_revision_id,
        )
        call_edges[(source_key, target_key, "TRANSITIONS_TO")] = CallGraphEdge(
            source_node_key=source_key,
            target_node_key=target_key,
            edge_type="TRANSITIONS_TO",
            condition_text=connector.get("condition") or connector.get("branch_name"),
            evidence=({
                "workflow_name": context.object_name,
                "branch_name": connector.get("branch_name"),
                "branch_type": connector.get("branch_type"),
                "criteria": connector.get("criteria") or [],
            },),
        )

    mermaid.extend([
        "    classDef startEnd fill:#ecf5ff,stroke:#409eff,color:#303133,stroke-width:2px",
        "    classDef decision fill:#fdf6ec,stroke:#e6a23c,color:#303133,stroke-width:2px",
        "    classDef service fill:#f0f9eb,stroke:#67c23a,color:#303133",
    ])
    start_end_ids = [
        node_ids[step["name"]] for step in steps
        if str(step.get("type") or "").upper() in {"START", "END", "STOP"}
    ]
    decision_ids = [
        node_ids[step["name"]] for step in steps
        if str(step.get("type") or "").upper() in {"DECISION_POINT", "DECISION", "CONDITION"}
    ]
    service_ids = [
        node_ids[step["name"]] for step in steps
        if step.get("business_service_name") or step.get("subprocess_name")
    ]
    if start_end_ids:
        mermaid.append(f"    class {','.join(start_end_ids)} startEnd")
    if decision_ids:
        mermaid.append(f"    class {','.join(decision_ids)} decision")
    if service_ids:
        mermaid.append(f"    class {','.join(service_ids)} service")

    diagnostics = []
    if not steps:
        diagnostics.append(ParseDiagnostic(
            severity="WARNING",
            code="WORKFLOW_STEPS_MISSING",
            category="WORKFLOW",
            message="Workflow 快照中没有识别到 Step，无法构建完整控制流。",
        ))
    elif len(steps) > 1 and not connectors:
        diagnostics.append(ParseDiagnostic(
            severity="WARNING",
            code="WORKFLOW_CONNECTORS_MISSING",
            category="WORKFLOW",
            message="识别到多个 Step，但没有识别到 Connector，步骤顺序需要人工确认。",
        ))

    partial = bool(diagnostics)
    return ParseOutcome(
        status="PARTIAL_SUCCESS" if partial else "SUCCESS",
        usage_status="REVIEW_REQUIRED" if partial else "READY",
        call_nodes=tuple(call_nodes.values()),
        call_edges=tuple(call_edges.values()),
        workflow_graph={
            "workflow_name": context.object_name,
            "properties": context.metadata.get("properties") or [],
            "nodes": steps,
            "edges": connectors,
        },
        mermaid_text="\n".join(mermaid),
        diagnostics=tuple(diagnostics),
    )


def _bs_outcome(context: TaskContext, escript_parser: EScriptParser) -> ParseOutcome:
    source_scripts = [
        script for script in (context.metadata.get("scripts") or []) if script.get("code")
    ]
    methods = context.metadata.get("methods") or []
    method_lookup = {method.get("name"): method for method in methods if method.get("name")}
    declared_method_names = list(method_lookup)
    for script in source_scripts:
        method_name = script.get("method_name") or script.get("name")
        if method_name and method_name not in declared_method_names:
            declared_method_names.append(method_name)

    bs_key = _graph_node_key("BS", context.object_name, revision_id=context.object_revision_id)
    call_nodes: dict[str, CallGraphNode] = {
        bs_key: CallGraphNode(
            node_key=bs_key,
            node_type="BS",
            object_name=context.object_name,
            method_name=None,
            metadata={"object_revision_id": context.object_revision_id},
        )
    }
    call_edges: dict[tuple[str, str, str], CallGraphEdge] = {}
    for method_name in declared_method_names:
        method = method_lookup.get(method_name) or {"name": method_name, "arguments": []}
        arguments = method.get("arguments") or []
        input_arguments = tuple(
            argument for argument in arguments if str(argument.get("type") or "").lower() != "output"
        )
        output_arguments = tuple(
            argument for argument in arguments if str(argument.get("type") or "").lower() == "output"
        )
        method_key = _graph_node_key(
            "BS_METHOD", context.object_name, method_name, context.object_revision_id
        )
        call_nodes[method_key] = CallGraphNode(
            node_key=method_key,
            node_type="BS_METHOD",
            object_name=context.object_name,
            method_name=method_name,
            metadata={
                "object_revision_id": context.object_revision_id,
                "arguments": arguments,
                "input_arguments": list(input_arguments),
                "output_arguments": list(output_arguments),
            },
        )
        call_edges[(bs_key, method_key, "DECLARES_METHOD")] = CallGraphEdge(
            source_node_key=bs_key,
            target_node_key=method_key,
            edge_type="DECLARES_METHOD",
            input_mappings=input_arguments,
            output_mappings=output_arguments,
        )

    if not source_scripts:
        return ParseOutcome(
            status="SUCCESS",
            usage_status="READY",
            call_nodes=tuple(call_nodes.values()),
            call_edges=tuple(call_edges.values()),
        )

    scripts = []
    diagnostics = []
    requires_review = False
    for script in source_scripts:
        script_name = script.get("name") or context.object_name
        method_name = script.get("method_name") or script_name
        language = (script.get("language") or context.metadata.get("script_language") or "JS").upper()
        source_code = script.get("code") or ""
        if language not in {"JS", "JAVASCRIPT", "ESCRIPT"}:
            requires_review = True
            diagnostics.append(ParseDiagnostic(
                severity="WARNING",
                code="ESCRIPT_LANGUAGE_UNSUPPORTED",
                category="ESCRIPT",
                message=f"脚本 {script_name} 使用 {language}，当前 ANTLR eScript 解析器未处理该语言。",
                details={"script_name": script_name, "language": language},
            ))
            scripts.append(ScriptUnit(
                script_name=script_name,
                method_name=method_name,
                language=language,
                source_code=source_code,
                start_line=script.get("start_line"),
                end_line=script.get("end_line"),
            ))
            continue

        try:
            parsed = escript_parser.parse(
                source_code,
                context.object_name,
                method_name,
                context.object_revision_id,
            )
        except Exception as error:
            requires_review = True
            diagnostics.append(ParseDiagnostic(
                severity="ERROR",
                code="ESCRIPT_PARSER_FAILED",
                category="ESCRIPT",
                message=f"脚本 {script_name} 解析失败，源码已保留：{type(error).__name__}: {error}",
                details={
                    "script_name": script_name,
                    "error_type": type(error).__name__,
                },
            ))
            scripts.append(ScriptUnit(
                script_name=script_name,
                method_name=method_name,
                language=language,
                source_code=source_code,
                start_line=script.get("start_line"),
                end_line=script.get("end_line"),
            ))
            continue
        if parsed.syntax_issues:
            requires_review = True
            for issue in parsed.syntax_issues[:50]:
                diagnostics.append(ParseDiagnostic(
                    severity="WARNING",
                    code="ESCRIPT_SYNTAX_RECOVERED",
                    category="ESCRIPT",
                    message=(
                        f"脚本 {script_name} 第 {issue.line} 行第 {issue.column} 列："
                        f"{issue.message}"
                    ),
                    details={
                        "script_name": script_name,
                        "line": issue.line,
                        "column": issue.column,
                        "offending_symbol": issue.offending_symbol,
                    },
                ))
            if len(parsed.syntax_issues) > 50:
                diagnostics.append(ParseDiagnostic(
                    severity="WARNING",
                    code="ESCRIPT_SYNTAX_DIAGNOSTICS_TRUNCATED",
                    category="ESCRIPT",
                    message=f"脚本 {script_name} 的语法诊断仅保留前 50 条。",
                    details={"total": len(parsed.syntax_issues)},
                ))

        dynamic_edges = [edge for edge in parsed.call_edges if edge.dynamic_target]
        if dynamic_edges:
            requires_review = True
            diagnostics.append(ParseDiagnostic(
                severity="WARNING",
                code="DYNAMIC_CALL_TARGET",
                category="SEMANTIC",
                message=f"脚本 {script_name} 存在 {len(dynamic_edges)} 个动态调用目标，需要人工确认。",
                details={
                    "script_name": script_name,
                    "target_node_keys": [edge.target_node_key for edge in dynamic_edges[:20]],
                },
            ))

        method = method_lookup.get(method_name) or {"arguments": []}
        method_arguments = method.get("arguments") or []
        parsed_call_nodes = tuple(
            replace(node, metadata={
                **node.metadata,
                "arguments": method_arguments,
                "input_arguments": [
                    argument for argument in method_arguments
                    if str(argument.get("type") or "").lower() != "output"
                ],
                "output_arguments": [
                    argument for argument in method_arguments
                    if str(argument.get("type") or "").lower() == "output"
                ],
            }) if node.node_type == "BS_METHOD" and node.object_name == context.object_name
            else node
            for node in parsed.call_nodes
        )
        scripts.append(ScriptUnit(
            script_name=script_name,
            method_name=method_name,
            language=language,
            source_code=source_code,
            start_line=script.get("start_line"),
            end_line=script.get("end_line"),
            ast_nodes=parsed.ast_nodes,
            operations=parsed.operations,
            call_nodes=parsed_call_nodes,
            call_edges=parsed.call_edges,
        ))

    return ParseOutcome(
        status="PARTIAL_SUCCESS" if requires_review else "SUCCESS",
        usage_status="REVIEW_REQUIRED" if requires_review else "READY",
        scripts=tuple(scripts),
        call_nodes=tuple(call_nodes.values()),
        call_edges=tuple(call_edges.values()),
        diagnostics=tuple(diagnostics),
    )


def _schema_outcome(context: TaskContext) -> ParseOutcome:
    metadata = context.metadata
    attributes: dict[str, Any] = metadata.get("attributes") or {}
    fields = metadata.get("fields") or metadata.get("columns") or []
    table_name = metadata.get("table_name") or attributes.get("table")
    diagnostics = []
    if context.object_type in {"BC", "TABLE"} and not fields:
        diagnostics.append(ParseDiagnostic(
            severity="WARNING",
            code="SCHEMA_FIELDS_MISSING",
            category="SCHEMA",
            message="对象已建立版本快照，但没有识别到字段/列定义。",
        ))
    candidate = SchemaCandidate(
        source_type=context.object_type,
        source_name=context.object_name,
        table_name=table_name or (context.object_name if context.object_type == "TABLE" else None),
        entity_name=_java_name(context.object_name),
        field_mappings=tuple(fields),
        confidence=0.9 if fields else 0.5,
    )
    partial = bool(diagnostics)
    call_nodes = []
    call_edges = []
    source_key = _graph_node_key(
        context.object_type, context.object_name, revision_id=context.object_revision_id
    )
    call_nodes.append(CallGraphNode(
        node_key=source_key,
        node_type=context.object_type,
        object_name=context.object_name,
        method_name=None,
        metadata={"object_revision_id": context.object_revision_id},
    ))
    if table_name:
        table_key = _graph_node_key("TABLE", table_name)
        call_nodes.append(CallGraphNode(
            node_key=table_key,
            node_type="TABLE",
            object_name=table_name,
            method_name=None,
            metadata={"resolution_status": "UNRESOLVED"},
        ))
        call_edges.append(CallGraphEdge(
            source_node_key=source_key,
            target_node_key=table_key,
            edge_type="MAPS_TO_TABLE",
            output_mappings=tuple(fields),
            evidence=({"source_type": context.object_type, "source_name": context.object_name},),
        ))
    for component in metadata.get("components") or []:
        business_component = component.get("business_component")
        if not business_component:
            continue
        component_key = _graph_node_key("BC", business_component)
        call_nodes.append(CallGraphNode(
            node_key=component_key,
            node_type="BC",
            object_name=business_component,
            method_name=None,
            metadata={"resolution_status": "UNRESOLVED"},
        ))
        call_edges.append(CallGraphEdge(
            source_node_key=source_key,
            target_node_key=component_key,
            edge_type="USES_BUSINESS_COMPONENT",
            output_mappings=tuple(component.get("fields") or []),
            evidence=({"integration_component": component.get("name")},),
        ))
    return ParseOutcome(
        status="PARTIAL_SUCCESS" if partial else "SUCCESS",
        usage_status="REVIEW_REQUIRED" if partial else "READY",
        call_nodes=tuple(call_nodes),
        call_edges=tuple(call_edges),
        schema_candidates=(candidate,),
        diagnostics=tuple(diagnostics),
    )


class ParserEngine:
    """Deterministic Siebel metadata and eScript structure parser."""

    def __init__(self, escript_parser: EScriptParser | None = None) -> None:
        self.escript_parser = escript_parser or EScriptParser()

    def parse(self, context: TaskContext) -> ParseOutcome:
        if context.object_type == "WORKFLOW":
            return _workflow_outcome(context)
        if context.object_type == "BS":
            return _bs_outcome(context, self.escript_parser)
        if context.object_type in {"BC", "TABLE", "INTEGRATION_OBJECT"}:
            return _schema_outcome(context)
        return ParseOutcome(
            status="PARTIAL_SUCCESS",
            usage_status="REVIEW_REQUIRED",
            diagnostics=(ParseDiagnostic(
                severity="WARNING",
                code="TYPE_SPECIFIC_SEMANTICS_PENDING",
                category=context.object_type,
                message=(
                    f"{context.object_type} 的身份、revision 和 XML 元数据已结构化落库；"
                    "类型专用调用语义尚未完成，需审核后才能作为代码生成上下文。"
                ),
            ),),
        )
