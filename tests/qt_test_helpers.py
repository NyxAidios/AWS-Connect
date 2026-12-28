import inspect
import os
import unittest
from types import MethodType

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMainWindow

from aws_connect.app import AWSConnectAppQt


class AppHarness:
    def __getattr__(self, name):
        method = getattr(AWSConnectAppQt, name)
        if not callable(method) or isinstance(inspect.getattr_static(AWSConnectAppQt, name), staticmethod):
            return method
        return MethodType(method, self)


class WindowHarness(QMainWindow, AppHarness):
    __getattr__ = AppHarness.__getattr__


class QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])


class FakeWorker(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(object)
    instances = []

    def __init__(self, func):
        super().__init__()
        self.func = func
        self.started = False
        self.instances.append(self)

    def start(self):
        self.started = True

    def complete(self):
        try:
            result = self.func()
        except Exception as error:
            self.error.emit(error)
        else:
            self.finished.emit(result)
