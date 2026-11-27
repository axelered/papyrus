import os
import time
from pathlib import Path

from server.errors import UnsupportedFormat


def add(a: int, b: int) -> int:
    return a + b


def pid() -> int:
    return os.getpid()


def sleep(seconds: float) -> None:
    time.sleep(seconds)


def raise_papyrus() -> None:
    raise UnsupportedFormat('nope')


def raise_generic() -> None:
    raise KeyError('internal')


def crash() -> None:
    os._exit(3)


def mark(directory: str) -> None:
    """Initializer: one file per initialized worker"""
    (Path(directory) / str(os.getpid())).touch()


def fail_init() -> None:
    raise RuntimeError('init failed')


def open_socket(family: int) -> str:
    """'ok' or the errno name the socket call failed with"""
    import errno
    import socket

    try:
        socket.socket(family, socket.SOCK_STREAM).close()
    except OSError as e:
        return errno.errorcode.get(e.errno or 0, str(e.errno))
    return 'ok'


def io_uring_setup() -> str:
    """The errno name of a raw io_uring_setup with a null params pointer, which only the filter answers with EPERM"""
    import ctypes
    import errno

    libc = ctypes.CDLL(None, use_errno=True)
    # x86_64 syscall number, the image is amd64 only
    if libc.syscall(425, 1, None) == -1:
        return errno.errorcode.get(ctypes.get_errno(), '?')
    return 'ok'


def inet_descriptors() -> list[int]:
    """Open descriptors that are inet sockets"""
    import socket

    found = []
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        try:
            if not os.readlink(f'/proc/self/fd/{fd}').startswith('socket:'):
                continue
            sock = socket.socket(fileno=fd)
        except OSError:
            continue
        try:
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                found.append(fd)
        finally:
            sock.detach()
    return found


def raise_sandbox() -> None:
    from server.utils.sandbox import SandboxError

    raise SandboxError('worker is not sandboxed')
