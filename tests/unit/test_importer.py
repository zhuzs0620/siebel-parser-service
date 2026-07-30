from contextlib import contextmanager
from pathlib import Path

from siebel_parser_service.config import Settings
from siebel_parser_service.importer import SifImporter
from siebel_parser_service.models import ExtractedObject


class FakeRepository:
    def __init__(self, activation_error: Exception | None = None):
        self.activation_error = activation_error
        self.completed: list[tuple[str, int]] = []

    @contextmanager
    def connection(self):
        yield object()

    def register_artifact(self, *_args):
        return "ARTIFACT-1"

    def ensure_identity(self, *_args):
        return "IDENTITY-1"

    def ensure_revision(self, *_args):
        return "REVISION-1"

    def link_artifact_revision(self, *_args):
        return None

    def complete_artifact(self, _connection, _artifact_id, status, object_count, _operator_id):
        self.completed.append((status, object_count))

    def activate_revision(self, *_args):
        if self.activation_error:
            raise self.activation_error


def extracted_bc() -> ExtractedObject:
    return ExtractedObject(
        object_type="BC",
        object_name="Member BC",
        raw_xml='<BUSINESS_COMPONENT NAME="Member BC" />',
        source_hash="hash",
        source_locator="BC:Member BC#1",
        metadata={},
    )


def test_import_persists_and_activates_revision(tmp_path: Path, monkeypatch):
    sif = tmp_path / "member.sif"
    sif.write_text("<REPOSITORY />", encoding="utf-8")
    repository = FakeRepository()
    importer = SifImporter(Settings())
    importer.repository = repository
    monkeypatch.setattr("siebel_parser_service.importer.iter_objects", lambda *_args: iter([extracted_bc()]))

    result = importer.import_file(sif, object_types=["BC"], activate=True)

    assert result.status == "SUCCESS"
    assert result.objects[0].activated is True
    assert repository.completed == [("SUCCESS", 1)]


def test_activation_failure_is_returned_as_partial_success(tmp_path: Path, monkeypatch):
    sif = tmp_path / "member.sif"
    sif.write_text("<REPOSITORY />", encoding="utf-8")
    repository = FakeRepository(RuntimeError("activation failed"))
    importer = SifImporter(Settings())
    importer.repository = repository
    monkeypatch.setattr("siebel_parser_service.importer.iter_objects", lambda *_args: iter([extracted_bc()]))

    result = importer.import_file(sif, activate=True)

    assert result.status == "PARTIAL_SUCCESS"
    assert result.objects[0].activated is False
    assert "activation failed" in result.errors[0]
    assert repository.completed[-1] == ("PARTIAL_SUCCESS", 1)


def test_import_rejects_missing_file():
    importer = SifImporter(Settings())

    try:
        importer.import_file("/missing/file.sif")
    except FileNotFoundError as error:
        assert "SIF file not found" in str(error)
    else:
        raise AssertionError("missing SIF must fail")
