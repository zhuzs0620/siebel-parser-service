from dataclasses import dataclass
from typing import Any

from antlr4.error.ErrorListener import ErrorListener  # type: ignore[import-untyped]


@dataclass(frozen=True)
class SyntaxIssue:
    line: int
    column: int
    message: str
    offending_symbol: str | None = None


class CollectingErrorListener(ErrorListener):
    def __init__(self) -> None:
        super().__init__()
        self.issues: list[SyntaxIssue] = []

    def syntaxError(
        self,
        _recognizer: Any,
        offending_symbol: Any,
        line: int,
        column: int,
        message: str,
        _exception: Any,
    ) -> None:
        text = getattr(offending_symbol, "text", None)
        self.issues.append(SyntaxIssue(line, column, message, text))
