"""Background worker thread helpers."""

from PyQt6.QtCore import QThread, pyqtSignal


class WorkerThread(QThread):
    """Simple QThread wrapper to run a callable and emit success/error signals."""

    finished = pyqtSignal(object)
    error = pyqtSignal(object)

    def __init__(self, func, *args, **kwargs):
        """Store the callable and arguments for later execution."""
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        """Execute the callable and emit either finished or error."""
        try:
            result = self.func(*self.args, **self.kwargs)
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(e)
