import os

import pytest

from siebel_parser_service.config import Settings
from siebel_parser_service.id_generator import IdGenerator
from siebel_parser_service.repository import SiebelRepository


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="set RUN_DB_INTEGRATION_TESTS=1 to enable database integration tests",
)
def test_initialized_database_is_reachable():
    settings = Settings()
    repository = SiebelRepository(settings, IdGenerator(settings.id_worker))

    repository.check_connection()
