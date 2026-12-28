"""Retain port-forward lifecycle jobs until native thread completion."""

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot

from ..workers import WorkerThread


class PortForwardJobs(QObject):
    settled = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._workers = {}

    @property
    def busy(self):
        return bool(self._workers)

    def submit(self, func, on_finished, on_error):
        worker = WorkerThread(func)
        worker.setParent(self)
        self._workers[worker] = on_finished, on_error
        worker.finished.connect(self._finished)
        worker.error.connect(self._error)
        QThread.finished.__get__(worker, type(worker)).connect(self._thread_finished)
        try:
            worker.start()
        except Exception as error:
            self._workers.pop(worker)
            worker.deleteLater()
            on_error(error)
            if not self.busy:
                self.settled.emit()

    @pyqtSlot(object)
    def _finished(self, result):
        callbacks = self._workers.get(self.sender())
        if callbacks is not None:
            callbacks[0](result)

    @pyqtSlot(object)
    def _error(self, error):
        callbacks = self._workers.get(self.sender())
        if callbacks is not None:
            callbacks[1](error)

    @pyqtSlot()
    def _thread_finished(self):
        worker = self.sender()
        self._workers.pop(worker, None)
        worker.deleteLater()
        if not self.busy:
            self.settled.emit()
