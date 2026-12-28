"""Logging utilities used across the app."""

import logging
import os
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import local

from .constants import DEFAULT_SETTINGS

logger = logging.getLogger("aws-connect")
_SDK_LOG_STATE = local()


def _keep_sdk_log(_record):
    return not getattr(_SDK_LOG_STATE, "active", False)


@contextmanager
def hide_sensitive_sdk_logs():
    """Hide SDK request/response secrets only in the calling thread and scope."""
    for name in ("botocore.endpoint", "botocore.parsers", "botocore.auth"):
        logging.getLogger(name).addFilter(_keep_sdk_log)
    previous = getattr(_SDK_LOG_STATE, "active", False)
    _SDK_LOG_STATE.active = True
    try:
        yield
    finally:
        _SDK_LOG_STATE.active = previous


def rotate_log_file(log_file, backup_count):
    """Rotate an existing log file using numbered backups."""
    if not log_file or not os.path.exists(log_file):
        return
    if backup_count <= 0:
        with open(log_file, "w"):
            pass
        return
    for index in range(backup_count, 1, -1):
        src = f"{log_file}.{index - 1}"
        dst = f"{log_file}.{index}"
        if os.path.exists(src):
            os.replace(src, dst)
    os.replace(log_file, f"{log_file}.1")


def configure_root_logging(settings, rotate_once=False):
    """Configure stdout and rotating file logging based on settings."""
    logging_settings = settings.get("logging", {})
    level = logging.DEBUG if logging_settings.get("debug") else logging.INFO
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)

    log_file = logging_settings.get("file") or DEFAULT_SETTINGS["logging"]["file"]
    if log_file:
        try:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            if rotate_once and logging_settings.get("rotate_on_start", True):
                rotate_log_file(log_file, int(logging_settings.get("backup_count", 0)))
            max_bytes = int(logging_settings.get("max_bytes", DEFAULT_SETTINGS["logging"]["max_bytes"]))
            backup_count = int(logging_settings.get("backup_count", DEFAULT_SETTINGS["logging"]["backup_count"]))
            if max_bytes > 0:
                file_handler = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count)
            else:
                file_handler = logging.FileHandler(log_file)
            file_handler.setFormatter(formatter)
            root_logger.addHandler(file_handler)
        except OSError as e:
            logger.warning("Unable to open log file '%s': %s", log_file, e)

    root_logger.setLevel(level)
    logger.setLevel(level)
    if logging_settings.get("debug"):
        logging.getLogger("botocore.credentials").setLevel(logging.WARNING)
    else:
        logging.getLogger("botocore.credentials").setLevel(logging.ERROR)
