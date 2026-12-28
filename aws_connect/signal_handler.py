"""OS signal handler for graceful shutdown."""

import signal


class SignalHandler:
    """Capture termination signals and request a graceful shutdown."""

    stop = False
    name = "None"
    number = -1
    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._initialized = True
        signal.signal(signal.SIGINT, self.exit_gracefully)
        signal.signal(signal.SIGTERM, self.exit_gracefully)
        if hasattr(signal, "SIGQUIT"):
            signal.signal(signal.SIGQUIT, self.exit_gracefully)

    def exit_gracefully(self, signum, _frame):
        self.name = signal.strsignal(signum)
        self.number = signum
        self.stop = True


signal_handler = SignalHandler()
