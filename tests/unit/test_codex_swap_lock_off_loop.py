"""The Codex swap lock takes and frees its lock off the event loop.

A coroutine takes the swap lock (jacked.codex.switching) with no file work on
the event loop thread. A task that is cancelled during the acquire still
frees the lock, and a late release that fails is logged. The other Codex
switch tests are in test_codex_switching.py.
"""

import asyncio
import threading

import pytest

from jacked.codex import switching as sw


def test_the_off_loop_swap_lock_takes_and_frees_the_lock_in_worker_threads(tmp_path, monkeypatch):
    """A coroutine takes the lock with no file work on the event loop thread."""
    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    threads: list[tuple[str, int]] = []
    real_acquire, real_release = sw.pid_lockdir.try_acquire, sw.pid_lockdir.release
    monkeypatch.setattr(
        sw.pid_lockdir, "try_acquire",
        lambda path: threads.append(("acquire", threading.get_ident())) or real_acquire(path),
    )
    monkeypatch.setattr(
        sw.pid_lockdir, "release",
        lambda path: threads.append(("release", threading.get_ident())) or real_release(path),
    )

    async def main():
        async with sw._codex_swap_lock_off_loop(base, retries=1) as acquired:
            held = lock_dir.exists()
        return acquired, held, threading.get_ident()

    acquired, held, loop_thread = asyncio.run(main())

    assert acquired is True and held is True
    assert not lock_dir.exists()
    assert [name for name, _ in threads] == ["acquire", "release"]
    assert loop_thread not in {thread for _, thread in threads}


def test_the_off_loop_swap_lock_is_freed_when_the_task_is_cancelled_during_the_acquire(
    tmp_path, monkeypatch
):
    """A cancel that lands while the acquire runs never leaves the lock taken."""
    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    started, finish, taken = threading.Event(), threading.Event(), threading.Event()
    real_acquire = sw.pid_lockdir.try_acquire

    def slow_acquire(path):
        started.set()
        finish.wait(timeout=5)
        result = real_acquire(path)
        taken.set()
        return result

    monkeypatch.setattr(sw.pid_lockdir, "try_acquire", slow_acquire)
    # Keep each lock object alive: a lock that only garbage collection closes
    # is freed late, on whatever thread drops it. The wrapper must free it.
    kept = []
    real_lock = sw._codex_swap_lock
    monkeypatch.setattr(
        sw, "_codex_swap_lock", lambda *a, **k: kept.append(real_lock(*a, **k)) or kept[-1]
    )

    async def main():
        async def take():
            async with sw._codex_swap_lock_off_loop(base, retries=1):
                pytest.fail("the body must not run after a cancel")

        task = asyncio.create_task(take())
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        finish.set()
        assert await asyncio.to_thread(taken.wait, 5)
        # The late release runs in a worker thread after the acquire ends.
        for _ in range(500):
            if not lock_dir.exists():
                return True
            await asyncio.sleep(0.01)
        return False

    assert asyncio.run(main()) is True


def test_a_late_release_that_fails_is_logged(tmp_path, monkeypatch, caplog):
    """A failed late release is not a silent "exception never retrieved"."""
    base = tmp_path / ".codex"
    started, finish, released = threading.Event(), threading.Event(), threading.Event()
    real_acquire = sw.pid_lockdir.try_acquire

    def slow_acquire(path):
        started.set()
        finish.wait(timeout=5)
        return real_acquire(path)

    def failing_release(path):
        released.set()
        raise OSError("disk gone")

    monkeypatch.setattr(sw.pid_lockdir, "try_acquire", slow_acquire)
    monkeypatch.setattr(sw.pid_lockdir, "release", failing_release)

    async def main():
        async def take():
            async with sw._codex_swap_lock_off_loop(base, retries=1):
                pytest.fail("the body must not run after a cancel")

        task = asyncio.create_task(take())
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        finish.set()
        assert await asyncio.to_thread(released.wait, 5)
        # The done callback of the release runs on the loop after the thread ends.
        for _ in range(500):
            if "late release of the Codex swap lock failed" in caplog.text:
                return True
            await asyncio.sleep(0.01)
        return False

    with caplog.at_level("WARNING", logger=sw.logger.name):
        assert asyncio.run(main()) is True
    record = next(r for r in caplog.records if "late release" in r.getMessage())
    assert record.levelname == "WARNING"
