"""Directory lock with PID liveness and TTL stale recovery."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

STALE_SECONDS = 3600


class LockHeldError(RuntimeError):
    pass


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class PipelineLock:
    def __init__(self, lock_dir, stale_seconds: float = STALE_SECONDS,
                 is_alive=pid_alive, clock=time.time):
        self.lock_dir = Path(lock_dir)
        self.stale_seconds = stale_seconds
        self.is_alive = is_alive
        self.clock = clock

    def _is_stale(self) -> bool:
        try:
            meta = json.loads((self.lock_dir / "meta.json").read_text(encoding="utf-8"))
            pid, started = int(meta["pid"]), float(meta["started_at"])
        except (OSError, ValueError, KeyError, TypeError):
            # The owner may not have written meta.json yet: rely on the TTL only.
            try:
                return self.clock() - self.lock_dir.stat().st_mtime > self.stale_seconds
            except FileNotFoundError:
                return True
        return not self.is_alive(pid) or self.clock() - started > self.stale_seconds

    def acquire(self) -> None:
        self.lock_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(self.lock_dir)
        except FileExistsError:
            if not self._is_stale():
                raise LockHeldError(f"another run holds {self.lock_dir}") from None
            # Rename first so only one contender removes the stale directory.
            doomed = self.lock_dir.with_name(f"{self.lock_dir.name}.stale-{os.getpid()}")
            try:
                os.rename(self.lock_dir, doomed)
                shutil.rmtree(doomed, ignore_errors=True)
                os.mkdir(self.lock_dir)
            except OSError:
                raise LockHeldError(f"lost the race for {self.lock_dir}") from None
        meta = {"pid": os.getpid(), "started_at": self.clock()}
        (self.lock_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def release(self) -> None:
        shutil.rmtree(self.lock_dir, ignore_errors=True)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
