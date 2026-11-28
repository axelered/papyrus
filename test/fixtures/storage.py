from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fsspec import AbstractFileSystem
from moto.server import ThreadedMotoServer

from server.config import S3Connector
from server.io.locations import s3_filesystem
from server.io.workspace import Workspace

REGION = 'eu-central-1'  # us-east-1 rejects an explicit location constraint on bucket creation
BUCKETS = ('bucket', 'docs', 'out', 'shots', 'site', 'thumbs')


@pytest.fixture(scope='session')
def s3_endpoint() -> Iterator[str]:
    """moto S3 server: s3fs runs on aiobotocore, which the in-process `mock_aws` does not patch"""
    server = ThreadedMotoServer(ip_address='127.0.0.1', port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    yield f'http://{host}:{port}'
    server.stop()


@pytest.fixture(scope='session')
def s3_connectors(s3_endpoint: str) -> dict[str, S3Connector]:
    connector = S3Connector(
        type='s3', endpoint=s3_endpoint, region=REGION, access_key_id='test', secret_access_key='test'
    )
    return {'store': connector}


@pytest.fixture
def s3_fs(s3_endpoint: str, s3_connectors: dict[str, S3Connector]) -> AbstractFileSystem:
    """The `store` connector filesystem over an empty moto with the test buckets"""
    httpx.post(f'{s3_endpoint}/moto-api/reset').raise_for_status()
    filesystem = s3_filesystem(s3_connectors['store'])
    filesystem.invalidate_cache()
    for bucket in BUCKETS:
        filesystem.mkdir(bucket)
    return filesystem


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Workspace]:
    with Workspace(tmp_path / 'work') as workspace:
        yield workspace
