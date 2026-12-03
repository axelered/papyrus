import asyncio
import logging
import multiprocessing
from collections.abc import Callable
from typing import Any, Self

import pebble

from server.utils import sandbox
from server.utils.problem import ProblemError

logger = logging.getLogger('papyrus.pool')

# how often `start()` checks for initialized workers
READY_POLL = 0.05
# bytes of the first initializer error shared with the parent, NUL terminated
ERROR_SIZE = 512


class PoolTimeout(TimeoutError):
    """A task exceeded the pool timeout, its worker was killed"""


class PoolFailed(RuntimeError):
    """A worker died or a task raised something other than ProblemError"""


class ProcessPool:
    """pebble pool started by `start()` or lazily by the first task

    A timed out or cancelled task kills its worker, which pebble then replaces. Every new worker first hardens itself
    (`sandbox.harden`, required: without `network` it cannot open inet sockets), then runs `initializer` (top-level,
    no arguments; use `functools.partial`; best effort warmup) before its first task (specs/architecture.md, Worker
    Hardening).
    """

    def __init__(
        self,
        name: str,
        processes: int,
        timeout: float,
        max_tasks: int = 0,
        initializer: Callable[[], None] | None = None,
        network: bool = False,
    ):
        self.name = name
        self.processes = processes
        self.timeout = timeout
        self.max_tasks = max_tasks
        self.initializer = initializer
        self.network = network
        self._pool: pebble.ProcessPool | None = None
        # pebble kills the worker of any dispatched task it finds cancelled: extra tasks wait here, where cancel is free
        self._slots = asyncio.Semaphore(processes)
        self._ready: Any = None
        self._error: Any = None
        # set by a worker that failed to harden: the pool is replaced on the next run, never used as it is
        self._unhardened: Any = None

    @property
    def started(self) -> bool:
        return self._pool is not None

    async def start(self) -> None:
        """Starts every worker and returns once each has run the initializer; PoolFailed if one failed"""
        # pebble spawns all workers on the first task
        await self.run(_noop)
        initialized = 0
        while initialized < self.processes and not self._error.value:
            if self._ready.acquire(block=False):
                initialized += 1
            else:
                await asyncio.sleep(READY_POLL)
        if error := self._error.value:
            raise PoolFailed(f'{self.name} worker initialization failed ({error.decode(errors="replace")})')

    async def run[T](self, fn: Callable[..., T], *args: Any) -> T:
        """Worker functions must be top-level and should raise ProblemError, other errors become PoolFailed"""
        async with self._slots:
            # a worker that dies while the pool is idle breaks the whole pool for good; closing it also stops the others
            if self._pool is not None and not self._pool.active:
                logger.warning('%s pool is broken, replacing it', self.name)
                await self.aclose()
            elif self._pool is not None and self._unhardened.is_set():
                logger.error('%s worker is not sandboxed, replacing the pool', self.name)
                await self.aclose()
            try:
                future = self._ensure().schedule(_task, args=(fn, *args), timeout=self.timeout)
                return await asyncio.wrap_future(future)
            except asyncio.CancelledError:
                future.cancel()
                raise
            except TimeoutError as e:
                raise PoolTimeout(f'{self.name} exceeded {self.timeout}s') from e
            except pebble.ProcessExpired as e:
                logger.warning('%s worker died with exit code %s', self.name, e.exitcode)
                raise PoolFailed(f'{self.name} worker died') from e
            except ProblemError:
                raise
            except sandbox.SandboxError as e:
                raise PoolFailed(f'{self.name} worker is not sandboxed') from e
            except Exception as e:
                logger.warning('%s task failed', self.name, exc_info=e)
                raise PoolFailed(f'{self.name} failed ({type(e).__name__})') from e

    async def aclose(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.stop()
            # join blocks until every worker has exited
            await asyncio.to_thread(pool.join)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def _ensure(self) -> pebble.ProcessPool:
        if self._pool is None:
            logger.info('starting %s pool with %s processes', self.name, self.processes)
            context = multiprocessing.get_context()
            self._ready, self._error = context.Semaphore(0), context.Array('c', ERROR_SIZE)
            self._unhardened = context.Event()
            self._pool = pebble.ProcessPool(
                max_workers=self.processes,
                max_tasks=self.max_tasks,
                initializer=_initialize,
                initargs=(self.name, self.network, self.initializer, self._ready, self._error, self._unhardened),
                context=context,
            )
        return self._pool


def _initialize(
    name: str, network: bool, initializer: Callable[[], None] | None, ready: Any, error: Any, unhardened: Any
) -> None:
    """Never raises: a raising pebble initializer exits the worker, which breaks the whole pool or respawns in a loop

    Hardening is required: on failure the initializer is skipped, the parent replaces the pool and `_task` refuses
    every task. The initializer is best effort: a recycled worker that fails it stays up and its tasks retry their own
    lazy setup. The first error is shared with the parent, which logs it formatted; the worker log goes to the last
    resort stderr handler. todo: configure logging in pool workers (format, level) so worker logs match the parent.
    """
    try:
        try:
            sandbox.harden(network)
        except Exception:
            unhardened.set()
            raise
        if initializer is not None:
            initializer()
    except Exception as e:
        logger.exception('%s worker initialization failed', name)
        with error.get_lock():
            if not error.value:
                error.value = f'{type(e).__name__}: {e}'.encode()[: ERROR_SIZE - 1]
    finally:
        ready.release()


def _task[T](fn: Callable[..., T], *args: Any) -> T:
    """What `run()` schedules: no task ever runs in a worker that failed to harden"""
    if not sandbox.hardened():
        raise sandbox.SandboxError('worker is not sandboxed')
    return fn(*args)


def _noop() -> None:
    pass
