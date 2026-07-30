import argparse
import json
import logging
from dataclasses import asdict

import uvicorn

from .config import settings
from .grammar_validation import validate_grammar
from .importer import SifImporter
from .logging_config import configure_logging
from .object_types import SUPPORTED_OBJECT_TYPES
from .task_worker import ParseTaskWorker

LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Siebel Parser Service management CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    api_parser = subparsers.add_parser("api", help="run the internal HTTP API")
    api_parser.add_argument("--host", default=settings.api_host)
    api_parser.add_argument("--port", type=int, default=settings.api_port)
    api_parser.add_argument("--reload", action="store_true", help="development only")

    import_parser = subparsers.add_parser("import", help="import SIF object revisions")
    import_parser.add_argument("--sif", required=True, help="SIF file path")
    import_parser.add_argument(
        "--type",
        dest="object_types",
        action="append",
        choices=SUPPORTED_OBJECT_TYPES,
        help="object type; repeat to import multiple types",
    )
    import_parser.add_argument(
        "--name",
        dest="object_names",
        action="append",
        help="exact object name; repeat to import multiple names",
    )
    import_parser.add_argument("--repository-name")
    import_parser.add_argument("--project-name")
    import_parser.add_argument("--source-version")
    import_parser.add_argument("--operator-id", default="0-SYSTEM")
    import_parser.add_argument("--verbose", action="store_true", help="print every imported object")
    import_parser.add_argument(
        "--activate",
        action="store_true",
        help="activate imported revisions through the governed activation transaction",
    )

    worker_parser = subparsers.add_parser("worker", help="run the asynchronous parser worker")
    worker_parser.add_argument("--once", action="store_true", help="claim at most one task")
    worker_parser.add_argument("--task-id", help="claim one specific pending task")

    validation_parser = subparsers.add_parser(
        "validate-grammar",
        help="validate the eScript grammar against a BS SIF without writing to the database",
    )
    validation_parser.add_argument("--sif", required=True, help="Business Service SIF path")
    validation_parser.add_argument("--max-scripts", type=int)
    validation_parser.add_argument("--workers", type=int, default=1)
    validation_parser.add_argument("--fail-under", type=float, default=0.95)

    subparsers.add_parser("check", help="validate configuration and database connectivity")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(settings.log_level, settings.log_format)

    if args.command == "api":
        LOGGER.info("Starting API with configuration %s", settings.safe_summary())
        uvicorn.run(
            "siebel_parser_service.api:app",
            host=args.host,
            port=args.port,
            reload=args.reload,
            factory=False,
        )
        return 0

    if args.command == "worker":
        worker = ParseTaskWorker(settings)
        if args.once or args.task_id:
            task_id = worker.run_once(args.task_id)
            print(json.dumps({"claimed_task_id": task_id}, ensure_ascii=False))
            return 0
        worker.run_forever()
        return 0

    if args.command == "validate-grammar":
        report = validate_grammar(args.sif, args.max_scripts, args.workers)
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        if report.internal_failure_count:
            return 2
        return 0 if report.clean_rate >= args.fail_under else 1

    importer = SifImporter(settings)
    if args.command == "check":
        try:
            importer.repository.check_connection()
        except Exception as error:
            LOGGER.error("Database check failed for %s: %s", settings.safe_summary()["database"], error)
            return 2
        print(json.dumps({"status": "READY", **settings.safe_summary()}, ensure_ascii=False, indent=2))
        return 0

    result = importer.import_file(
        args.sif,
        object_types=args.object_types,
        object_names=args.object_names,
        repository_name=args.repository_name,
        project_name=args.project_name,
        source_version=args.source_version,
        activate=args.activate,
        operator_id=args.operator_id,
    )
    output = asdict(result) if args.verbose else {
        "artifact_id": result.artifact_id,
        "artifact_name": result.artifact_name,
        "status": result.status,
        "object_count": len(result.objects),
        "activated_count": sum(1 for item in result.objects if item.activated),
        "error_count": len(result.errors),
        "errors": result.errors,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if result.status == "SUCCESS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
