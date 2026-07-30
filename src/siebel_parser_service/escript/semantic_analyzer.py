import json
from dataclasses import dataclass, replace
from urllib.parse import quote

from antlr4 import ParseTreeWalker  # type: ignore[import-untyped]

from ..models import CallGraphEdge, CallGraphNode, SemanticOperation
from .generated.JavaScriptParser import JavaScriptParser
from .generated.JavaScriptParserListener import JavaScriptParserListener


@dataclass(frozen=True)
class _ExpressionValue:
    kind: str
    name: str | None = None
    receiver: "_ExpressionValue | None" = None
    member: str | None = None
    symbol_name: str | None = None
    source_text: str | None = None


def _decode_string(value: str) -> str | None:
    if len(value) < 2 or value[0] not in {'"', "'"} or value[-1] != value[0]:
        return None
    if value[0] == '"':
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            pass
    body = value[1:-1]
    return (
        body.replace(r"\\", "\\")
        .replace(r"\'", "'")
        .replace(r'\"', '"')
        .replace(r"\r", "\r")
        .replace(r"\n", "\n")
        .replace(r"\t", "\t")
    )


def _node_key(node_type: str, object_name: str, method_name: str | None = None) -> str:
    key = f"{node_type}:{quote(object_name, safe='-._~')}"
    if method_name:
        key += f":{quote(method_name, safe='-._~')}"
    return key


class _SemanticListener(JavaScriptParserListener):
    def __init__(self, object_name: str, method_name: str, object_revision_id: str) -> None:
        self.object_name = object_name
        self.method_name = method_name
        self.object_revision_id = object_revision_id
        self.values: dict[int, _ExpressionValue] = {}
        self.symbols: dict[str, _ExpressionValue] = {}
        self.property_values: dict[str, dict[str, str]] = {}
        self.with_stack: list[_ExpressionValue] = []
        self.condition_stack: list[str] = []
        self.operations: list[SemanticOperation] = []
        self.call_nodes: dict[str, CallGraphNode] = {}
        self.call_edges: dict[tuple[str, str, str], CallGraphEdge] = {}
        self.source_node_key = (
            _node_key("BS_METHOD", object_name, method_name) + f"@{object_revision_id}"
        )
        self.call_nodes[self.source_node_key] = CallGraphNode(
            node_key=self.source_node_key,
            node_type="BS_METHOD",
            object_name=object_name,
            method_name=method_name,
            metadata={"object_revision_id": object_revision_id},
        )

    def _identifier_value(self, name: str) -> _ExpressionValue:
        known = self.symbols.get(name)
        if known is not None:
            return replace(known, symbol_name=name, source_text=name)
        lowered = name.lower()
        if lowered in {"inputs", "outputs"} or lowered.startswith(("ps", "input", "output")):
            return _ExpressionValue("PROPERTY_SET", name=name, symbol_name=name, source_text=name)
        return _ExpressionValue("IDENTIFIER", name=name, symbol_name=name, source_text=name)

    def _value(self, context) -> _ExpressionValue:
        if context is None:
            return _ExpressionValue("UNKNOWN")
        cached = self.values.get(id(context))
        if cached is not None:
            return cached
        text = context.getText()
        constant = _decode_string(text)
        if constant is not None:
            return _ExpressionValue("CONSTANT", name=constant, source_text=text)
        if text.isidentifier():
            return self._identifier_value(text)
        return _ExpressionValue("UNKNOWN", source_text=text)

    def _argument_values(self, context: JavaScriptParser.ArgumentsContext) -> list[_ExpressionValue]:
        values = []
        for argument in context.argument():
            expression = argument.singleExpression()
            if expression is not None:
                values.append(self._value(expression))
            elif argument.identifier() is not None:
                values.append(self._identifier_value(argument.identifier().getText()))
        return values

    @staticmethod
    def _constant(arguments: list[_ExpressionValue], index: int) -> str | None:
        if index >= len(arguments):
            return None
        value = arguments[index]
        return value.name if value.kind == "CONSTANT" else None

    def _add_operation(
        self,
        context,
        operation_type: str,
        target_type: str | None = None,
        target_name: str | None = None,
        method_name: str | None = None,
        arguments: list[_ExpressionValue] | None = None,
        attributes: dict | None = None,
    ) -> None:
        arguments = arguments or []
        self.operations.append(SemanticOperation(
            operation_seq=len(self.operations),
            operation_type=operation_type,
            target_type=target_type,
            target_name=target_name,
            method_name=method_name,
            condition_text=" && ".join(self.condition_stack) or None,
            input_mappings=self._argument_mappings(arguments),
            attributes=attributes or {},
            source_line=getattr(context.start, "line", None),
            source_column=getattr(context.start, "column", None),
        ))

    def _add_call_edge(
        self,
        context,
        target_type: str,
        target_name: str | None,
        target_method: str | None,
        edge_type: str,
        input_mappings: tuple[dict, ...] = (),
        output_mappings: tuple[dict, ...] = (),
    ) -> None:
        dynamic = not target_name
        actual_type = "DYNAMIC_TARGET" if dynamic else target_type
        actual_name = target_name or context.getText()[:255]
        target_key = _node_key(actual_type, actual_name, target_method)
        self.call_nodes[target_key] = CallGraphNode(
            node_key=target_key,
            node_type=actual_type,
            object_name=actual_name,
            method_name=target_method,
            dynamic_target=dynamic,
            metadata={"resolution_status": "DYNAMIC" if dynamic else "UNRESOLVED"},
        )
        edge_key = (self.source_node_key, target_key, edge_type)
        evidence = ({
            "line": getattr(context.start, "line", None),
            "column": getattr(context.start, "column", None),
            "text": context.getText()[:1000],
        },)
        self.call_edges[edge_key] = CallGraphEdge(
            source_node_key=self.source_node_key,
            target_node_key=target_key,
            edge_type=edge_type,
            condition_text=" && ".join(self.condition_stack) or None,
            input_mappings=input_mappings,
            output_mappings=output_mappings,
            evidence=evidence,
            dynamic_target=dynamic,
        )

    @staticmethod
    def _argument_mappings(
        arguments: list[_ExpressionValue],
        position_offset: int = 0,
    ) -> tuple[dict, ...]:
        return tuple({
            "position": index + position_offset,
            "kind": argument.kind,
            "value": argument.name,
            "source": argument.source_text,
            "symbol": argument.symbol_name,
        } for index, argument in enumerate(arguments))

    def _property(self, value: _ExpressionValue, name: str) -> str | None:
        if value.symbol_name is None:
            return None
        return self.property_values.get(value.symbol_name, {}).get(name)

    def _invoke(
        self,
        context: JavaScriptParser.ArgumentsExpressionContext,
        callee: _ExpressionValue,
        arguments: list[_ExpressionValue],
    ) -> _ExpressionValue:
        receiver = callee.receiver if callee.kind == "MEMBER" else None
        method = callee.member if callee.kind == "MEMBER" else callee.name
        if receiver is None and self.with_stack and method not in {"TheApplication"}:
            receiver = self.with_stack[-1]

        if receiver is None and method == "TheApplication":
            return _ExpressionValue("APPLICATION", name="TheApplication", source_text=context.getText())

        if receiver is not None and receiver.kind == "APPLICATION":
            target = self._constant(arguments, 0)
            if method == "GetService":
                self._add_operation(context, "RESOLVE_BUSINESS_SERVICE", "BS", target, arguments=arguments)
                self._add_call_edge(context, "BS", target, None, "RESOLVES_SERVICE")
                return _ExpressionValue("BS", name=target, source_text=context.getText())
            if method == "GetBusObject":
                self._add_operation(context, "RESOLVE_BUSINESS_OBJECT", "BO", target, arguments=arguments)
                self._add_call_edge(context, "BO", target, None, "RESOLVES_BUSINESS_OBJECT")
                return _ExpressionValue("BO", name=target, source_text=context.getText())
            if method == "NewPropertySet":
                self._add_operation(context, "CREATE_PROPERTY_SET", "PROPERTY_SET", None)
                return _ExpressionValue("PROPERTY_SET", source_text=context.getText())
            if method == "RaiseErrorText":
                error_text = self._constant(arguments, 0)
                self._add_operation(
                    context,
                    "RAISE_BUSINESS_ERROR",
                    "APPLICATION",
                    "TheApplication",
                    arguments=arguments,
                    attributes={"error_text": error_text},
                )
                return _ExpressionValue("UNKNOWN", source_text=context.getText())

        if receiver is not None and receiver.kind == "BO" and method == "GetBusComp":
            target = self._constant(arguments, 0)
            self._add_operation(context, "RESOLVE_BUSINESS_COMPONENT", "BC", target, arguments=arguments)
            self._add_call_edge(context, "BC", target, None, "ACCESSES_BUSINESS_COMPONENT")
            return _ExpressionValue("BC", name=target, source_text=context.getText())

        if method == "InvokeMethod":
            invoked_method = self._constant(arguments, 0)
            if receiver is not None and receiver.kind == "BS":
                invoke_inputs = self._argument_mappings(arguments[1:2], 1)
                invoke_outputs = self._argument_mappings(arguments[2:3], 2)
                if receiver.name == "Workflow Process Manager" and invoked_method == "RunProcess":
                    workflow_name = self._property(arguments[1], "ProcessName") if len(arguments) > 1 else None
                    self._add_operation(
                        context, "RUN_WORKFLOW", "WORKFLOW", workflow_name, invoked_method, arguments
                    )
                    self._add_call_edge(
                        context,
                        "WORKFLOW",
                        workflow_name,
                        None,
                        "RUNS_WORKFLOW",
                        invoke_inputs,
                        invoke_outputs,
                    )
                else:
                    self._add_operation(
                        context, "INVOKE_BUSINESS_SERVICE", "BS", receiver.name,
                        invoked_method, arguments,
                    )
                    self._add_call_edge(
                        context,
                        "BS",
                        receiver.name,
                        invoked_method,
                        "INVOKES_BUSINESS_SERVICE",
                        invoke_inputs,
                        invoke_outputs,
                    )
                return _ExpressionValue("UNKNOWN", source_text=context.getText())
            if receiver is not None and receiver.kind == "BC":
                self._add_operation(
                    context, "INVOKE_BUSINESS_COMPONENT_METHOD", "BC", receiver.name,
                    invoked_method, arguments,
                )
                return _ExpressionValue("UNKNOWN", source_text=context.getText())

        if method in {"GetProperty", "SetProperty"}:
            operation_type = "READ_PROPERTY" if method == "GetProperty" else "WRITE_PROPERTY"
            property_name = self._constant(arguments, 0)
            self._add_operation(
                context, operation_type, "PROPERTY_SET", receiver.symbol_name if receiver else None,
                method, arguments, {"property_name": property_name},
            )
            if method == "SetProperty" and receiver and receiver.symbol_name and property_name:
                property_value = self._constant(arguments, 1)
                if property_value is not None:
                    self.property_values.setdefault(receiver.symbol_name, {})[property_name] = property_value
            return _ExpressionValue("UNKNOWN", source_text=context.getText())

        bc_operations = {
            "ClearToQuery": "PREPARE_QUERY",
            "SetSearchSpec": "SET_SEARCH_SPEC",
            "SetSearchExpr": "SET_SEARCH_EXPRESSION",
            "ExecuteQuery": "QUERY_BUSINESS_COMPONENT",
            "FirstRecord": "NAVIGATE_FIRST_RECORD",
            "NextRecord": "NAVIGATE_NEXT_RECORD",
            "NewRecord": "INSERT_BUSINESS_COMPONENT",
            "SetFieldValue": "WRITE_FIELD",
            "WriteRecord": "PERSIST_BUSINESS_COMPONENT",
            "DeleteRecord": "DELETE_BUSINESS_COMPONENT",
            "GetFieldValue": "READ_FIELD",
            "ActivateField": "ACTIVATE_FIELD",
        }
        if method in bc_operations and receiver is not None:
            self._add_operation(
                context, bc_operations[method], "BC", receiver.name, method, arguments
            )
            return _ExpressionValue("UNKNOWN", source_text=context.getText())

        return _ExpressionValue("UNKNOWN", source_text=context.getText())

    def exitIdentifierExpression(self, context: JavaScriptParser.IdentifierExpressionContext) -> None:
        self.values[id(context)] = self._identifier_value(context.identifier().getText())

    def exitLiteralExpression(self, context: JavaScriptParser.LiteralExpressionContext) -> None:
        text = context.getText()
        constant = _decode_string(text)
        kind = "CONSTANT" if constant is not None else "LITERAL"
        self.values[id(context)] = _ExpressionValue(kind, name=constant or text, source_text=text)

    def exitMemberDotExpression(self, context: JavaScriptParser.MemberDotExpressionContext) -> None:
        self.values[id(context)] = _ExpressionValue(
            "MEMBER",
            receiver=self._value(context.singleExpression()),
            member=context.identifierName().getText(),
            source_text=context.getText(),
        )

    def exitParenthesizedExpression(
        self,
        context: JavaScriptParser.ParenthesizedExpressionContext,
    ) -> None:
        expressions = context.expressionSequence().singleExpression()
        self.values[id(context)] = self._value(expressions[0] if expressions else None)

    def exitArgumentsExpression(self, context: JavaScriptParser.ArgumentsExpressionContext) -> None:
        callee = self._value(context.singleExpression())
        arguments = self._argument_values(context.arguments())
        self.values[id(context)] = self._invoke(context, callee, arguments)

    def exitAssignmentExpression(self, context: JavaScriptParser.AssignmentExpressionContext) -> None:
        expressions = context.singleExpression()
        if len(expressions) != 2:
            return
        value = self._value(expressions[1])
        self.values[id(context)] = value
        name = expressions[0].getText()
        if name.isidentifier():
            self.symbols[name] = replace(value, symbol_name=name)

    def exitVariableDeclaration(self, context: JavaScriptParser.VariableDeclarationContext) -> None:
        name = context.assignable().getText()
        if not name.isidentifier():
            return
        value = self._value(context.singleExpression())
        self.symbols[name] = replace(value, symbol_name=name)

    def exitFormalParameterArg(self, context: JavaScriptParser.FormalParameterArgContext) -> None:
        name = context.assignable().getText()
        annotation = context.typeAnnotation()
        if name.isidentifier() and annotation is not None:
            type_name = annotation.getText().lstrip(":")
            kind = "PROPERTY_SET" if type_name.lower().endswith("propertyset") else "TYPED_VALUE"
            self.symbols[name] = _ExpressionValue(
                kind, name=type_name, symbol_name=name, source_text=context.getText()
            )

    def enterWithStatement(self, context: JavaScriptParser.WithStatementContext) -> None:
        expressions = context.expressionSequence().singleExpression()
        self.with_stack.append(self._value(expressions[0] if expressions else None))

    def exitWithStatement(self, _context: JavaScriptParser.WithStatementContext) -> None:
        self.with_stack.pop()

    def enterIfStatement(self, context: JavaScriptParser.IfStatementContext) -> None:
        self.condition_stack.append(context.expressionSequence().getText())

    def exitIfStatement(self, _context: JavaScriptParser.IfStatementContext) -> None:
        self.condition_stack.pop()


def analyze_semantics(
    tree,
    object_name: str,
    method_name: str,
    object_revision_id: str,
) -> tuple[
    tuple[SemanticOperation, ...],
    tuple[CallGraphNode, ...],
    tuple[CallGraphEdge, ...],
]:
    listener = _SemanticListener(object_name, method_name, object_revision_id)
    ParseTreeWalker.DEFAULT.walk(listener, tree)
    return (
        tuple(listener.operations),
        tuple(listener.call_nodes.values()),
        tuple(listener.call_edges.values()),
    )
