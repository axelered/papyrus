import os
from pathlib import Path

# cgroup v2, the default of Docker and Kubernetes; cgroup v1 hosts fall back to the CPUs the process may run on
CPU_MAX = Path('/sys/fs/cgroup/cpu.max')


def available_cpus(cpu_max: Path = CPU_MAX) -> int:
    """CPUs this process can use: its affinity, capped by the container CPU limit (quota / period, rounded down)"""
    cpus = os.process_cpu_count() or 1
    try:
        quota, period = cpu_max.read_text().split()
    except (OSError, ValueError):
        return cpus
    if quota == 'max':
        return cpus
    # a fractional limit rounds down: an extra worker would share the CPU and push slow files over their timeout
    return max(1, min(cpus, int(quota) // int(period)))
