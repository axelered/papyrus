from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ByteSize

from server.config import Config, LimitsConfig, S3Connector, Settings, WorkersConfig
from server.factory import create_app

API_KEY = 'test-key'


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(api_key=f'old-key,{API_KEY}', config=tmp_path / 'absent.yml')


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    return tmp_path / 'work'


@pytest.fixture
def max_file_size() -> ByteSize:
    """`limits.max_file_size`, parametrized by the tests of a limit"""
    return LimitsConfig().max_file_size


@pytest.fixture
def config(work_dir: Path, max_file_size: int, s3_connectors: dict[str, S3Connector]) -> Config:
    return Config(
        workers=WorkersConfig(processes=1, warmup=False),
        limits=LimitsConfig(tmp_dir=work_dir, max_file_size=max_file_size),
        connectors=s3_connectors,
    )


@pytest.fixture
def app(settings: Settings, config: Config) -> FastAPI:
    return create_app(settings=settings, config=config)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def auth_headers() -> dict[str, str]:
    return {'Authorization': f'Bearer {API_KEY}'}
