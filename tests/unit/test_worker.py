import threading
from types import SimpleNamespace

from siebel_parser_service.models import ParseOutcome, TaskContext
from siebel_parser_service.task_worker import ParseTaskWorker


class FakeEngine:
    def __init__(self):
        self.contexts = []

    def parse(self, context):
        self.contexts.append(context)
        return ParseOutcome(status="SUCCESS", usage_status="READY")


class FakeRepository:
    def __init__(self, task_id="TASK-1", reused_result_id=None):
        self.task_id = task_id
        self.reused_result_id = reused_result_id
        self.persisted = []
        self.progress_updates = 0
        self.finished = []
        self.context = TaskContext(
            task_id="TASK-1",
            task_item_id="ITEM-1",
            object_identity_id="IDENTITY-1",
            object_revision_id="REVISION-1",
            object_type="BC",
            object_name="Member BC",
            raw_content=None,
            metadata={"fields": []},
        )

    def reject_incompatible_tasks(self):
        return None

    def recover_expired_tasks(self):
        return None

    def claim_task(self, requested_task_id):
        return requested_task_id or self.task_id

    def load_task_items(self, _task_id):
        return [self.context]

    def heartbeat(self, _task_id):
        return True

    def start_item(self, _context):
        return True

    def reuse_result(self, _context):
        return self.reused_result_id

    def persist_outcome(self, context, outcome):
        self.persisted.append((context, outcome))

    def update_task_progress(self, _task_id):
        self.progress_updates += 1

    def finish_task(self, task_id):
        self.finished.append(task_id)


def worker(repository: FakeRepository) -> ParseTaskWorker:
    instance = ParseTaskWorker.__new__(ParseTaskWorker)
    instance.settings = SimpleNamespace(worker_id="worker-1", poll_interval_seconds=0.01)
    instance.repository = repository
    instance.engine = FakeEngine()
    instance._stop_event = threading.Event()
    return instance


def test_worker_parses_and_persists_new_result():
    repository = FakeRepository()
    instance = worker(repository)

    claimed = instance.run_once()

    assert claimed == "TASK-1"
    assert len(instance.engine.contexts) == 1
    assert len(repository.persisted) == 1
    assert repository.progress_updates == 1
    assert repository.finished == ["TASK-1"]


def test_worker_reuses_existing_result_without_parsing():
    repository = FakeRepository(reused_result_id="RESULT-1")
    instance = worker(repository)

    instance.run_once("TASK-1")

    assert instance.engine.contexts == []
    assert repository.persisted == []
    assert repository.finished == ["TASK-1"]


def test_worker_returns_when_no_task_is_available():
    repository = FakeRepository(task_id=None)
    instance = worker(repository)

    assert instance.run_once() is None


def test_worker_accepts_graceful_stop_request():
    instance = worker(FakeRepository())

    instance.request_stop()

    assert instance._stop_event.is_set()
