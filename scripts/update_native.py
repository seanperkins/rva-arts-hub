#!/usr/bin/env python3
"""Refresh and publish native-scene JSON from the dedicated updater clone."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from rva_calendar_core.cache import atomic_write_json, read_json  # noqa: E402
from rva_calendar_core.lock import LockHeldError, PipelineLock  # noqa: E402
from scenes.registry import NATIVE_SCENE_IDS  # noqa: E402

LOCK_STALE_SECONDS = 10800
SCRAPE_TIMEOUT_SECONDS = 7200
NATIVE_DATA_RE = re.compile(r"^scenes/(film|comedy|makers|drag-circus|lit)/data/(events|health|venues)\.json$")
SESSION_RE = re.compile(r"^rva-native-[a-zA-Z0-9_-]{1,52}$")
DATA_DIRS = tuple(f"scenes/{slug}/data" for slug in NATIVE_SCENE_IDS)
UPDATE_SUBJECT = "Update native scene data "


class _Terminated(BaseException):
    """Raised on SIGTERM so cleanup and process-group teardown run inside the lock."""


_defer_sigterm = False
_sigterm_pending = False


def _close_browser_session(session_name: str) -> None:
    if not SESSION_RE.fullmatch(session_name):
        return
    try:
        subprocess.run(
            ["agent-browser", "--session", session_name, "close"],
            env={**os.environ, "AGENT_BROWSER_SESSION": session_name},
            timeout=15, check=False, capture_output=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _run_git(*args):
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        check=True, capture_output=True, text=True, errors="surrogateescape",
    )


def _status_paths() -> list[str]:
    status = _run_git(
        "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames",
    ).stdout
    return [record[3:] for record in status.split("\0") if record]


def _require_native_paths(paths) -> None:
    for path in paths:
        if not NATIVE_DATA_RE.fullmatch(path):
            raise RuntimeError(f"unexpected checkout path: {path!r}")


def _require_main() -> None:
    if _run_git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != "main":
        raise RuntimeError("native updater requires a main checkout")


def _check_recovery() -> bool:
    """Recognize interrupted updater output before allowing a destructive reset."""
    _require_main()
    dirty_paths = _status_paths()
    _require_native_paths(dirty_paths)
    local_commits = _run_git("rev-list", "origin/main..HEAD").stdout.splitlines()
    for sha in local_commits:
        subject = _run_git("show", "-s", "--format=%s", sha).stdout
        paths = _run_git(
            "diff-tree", "--root", "-m", "-r", "--no-commit-id",
            "--name-only", "--no-renames", "-z", sha,
        ).stdout.rstrip("\0")
        if not subject.startswith(UPDATE_SUBJECT) or not paths:
            raise RuntimeError(f"unexpected local commit {sha}: {subject.strip()}")
        _require_native_paths(paths.split("\0"))
    return bool(dirty_paths or local_commits)


def _reset_to_origin() -> None:
    _run_git("reset", "--hard", "origin/main")
    _run_git("clean", "-fd", "--", *DATA_DIRS)


def _preflight() -> str:
    _require_main()
    _run_git("fetch", "origin", "main")
    if _check_recovery():
        _reset_to_origin()
    _run_git("pull", "--ff-only", "origin", "main")
    return _run_git("rev-parse", "HEAD").stdout.strip()


def _prepare_session(active_session: Path, run_session: str) -> None:
    prior = read_json(active_session)
    prior_session = prior.get("session") if isinstance(prior, dict) else None
    if isinstance(prior_session, str) and SESSION_RE.fullmatch(prior_session):
        _close_browser_session(prior_session)
    atomic_write_json(active_session, {"session": run_session, "pid": os.getpid()})
    for path in active_session.parent.glob("stage-*"):
        if not path.is_symlink() and path.is_dir():
            shutil.rmtree(path)


def _terminate_scraper(proc: subprocess.Popen) -> None:
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        # start_new_session makes the child PID the group ID even if its leader has exited.
        pgid = proc.pid
    if pgid <= 0 or pgid != proc.pid or pgid == os.getpgid(0):
        raise RuntimeError("refusing to signal a process group outside the scraper session")
    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            proc.wait()
            return
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run_scraper(run_session: str) -> None:
    global _defer_sigterm, _sigterm_pending
    proc = None
    _defer_sigterm = True
    try:
        try:
            proc = subprocess.Popen(
                [sys.executable, str(REPO_ROOT / "scripts/scrape_native.py"),
                 "--scene", "all", "--browser-session", run_session],
                cwd=REPO_ROOT, start_new_session=True,
            )
        finally:
            _defer_sigterm = False
        if _sigterm_pending:
            _sigterm_pending = False
            raise _Terminated("received SIGTERM")
        status = proc.wait(timeout=SCRAPE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        if proc is not None:
            _terminate_scraper(proc)
        raise RuntimeError(f"native scraper timed out after {SCRAPE_TIMEOUT_SECONDS}s") from exc
    except BaseException:
        if proc is not None:
            _terminate_scraper(proc)
        raise
    if status:
        raise RuntimeError(f"native scraper exited {status}")


def _stage_and_publish(base_sha: str, stage_dir: Path) -> None:
    _require_main()
    if _run_git("rev-parse", "HEAD").stdout.strip() != base_sha:
        raise RuntimeError("local HEAD moved during native scrape")
    paths = _status_paths()
    _require_native_paths(paths)
    if not paths:
        return
    stage_dir.mkdir()
    for path in paths:
        source = REPO_ROOT / path
        if source.parent.resolve() != source.parent or not stat.S_ISREG(os.lstat(source).st_mode):
            raise RuntimeError(f"expected a regular generated file: {path}")
        staged = stage_dir / path
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, staged)

    _run_git("fetch", "origin", "main")
    overlap = _run_git("diff", "--name-only", f"{base_sha}..origin/main", "--", *DATA_DIRS)
    if overlap.stdout:
        raise RuntimeError("origin/main changed native data during the scrape")
    _reset_to_origin()
    for path in paths:
        destination = REPO_ROOT / path
        if destination.parent.resolve() != destination.parent:
            raise RuntimeError(f"symlinked destination directory: {destination.parent}")
        if destination.exists() or destination.is_symlink():
            if not stat.S_ISREG(os.lstat(destination).st_mode):
                raise RuntimeError(f"expected a regular destination file: {path}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(stage_dir / path, destination)

    _run_git("add", "--", *paths)
    raw = _run_git("diff", "--cached", "--raw", "-z", "--no-renames").stdout
    if not raw:
        return
    entries = iter(raw.split("\0")[:-1])
    for metadata, path in zip(entries, entries, strict=True):
        _require_native_paths([path])
        if metadata.split()[1] != "100644":
            raise RuntimeError(f"expected staged mode 100644: {path}")
    _run_git("commit", "-m", f"{UPDATE_SUBJECT}{date.today()}")
    _run_git("push", "origin", "main")


def _rollback() -> None:
    if _check_recovery():
        _reset_to_origin()


def _update(lock: PipelineLock) -> None:
    cache_dir = REPO_ROOT / ".cache" / "native"
    active_session = cache_dir / "active-session.json"
    stage_dir = cache_dir / f"stage-{os.getpid()}"
    run_session = f"rva-native-{os.getpid()}-{secrets.token_hex(4)}"
    base_sha = None
    try:
        lock.run_fenced(lambda: _prepare_session(active_session, run_session))
        base_sha = lock.run_fenced(_preflight)
        _run_scraper(run_session)
        lock.run_fenced(lambda: _stage_and_publish(base_sha, stage_dir))
    except LockHeldError:
        raise
    except (Exception, KeyboardInterrupt, _Terminated):
        if base_sha is not None:
            try:
                lock.run_fenced(_rollback)
            except Exception as exc:
                print(f"Native updater rollback skipped or failed: {exc}", file=sys.stderr)
        raise
    finally:
        _close_browser_session(run_session)
        shutil.rmtree(stage_dir, ignore_errors=True)
        try:
            lock.run_fenced(lambda: active_session.unlink(missing_ok=True))
        except LockHeldError as exc:
            print(exc, file=sys.stderr)


def _handle_sigterm(_signum, _frame) -> None:
    global _sigterm_pending
    if _defer_sigterm:
        _sigterm_pending = True
        return
    raise _Terminated("received SIGTERM")


def main() -> int:
    global _defer_sigterm, _sigterm_pending
    os.chdir(REPO_ROOT)
    _defer_sigterm = False
    _sigterm_pending = False
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        with PipelineLock(REPO_ROOT / ".cache/native-update.lock", stale_seconds=LOCK_STALE_SECONDS) as lock:
            _update(lock)
    except (OSError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt, _Terminated) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else exc
        print(f"Native update failed: {detail}", file=sys.stderr)
        return 143 if isinstance(exc, _Terminated) else 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
