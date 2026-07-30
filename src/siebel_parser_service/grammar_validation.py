from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from .escript.parser import EScriptParser
from .escript.syntax import SyntaxIssue
from .sif_extractor import iter_objects


@dataclass(frozen=True)
class GrammarFailure:
    object_name: str
    script_name: str
    line: int | None
    column: int | None
    message: str


@dataclass(frozen=True)
class GrammarValidationReport:
    sif_path: str
    business_service_count: int
    script_count: int
    supported_script_count: int
    unsupported_script_count: int
    clean_script_count: int
    recovered_script_count: int
    internal_failure_count: int
    syntax_issue_count: int
    clean_rate: float
    worker_count: int
    issue_messages: dict[str, int]
    failure_samples: tuple[GrammarFailure, ...]

    def to_dict(self) -> dict:
        return asdict(self)


def validate_grammar(
    sif_path: str | Path,
    max_scripts: int | None = None,
    workers: int = 1,
) -> GrammarValidationReport:
    business_service_count = 0
    script_count = 0
    unsupported_script_count = 0
    jobs: list[tuple[str, str, str]] = []
    for business_service in iter_objects(sif_path, object_types=["BS"]):
        business_service_count += 1
        for script in business_service.metadata.get("scripts") or []:
            if max_scripts is not None and script_count >= max_scripts:
                break
            source = script.get("code") or ""
            if not source:
                continue
            script_count += 1
            script_name = script.get("name") or business_service.object_name
            language = (script.get("language") or "JS").upper()
            if language not in {"JS", "JAVASCRIPT", "ESCRIPT"}:
                unsupported_script_count += 1
            else:
                jobs.append((business_service.object_name, script_name, source))
        if max_scripts is not None and script_count >= max_scripts:
            break

    supported_script_count = len(jobs)
    clean_script_count = 0
    recovered_script_count = 0
    internal_failure_count = 0
    syntax_issue_count = 0
    issue_messages: Counter[str] = Counter()
    failures: list[GrammarFailure] = []

    worker_count = max(1, workers)
    results: Iterable[tuple[str, str, tuple[SyntaxIssue, ...], str | None]]
    executor: ProcessPoolExecutor | None = None
    if worker_count == 1:
        results = map(_validate_script, jobs)
    else:
        try:
            executor = ProcessPoolExecutor(max_workers=worker_count)
            results = executor.map(_validate_script, jobs, chunksize=10)
        except (OSError, PermissionError):
            worker_count = 1
            results = map(_validate_script, jobs)
    try:
        for object_name, script_name, issues, internal_error in results:
            if internal_error:
                internal_failure_count += 1
                if len(failures) < 100:
                    failures.append(GrammarFailure(
                        object_name, script_name, None, None, internal_error
                    ))
            elif issues:
                recovered_script_count += 1
                syntax_issue_count += len(issues)
                for issue in issues:
                    issue_messages[issue.message] += 1
                if len(failures) < 100:
                    issue = issues[0]
                    failures.append(GrammarFailure(
                        object_name,
                        script_name,
                        issue.line,
                        issue.column,
                        issue.message,
                    ))
            else:
                clean_script_count += 1
    finally:
        if executor is not None:
            executor.shutdown()

    clean_rate = clean_script_count / supported_script_count if supported_script_count else 1.0
    return GrammarValidationReport(
        sif_path=str(Path(sif_path).resolve()),
        business_service_count=business_service_count,
        script_count=script_count,
        supported_script_count=supported_script_count,
        unsupported_script_count=unsupported_script_count,
        clean_script_count=clean_script_count,
        recovered_script_count=recovered_script_count,
        internal_failure_count=internal_failure_count,
        syntax_issue_count=syntax_issue_count,
        clean_rate=round(clean_rate, 6),
        worker_count=worker_count,
        issue_messages=dict(issue_messages.most_common(30)),
        failure_samples=tuple(failures),
    )


def _validate_script(
    job: tuple[str, str, str],
) -> tuple[str, str, tuple[SyntaxIssue, ...], str | None]:
    object_name, script_name, source = job
    try:
        result = EScriptParser().parse(
            source,
            object_name,
            script_name,
            "GRAMMAR-VALIDATION",
            include_structure=False,
        )
        return object_name, script_name, result.syntax_issues, None
    except Exception as error:
        return object_name, script_name, (), f"{type(error).__name__}: {error}"
