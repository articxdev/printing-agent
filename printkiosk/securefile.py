from __future__ import annotations

import os


def secure_delete(path: str) -> None:
    """Best-effort: overwrite with zeros, fsync, unlink. Never raises."""
    try:
        size = os.path.getsize(path)
        with open(path, "r+b", buffering=0) as fh:
            remaining = size
            block = b"\0" * (64 * 1024)
            while remaining > 0:
                n = min(len(block), remaining)
                fh.write(block[:n])
                remaining -= n
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    try:
        os.unlink(path)
    except OSError:
        pass


def clean_dir(directory: str) -> int:
    """Securely delete everything in a directory (used at startup). Returns the number removed."""
    n = 0
    try:
        for name in os.listdir(directory):
            p = os.path.join(directory, name)
            if os.path.isfile(p):
                secure_delete(p)
                n += 1
    except OSError:
        pass
    return n
