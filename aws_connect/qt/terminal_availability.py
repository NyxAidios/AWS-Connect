"""Session-only terminal discovery and its background worker lifecycle."""

import logging
from threading import Event

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot

from .. import terminals
from ..constants import strings
from ..workers import WorkerThread


def _identity(config):
    return config["name"], config.get("path", "")


def _check_terminals(configs, cancelled):
    results = {}
    for identity, config in configs.items():
        if cancelled.is_set():
            break
        try:
            _, path, _ = terminals._resolve_terminal_emulator([config])
            results[identity] = ("found", path) if path else ("missing", "")
        except Exception as error:
            logging.getLogger(__name__).warning("Failed to check terminal %r: %s", config["name"], error)
            results[identity] = ("failed", str(error))
    return results


class TerminalAvailabilityController(QObject):
    """Keep discovery results separate from saved terminal configuration."""

    changed = pyqtSignal()
    settled = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._results = {}
        self._pending = set()
        self._worker = None
        self._cancelled = Event()
        self._closing = False
        self.error = ""

    @property
    def busy(self):
        return self._worker is not None

    def result(self, config):
        identity = _identity(config)
        if identity in self._pending:
            return "checking", ""
        return self._results.get(identity, ("unchecked", ""))

    def scan(self, configs):
        if self.busy or self._closing or not configs:
            return False
        snapshot = {_identity(config): dict(config) for config in configs}
        self._pending = set(snapshot)
        self.error = ""
        self._cancelled.clear()
        worker = WorkerThread(_check_terminals, snapshot, self._cancelled)
        worker.setParent(self)
        worker.finished.connect(self._accept_results)
        worker.error.connect(self._accept_error)
        QThread.finished.__get__(worker, type(worker)).connect(self._thread_finished)
        self._worker = worker
        self.changed.emit()
        try:
            worker.start()
        except Exception as error:
            self._accept_error(error)
            self._thread_finished()
        return True

    def stop(self):
        self._closing = True
        self._cancelled.set()

    @pyqtSlot(object)
    def _accept_results(self, results):
        self._results.update(results)
        self._pending.clear()

    @pyqtSlot(object)
    def _accept_error(self, error):
        logging.getLogger(__name__).warning("Terminal availability check failed: %s", error)
        self.error = strings.AVAILABILITY_FAILED.format(error=error)
        self._results.update({identity: ("failed", str(error)) for identity in self._pending})
        self._pending.clear()

    @pyqtSlot()
    def _thread_finished(self):
        worker = self._worker
        self._worker = None
        self._pending.clear()
        if worker is not None:
            worker.deleteLater()
        self.changed.emit()
        self.settled.emit()
