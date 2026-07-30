import hashlib
import logging
from pathlib import Path

from .config import Settings
from .id_generator import IdGenerator
from .models import ImportedObject, ImportResult
from .repository import SiebelRepository
from .sif_extractor import iter_objects

LOGGER = logging.getLogger(__name__)


class SifImporter:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.repository = SiebelRepository(settings, IdGenerator(settings.id_worker))

    def import_file(
        self,
        sif_path: str | Path,
        object_types: list[str] | None = None,
        object_names: list[str] | None = None,
        repository_name: str | None = None,
        project_name: str | None = None,
        source_version: str | None = None,
        activate: bool = False,
        operator_id: str = "0-SYSTEM",
    ) -> ImportResult:
        path = Path(sif_path)
        if not path.is_file():
            raise FileNotFoundError(f"SIF file not found: {path}")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        file_hash = digest.hexdigest()
        persisted = []
        with self.repository.connection() as connection:
            artifact_id = self.repository.register_artifact(
                connection,
                path,
                file_hash,
                repository_name,
                project_name,
                source_version,
                operator_id,
            )
            for extracted in iter_objects(path, object_types, object_names):
                identity_id = self.repository.ensure_identity(connection, extracted, operator_id)
                revision_id = self.repository.ensure_revision(
                    connection,
                    identity_id,
                    extracted,
                    operator_id,
                )
                self.repository.link_artifact_revision(
                    connection,
                    artifact_id,
                    revision_id,
                    project_name,
                    extracted.source_locator,
                    operator_id,
                )
                persisted.append((extracted, identity_id, revision_id))
                if len(persisted) % 100 == 0:
                    LOGGER.info("Prepared %s object revisions from %s", len(persisted), path.name)
            if not persisted:
                raise ValueError("no supported Siebel objects matched the request")
            self.repository.complete_artifact(
                connection,
                artifact_id,
                "SUCCESS",
                len(persisted),
                operator_id,
            )

        imported = []
        errors = []
        for index, (extracted, identity_id, revision_id) in enumerate(persisted, start=1):
            activated = False
            if activate:
                try:
                    self.repository.activate_revision(
                        identity_id,
                        revision_id,
                        extracted,
                        operator_id,
                        f"Activate revision imported from {path.name}",
                    )
                    activated = True
                except Exception as error:
                    errors.append(f"{extracted.object_type}:{extracted.object_name}: {error}")
            imported.append(ImportedObject(
                object_identity_id=identity_id,
                object_revision_id=revision_id,
                object_type=extracted.object_type,
                object_name=extracted.object_name,
                activated=activated,
            ))
            if index % 100 == 0:
                LOGGER.info("Processed activation for %s/%s objects", index, len(persisted))

        status = "SUCCESS" if not errors else "PARTIAL_SUCCESS"
        if errors:
            with self.repository.connection() as connection:
                self.repository.complete_artifact(
                    connection,
                    artifact_id,
                    status,
                    len(imported),
                    operator_id,
                )
        return ImportResult(
            artifact_id=artifact_id,
            artifact_name=path.name,
            status=status,
            objects=tuple(imported),
            errors=tuple(errors),
        )
