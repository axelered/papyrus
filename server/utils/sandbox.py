import errno
import logging
import socket
import sys

logger = logging.getLogger('papyrus.sandbox')

_hardened = False


class SandboxError(RuntimeError):
    """The worker could not restrict itself, or a task reached a worker that is not restricted"""


def harden(network: bool = False) -> None:
    """Restricts the calling process before it loads any library; idempotent (specs/architecture.md, Worker Hardening)

    Without `network`, sockets other than AF_UNIX and io_uring fail with EPERM. A no-op off Linux, where seccomp
    does not exist; on Linux every failure raises SandboxError, never a silent skip.
    """
    global _hardened
    if _hardened:
        return
    if not network:
        if sys.platform == 'linux':
            _deny_network()
        else:
            logger.debug('no seccomp on %s, network filter skipped', sys.platform)
    _hardened = True


def hardened() -> bool:
    return _hardened


def _deny_network() -> None:
    try:
        import pyseccomp as seccomp

        rules = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
        # every thread of the worker, also those a library started before the filter
        rules.set_attr(seccomp.Attr.CTL_TSYNC, 1)
        # allowlist on the domain: inet, raw, packet and netlink alike, pebble only needs pipes and AF_UNIX
        rules.add_rule(seccomp.ERRNO(errno.EPERM), 'socket', seccomp.Arg(0, seccomp.NE, socket.AF_UNIX))
        # io_uring creates sockets (IORING_OP_SOCKET) without passing through the socket rule
        rules.add_rule(seccomp.ERRNO(errno.EPERM), 'io_uring_setup')
        # load also sets NO_NEW_PRIVS, needed as non-root
        rules.load()
    except Exception as e:
        raise SandboxError(f'network filter failed ({type(e).__name__}: {e})') from None
