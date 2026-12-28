"""Single-instance lock helpers."""

import os
import sys
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None


def acquire_single_instance_lock(lock_file):
    """Acquire a non-blocking lock file handle to enforce single-instance mode."""
    if fcntl is None and not sys.platform.startswith("win"):
        return None
    Path(lock_file).parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_file, "a+")
    try:
        if sys.platform.startswith("win"):
            if msvcrt is None:
                raise OSError("msvcrt not available")
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle
