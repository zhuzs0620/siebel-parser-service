import logging
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from . import __version__
from .config import settings
from .importer import SifImporter
from .logging_config import configure_logging
from .object_types import SUPPORTED_OBJECT_TYPES
from .operation_vocabulary import operation_vocabulary

LOGGER = logging.getLogger(__name__)
configure_logging(settings.log_level, settings.log_format)
importer = SifImporter(settings)


class ImportRequest(BaseModel):
    storage_uri: str = Field(min_length=1, description="SIF path visible to the parser service")
    object_types: list[str] | None = None
    object_names: list[str] | None = None
    repository_name: str | None = None
    project_name: str | None = None
    source_version: str | None = None
    activate: bool = False
    operator_id: str = Field(min_length=1)


@asynccontextmanager
async def lifespan(_: FastAPI):
    LOGGER.info("API started with configuration %s", settings.safe_summary())
    yield
    LOGGER.info("API stopped")


app = FastAPI(
    title="Siebel Parser Service",
    version=__version__,
    docs_url="/internal/docs" if settings.environment != "prod" else None,
    redoc_url=None,
    openapi_url="/internal/openapi.json" if settings.environment != "prod" else None,
    lifespan=lifespan,
)


@app.get("/internal/v1/health")
@app.get("/internal/v1/health/live")
def health() -> dict[str, str]:
    return {"status": "UP"}


@app.get("/internal/v1/ready")
def ready() -> dict[str, str]:
    try:
        importer.repository.check_connection()
    except Exception as error:
        LOGGER.exception("Database readiness check failed")
        raise HTTPException(status_code=503, detail="database unavailable") from error
    return {"status": "READY", "database": "UP"}


@app.get("/internal/v1/version")
def version() -> dict[str, object]:
    return {
        "service_version": __version__,
        "parser_version": settings.parser_version,
        "parser_fingerprint": settings.parser_fingerprint,
        "grammar_version": settings.grammar_version,
        "supported_object_types": SUPPORTED_OBJECT_TYPES,
        "antlr_enabled": settings.grammar_version != "NOT_CONFIGURED",
    }


@app.get("/internal/v1/ir-schemas/current")
def current_ir_schema() -> dict[str, object]:
    return operation_vocabulary(settings.ir_schema_version)


@app.post("/internal/v1/imports")
def import_sif(request: ImportRequest) -> dict:
    try:
        result = importer.import_file(
            request.storage_uri,
            object_types=request.object_types,
            object_names=request.object_names,
            repository_name=request.repository_name,
            project_name=request.project_name,
            source_version=request.source_version,
            activate=request.activate,
            operator_id=request.operator_id,
        )
        return asdict(result)
    except (FileNotFoundError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        LOGGER.exception("SIF import failed for %s", request.storage_uri)
        raise HTTPException(status_code=500, detail="SIF import failed") from error


@app.post(
    "/internal/v1/tasks/{task_id}/dispatch",
    status_code=status.HTTP_202_ACCEPTED,
)
def dispatch_task(task_id: str) -> dict[str, object]:
    # PostgreSQL is the task source of truth. The Worker polls PENDING tasks.
    return {"accepted": True, "task_id": task_id}
