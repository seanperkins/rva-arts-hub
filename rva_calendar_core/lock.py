"""Ownership-bound directory lock with serialized PID/TTL stale recovery and fenced publish."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import shutil
import time
from contextlib import contextmanager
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
        self._token: str | None = None

    def _guard_path(self) -> Path:
        return self.lock_dir.with_name(f"{self.lock_dir.name}.guard")

    @contextmanager
    def _serialized(self):
        self.lock_dir.parent.mkdir(parents=True, exist_ok=True)
        with open(self._guard_path(), "a+", encoding="utf-8") as guard:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
            yield

    def _read_meta(self) -> dict | None:
        try:
            data = json.loads((self.lock_dir / "meta.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _is_stale(self) -> bool:
        meta = self._read_meta()
        if meta is None:
            try:
                return self.clock() - self.lock_dir.stat().st_mtime > self.stale_seconds
            except FileNotFoundError:
                return True
        try:
            pid, started = int(meta["pid"]), float(meta["started_at"])
        except (ValueError, KeyError, TypeError):
            return True
        return not self.is_alive(pid) or self.clock() - started > self.stale_seconds

    def acquire(self) -> None:
        token = secrets.token_hex(16)
        with self._serialized():
            if self.lock_dir.exists():
                if not self._is_stale():
                    raise LockHeldError(f"another run holds {self.lock_dir}")
                shutil.rmtree(self.lock_dir, ignore_errors=True)
            try:
                os.mkdir(self.lock_dir)
            except FileExistsError:
                raise LockHeldError(f"lost the race for {self.lock_dir}") from None
            meta = {"pid": os.getpid(), "started_at": self.clock(), "token": token}
            (self.lock_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            self._token = token

    def run_fenced(self, action):
        """Run ``action()`` serialized under the guard only if this owner still holds the lock."""
        with self._serialized():
            meta = self._read_meta()
            if not self._token or meta is None or meta.get("token") != self._token:
                raise LockHeldError(f"lock {self.lock_dir} was lost before publish")
            return action()

    def release(self) -> None:
        token = self._token
        self._token = None
        if not token:
            return
        with self._serialized():
            meta = self._read_meta()
            if meta is not None and meta.get("token") == token:
                shutil.rmtree(self.lock_dir, ignore_errors=True)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
