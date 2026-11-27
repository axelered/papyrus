import socket
import sys
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path

import pytest

from server.utils import pool as pool_module
from server.utils import sandbox
from server.utils.pool import PoolFailed, ProcessPool
from test.utils import workers

# AF_PACKET and AF_NETLINK by number: the constants exist only on Linux, where the tests run
NETWORK_FAMILIES = [socket.AF_INET, socket.AF_INET6, 17, 16]

linux = pytest.mark.skipif(sys.platform != 'linux', reason='seccomp is Linux only')


@pytest.fixture(scope='module')
async def filtered() -> AsyncIterator[ProcessPool]:
    async with ProcessPool('filtered', processes=1, timeout=5) as pool:
        yield pool


@linux
@pytest.mark.anyio
@pytest.mark.parametrize('family', NETWORK_FAMILIES, ids=['inet', 'inet6', 'packet', 'netlink'])
async def test_worker_cannot_open_network_sockets(filtered: ProcessPool, family: int):
    assert await filtered.run(workers.open_socket, family) == 'EPERM'


@linux
@pytest.mark.anyio
async def test_worker_keeps_unix_sockets(filtered: ProcessPool):
    assert await filtered.run(workers.open_socket, socket.AF_UNIX) == 'ok'


@linux
@pytest.mark.anyio
async def test_worker_cannot_set_up_io_uring(filtered: ProcessPool):
    assert await filtered.run(workers.io_uring_setup) == 'EPERM'


@linux
@pytest.mark.anyio
async def test_worker_inherits_no_inet_sockets(filtered: ProcessPool):
    listener = socket.create_server(('127.0.0.1', 0))
    try:
        assert await filtered.run(workers.inet_descriptors) == []
    finally:
        listener.close()


@linux
@pytest.mark.anyio
async def test_network_pool_opens_sockets():
    async with ProcessPool('network', processes=1, timeout=5, network=True) as pool:
        assert await pool.run(workers.open_socket, socket.AF_INET) == 'ok'


@pytest.mark.anyio
async def test_unhardened_worker_replaces_the_pool():
    async with ProcessPool('replaced', processes=1, timeout=5) as pool:
        before = await pool.run(workers.pid)
        pool._unhardened.set()

        assert await pool.run(workers.pid) != before
        assert not pool._unhardened.is_set()


def test_task_refuses_an_unhardened_worker(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, '_hardened', False)

    with pytest.raises(sandbox.SandboxError, match='not sandboxed'):
        pool_module._task(workers.add, 1, 2)


def test_task_runs_in_a_hardened_worker(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, '_hardened', True)

    assert pool_module._task(workers.add, 1, 2) == 3


class _Shared:
    """In-process stand-ins for the multiprocessing primitives `_initialize` writes to"""

    def __init__(self):
        import multiprocessing

        self.ready = multiprocessing.Semaphore(0)
        self.error = multiprocessing.Array('c', pool_module.ERROR_SIZE)
        self.unhardened = multiprocessing.Event()


def test_failed_hardening_skips_the_initializer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def fail(_: bool) -> None:
        raise sandbox.SandboxError('network filter failed (OSError: denied)')

    monkeypatch.setattr(sandbox, 'harden', fail)
    shared = _Shared()

    pool_module._initialize(
        'test', False, partial(workers.mark, str(tmp_path)), shared.ready, shared.error, shared.unhardened
    )

    assert shared.unhardened.is_set()
    assert shared.ready.acquire(block=False)
    assert shared.error.value.startswith(b'SandboxError: network filter failed')
    assert list(tmp_path.iterdir()) == []


def test_failed_initializer_keeps_the_worker_hardened(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, 'harden', lambda _: None)
    shared = _Shared()

    pool_module._initialize('test', False, workers.fail_init, shared.ready, shared.error, shared.unhardened)

    assert not shared.unhardened.is_set()
    assert shared.error.value == b'RuntimeError: init failed'


@pytest.mark.anyio
async def test_sandbox_error_in_a_task_is_pool_failure():
    async with ProcessPool('refused', processes=1, timeout=5) as pool:
        with pytest.raises(PoolFailed, match='not sandboxed'):
            await pool.run(workers.raise_sandbox)
