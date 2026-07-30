import hashlib
import re

from antlr4 import ParserRuleContext  # type: ignore[import-untyped]

from ..models import AstNode

_MAX_NODE_TEXT = 2000


def _node_type(context: ParserRuleContext) -> str:
    name = context.__class__.__name__.removesuffix("Context")
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).upper()


def _source_text(source: str, context: ParserRuleContext) -> tuple[str, bool]:
    start = getattr(context.start, "start", -1)
    stop = getattr(context.stop, "stop", -1)
    if start < 0 or stop < start:
        return "", False
    value = source[start:stop + 1]
    if len(value) <= _MAX_NODE_TEXT:
        return value, False
    return value[:_MAX_NODE_TEXT], True


def build_ast(
    source: str,
    tree: ParserRuleContext,
    namespace: str,
) -> tuple[AstNode, ...]:
    digest = hashlib.sha256(
        f"{namespace}\0{source}".encode()
    ).hexdigest()[:16]
    nodes: list[AstNode] = []

    def append_node(
        context: ParserRuleContext,
        parent_key: str | None,
        child_index: int,
    ) -> None:
        node_key = f"AST:{digest}:{len(nodes)}"
        text, truncated = _source_text(source, context)
        start = getattr(context, "start", None)
        stop = getattr(context, "stop", None)
        stop_text = getattr(stop, "text", "") or ""
        nodes.append(AstNode(
            node_key=node_key,
            parent_node_key=parent_key,
            node_type=_node_type(context),
            child_index=child_index,
            start_line=getattr(start, "line", None),
            start_column=getattr(start, "column", None),
            end_line=getattr(stop, "line", None),
            end_column=(getattr(stop, "column", 0) + len(stop_text)) if stop is not None else None,
            payload={"text": text, "text_truncated": truncated},
        ))
        parser_children = [
            child for child in (context.children or []) if isinstance(child, ParserRuleContext)
        ]
        for index, child in enumerate(parser_children):
            append_node(child, node_key, index)

    append_node(tree, None, 0)
    return tuple(nodes)
