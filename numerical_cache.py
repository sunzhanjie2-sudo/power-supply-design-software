"""Small process-local LRU for numerical results with bounded input sizes."""
from collections import OrderedDict
from threading import Lock

from calculation_scheduler import check_calculation_cancelled


class NumericalCache:
    """Keys and values are private snapshots. Copy mutable outputs on read."""

    def __init__(self, limit):
        self.limit = limit
        self._items = OrderedDict()
        self._lock = Lock()

    def get(self, key):
        check_calculation_cancelled()
        with self._lock:
            value = self._items.get(key)
            if value is not None:
                self._items.move_to_end(key)
            return value

    def put(self, key, value):
        check_calculation_cancelled()
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            if len(self._items) > self.limit:
                self._items.popitem(last=False)

    def clear(self):
        with self._lock:
            self._items.clear()
