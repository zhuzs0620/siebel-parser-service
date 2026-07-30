import logging
import signal
import threading

from .config import Settings
from .id_generator import IdGenerator
from .parser_engine import ParserEngine
from .task_repository import ParseTaskRepository

LOGGER = logging.getLogger(__name__)


class ParseTaskWorker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.repository = ParseTaskRepository(settings, IdGenerator(settings.id_worker))
        self.engine = ParserEngine()
        self._stop_event = threading.Event()

    def request_stop(self, signum: int | None = None, _frame=None) -> None:
        if signum is not None:
            LOGGER.info("Worker received signal %s", signum)
        self._stop_event.set()

    def install_signal_handlers(self) -> None:
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, self.request_stop)
            signal.signal(signal.SIGINT, self.request_stop)

    def run_once(self, task_id: str | None = None) -> str | None:
        self.repository.reject_incompatible_tasks()
        self.repository.recover_expired_tasks()
        claimed_task_id = self.repository.claim_task(task_id)
        if claimed_task_id is None:
            return None
        while True:
            pending_items = self.repository.load_task_items(claimed_task_id)
            if not pending_items:
                break
            for context in pending_items:
                if not self.repository.heartbeat(claimed_task_id):
                    break
                if not self.repository.start_item(context):
                    continue
                try:
                    result_id = self.repository.reuse_result(context)
                    if result_id is None:
                        outcome = self.engine.parse(context)
                        result_id = self.repository.persist_outcome(context, outcome)
                    self.repository.expand_closure(context, result_id)
                except Exception as error:
                    LOGGER.exception("Failed to parse task item %s", context.task_item_id)
                    self.repository.fail_item(context, error)
                self.repository.update_task_progress(claimed_task_id)
        self.repository.finish_task(claimed_task_id)
        return claimed_task_id

    def run_forever(self) -> None:
        self.install_signal_handlers()
        LOGGER.info("Siebel parser worker %s started", self.settings.worker_id)
        while not self._stop_event.is_set():
            task_id = self.run_once()
            if task_id is None:
                self._stop_event.wait(self.settings.poll_interval_seconds)
        LOGGER.info("Siebel parser worker %s stopped", self.settings.worker_id)
