from pathlib import Path

import httpx
import pytest
from fsspec import AbstractFileSystem

from server.errors import DestinationFailed, SourceNotFound, SourceTooLarge
from server.io.locations import HttpLocation, PartLocation, S3Location
from server.io.workspace import Workspace
from test.fixtures.http import FetcherFactory

pytestmark = pytest.mark.anyio


def _s3(s3_fs: AbstractFileSystem, path: str) -> S3Location:
    return S3Location(f's3://store/{path}', s3_fs, path, max_file_size=10)


async def test_http_get_reports_fetch(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: httpx.Response(200, content=b'remote'))

    materialized = await HttpLocation('https://example.com/a.txt', fetcher).get(workspace)

    assert materialized.path.read_bytes() == b'remote'
    assert materialized.uri == 'https://example.com/a.txt'
    assert materialized.fetched is not None
    assert (materialized.fetched.url, materialized.fetched.status) == ('https://example.com/a.txt', 200)


async def test_part_get_without_copy(workspace: Workspace, tmp_path: Path):
    part = tmp_path / 'upload.pdf'

    materialized = await PartLocation('file://file', part).get(workspace)

    assert (materialized.path, materialized.uri, materialized.fetched) == (part, 'file://file', None)


async def test_s3_get(s3_fs: AbstractFileSystem, workspace: Workspace):
    s3_fs.pipe('bucket/dir/doc.html', b'<p>hi</p>')

    materialized = await _s3(s3_fs, 'bucket/dir/doc.html').get(workspace)

    assert materialized.path.read_bytes() == b'<p>hi</p>'
    assert materialized.path.name == 'doc.html'
    assert materialized.path.is_relative_to(workspace.path)
    assert (materialized.uri, materialized.fetched) == ('s3://store/bucket/dir/doc.html', None)


@pytest.mark.parametrize('remote', ['bucket/missing.txt', 'bucket'])
async def test_s3_missing_or_directory_is_not_found(s3_fs: AbstractFileSystem, workspace: Workspace, remote: str):
    s3_fs.pipe('bucket/other.txt', b'x')

    with pytest.raises(SourceNotFound):
        await _s3(s3_fs, remote).get(workspace)


async def test_s3_oversized_source_is_rejected(s3_fs: AbstractFileSystem, workspace: Workspace):
    s3_fs.pipe('bucket/big.txt', b'x' * 11)

    with pytest.raises(SourceTooLarge):
        await _s3(s3_fs, 'bucket/big.txt').get(workspace)


async def test_s3_put(s3_fs: AbstractFileSystem, tmp_path: Path):
    local = tmp_path / 'out.md'
    local.write_text('# hi')

    delivered = await _s3(s3_fs, 'out/doc.md').put(local, 'text/markdown')

    assert (delivered.uri, delivered.size) == ('s3://store/out/doc.md', 4)
    assert s3_fs.cat('out/doc.md') == b'# hi'
    assert s3_fs.info('out/doc.md')['ContentType'] == 'text/markdown'


async def test_s3_put_to_missing_bucket_fails(s3_fs: AbstractFileSystem, tmp_path: Path):
    local = tmp_path / 'out.md'
    local.write_text('# hi')

    with pytest.raises(DestinationFailed):
        await _s3(s3_fs, 'absent/doc.md').put(local, 'text/markdown')


async def test_s3_put_failure_is_wrapped(s3_fs: AbstractFileSystem, tmp_path: Path):
    with pytest.raises(DestinationFailed):
        await _s3(s3_fs, 'out/doc.md').put(tmp_path / 'absent.md', 'text/markdown')
