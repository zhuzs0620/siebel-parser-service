import threading
import time


class IdGenerator:
    """Generates 19-digit IDs compatible with the existing VARCHAR(20) keys."""

    def __init__(self, worker_id: int):
        if worker_id < 0 or worker_id > 99:
            raise ValueError("worker_id must be between 0 and 99")
        self.worker_id = worker_id
        self._lock = threading.Lock()
        self._last_millis = -1
        self._sequence = 0

    def next_id(self) -> str:
        with self._lock:
            now = int(time.time() * 1000)
            if now == self._last_millis:
                self._sequence += 1
                if self._sequence > 9999:
                    while now <= self._last_millis:
                        time.sleep(0.001)
                        now = int(time.time() * 1000)
                    self._sequence = 0
            else:
                self._sequence = 0
            self._last_millis = now
            return str(now * 1_000_000 + self.worker_id * 10_000 + self._sequence)

