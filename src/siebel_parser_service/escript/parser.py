from dataclasses import dataclass

from antlr4 import CommonTokenStream, InputStream  # type: ignore[import-untyped]

from ..models import AstNode, CallGraphEdge, CallGraphNode, SemanticOperation
from .ast_builder import build_ast
from .generated.JavaScriptLexer import JavaScriptLexer
from .generated.JavaScriptParser import JavaScriptParser
from .semantic_analyzer import analyze_semantics
from .syntax import CollectingErrorListener, SyntaxIssue


@dataclass(frozen=True)
class EScriptParseResult:
    ast_nodes: tuple[AstNode, ...]
    operations: tuple[SemanticOperation, ...]
    call_nodes: tuple[CallGraphNode, ...]
    call_edges: tuple[CallGraphEdge, ...]
    syntax_issues: tuple[SyntaxIssue, ...]


class EScriptParser:
    def parse(
        self,
        source: str,
        object_name: str,
        method_name: str,
        object_revision_id: str,
        include_structure: bool = True,
    ) -> EScriptParseResult:
        lexer_listener = CollectingErrorListener()
        lexer = JavaScriptLexer(InputStream(source))
        lexer.removeErrorListeners()
        lexer.addErrorListener(lexer_listener)

        tokens = CommonTokenStream(lexer)
        parser_listener = CollectingErrorListener()
        parser = JavaScriptParser(tokens)
        parser.removeErrorListeners()
        parser.addErrorListener(parser_listener)
        tree = parser.program()
        tokens.fill()

        issues = list(lexer_listener.issues)
        issues.extend(parser_listener.issues)
        issues.extend(
            SyntaxIssue(
                token.line,
                token.column,
                f"unexpected character {token.text!r}",
                token.text,
            )
            for token in tokens.tokens
            if token.channel == JavaScriptLexer.ERROR
        )
        unique_issues = tuple(dict.fromkeys(issues))

        ast_nodes = build_ast(
            source,
            tree,
            f"{object_revision_id}:{object_name}:{method_name}",
        ) if include_structure else ()
        if include_structure:
            operations, call_nodes, call_edges = analyze_semantics(
                tree,
                object_name,
                method_name,
                object_revision_id,
            )
        else:
            operations, call_nodes, call_edges = (), (), ()
        return EScriptParseResult(
            ast_nodes=ast_nodes,
            operations=operations,
            call_nodes=call_nodes,
            call_edges=call_edges,
            syntax_issues=unique_issues,
        )
