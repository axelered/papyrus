import os
from pathlib import Path

import pytest

from server.utils.cpu import available_cpus

CPUS = os.process_cpu_count() or 1


def _cpu_max(tmp_path: Path, content: str) -> Path:
    path = tmp_path / 'cpu.max'
    path.write_text(content)
    return path


def test_without_cgroup_uses_affinity(tmp_path: Path):
    assert available_cpus(tmp_path / 'missing') == CPUS


def test_unlimited_uses_affinity(tmp_path: Path):
    assert available_cpus(_cpu_max(tmp_path, 'max 100000\n')) == CPUS


@pytest.mark.parametrize(('quota', 'expected'), [(100000, 1), (150000, 1), (50000, 1)])
def test_limit_rounds_down_to_at_least_one(tmp_path: Path, quota: int, expected: int):
    assert available_cpus(_cpu_max(tmp_path, f'{quota} 100000\n')) == expected


def test_limit_never_exceeds_affinity(tmp_path: Path):
    assert available_cpus(_cpu_max(tmp_path, f'{(CPUS + 8) * 100000} 100000\n')) == CPUS


def test_malformed_file_uses_affinity(tmp_path: Path):
    assert available_cpus(_cpu_max(tmp_path, 'garbage')) == CPUS
