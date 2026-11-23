"""A lock file per job, so two copies of the recorder (or of the history download) never
write the same files at once. The lock goes away by itself when the process ends."""

from __future__ import annotations

import fcntl
from pathlib import Path
from typing import IO


class AlreadyRunning(Exception):
    pass


def hold(path: Path) -> IO:
    """Take the lock at `path`, or raise AlreadyRunning. Keep the returned file open while
    working; closing it (or exiting) lets the lock go."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise AlreadyRunning(str(path)) from None
    return handle
