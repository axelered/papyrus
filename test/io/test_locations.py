from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fsspec import AbstractFileSystem

from server.errors import DestinationFailed, SourceFetchFailed, SourceNotFound, SourceTooLarge
from server.io.locations import (
    HttpLocation,
    PartLocation,
    S3Location,
    S3PresignedLocation,
    SizeLimit,
    s3_filesystem,
)
from server.io.workspace import Workspace
from server.types.storage import S3Connection
from test.fixtures.http import FetcherFactory
from test.fixtures.storage import REGION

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


@pytest.mark.parametrize('size', [None, 1])
async def test_s3_understated_size_stops_the_download(
    s3_fs: AbstractFileSystem, workspace: Workspace, monkeypatch: pytest.MonkeyPatch, size: int | None
):
    s3_fs.pipe('bucket/big.txt', b'x' * 11)
    info = s3_fs.info
    monkeypatch.setattr(s3_fs, 'info', lambda path, **kwargs: {**info(path, **kwargs), 'size': size})

    with pytest.raises(SourceTooLarge):
        await _s3(s3_fs, 'bucket/big.txt').get(workspace)

    assert all(path.stat().st_size == 0 for path in workspace.path.rglob('*') if path.is_file())


def test_size_limit_stops_a_stream_without_length():
    limit = SizeLimit(10)
    limit.set_size(None)
    limit.relative_update(10)

    with pytest.raises(SourceTooLarge):
        limit.relative_update(1)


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


def _inline(s3_endpoint: str, path: str, **keys: str) -> S3Location:
    filesystem = s3_filesystem(S3Connection(endpoint=s3_endpoint, region=REGION, **keys), inline=True)
    return S3Location(f'{s3_endpoint}/{path}', filesystem, path, max_file_size=10, owned=True)


async def test_inline_anonymous_get(s3_fs: AbstractFileSystem, s3_endpoint: str, workspace: Workspace):
    s3_fs.pipe_file('bucket/public.txt', b'public', ACL='public-read')
    location = _inline(s3_endpoint, 'bucket/public.txt')

    try:
        materialized = await location.get(workspace)
    finally:
        await location.aclose()

    assert materialized.path.read_bytes() == b'public'


async def test_inline_anonymous_cannot_read_private_objects(
    s3_fs: AbstractFileSystem, s3_endpoint: str, workspace: Workspace
):
    s3_fs.pipe('bucket/private.txt', b'private')
    location = _inline(s3_endpoint, 'bucket/private.txt')

    with pytest.raises(SourceFetchFailed):
        await location.get(workspace)
    await location.aclose()


async def test_inline_put_and_close(s3_fs: AbstractFileSystem, s3_endpoint: str, tmp_path: Path):
    local = tmp_path / 'out.md'
    local.write_text('# hi')
    location = _inline(s3_endpoint, 'out/doc.md', access_key_id='test', secret_access_key='test')

    delivered = await location.put(local, 'text/markdown')
    await location.aclose()

    assert delivered.uri == f'{s3_endpoint}/out/doc.md'
    assert s3_fs.cat('out/doc.md') == b'# hi'


async def test_close_of_an_unused_inline_location_is_a_noop(s3_endpoint: str):
    await _inline(s3_endpoint, 'out/doc.md').aclose()


SIGNED = 'https://s3.test/bucket/dir/doc.pdf?X-Amz-Signature=secret'
Handler = Callable[[httpx.Request], httpx.Response]


def _presigned(handler: Handler, url: str = SIGNED) -> S3PresignedLocation:
    return S3PresignedLocation(url, httpx.AsyncClient(transport=httpx.MockTransport(handler)), max_file_size=10)


async def test_presigned_get(workspace: Workspace):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=b'%PDF')

    materialized = await _presigned(handler).get(workspace)

    assert materialized.path.read_bytes() == b'%PDF'
    assert materialized.path.name == 'doc.pdf'
    assert (materialized.uri, materialized.fetched) == ('https://s3.test/bucket/dir/doc.pdf', None)
    assert [(r.method, str(r.url)) for r in requests] == [('GET', SIGNED)]


@pytest.mark.parametrize(
    ('response', 'error'),
    [
        (httpx.Response(404), SourceNotFound),
        (httpx.Response(403, text='<Error>SignatureDoesNotMatch secret</Error>'), SourceFetchFailed),
        (httpx.Response(307, headers={'location': 'https://elsewhere.test/a'}), SourceFetchFailed),
        (httpx.Response(200, content=b'x' * 11), SourceTooLarge),
        (httpx.Response(200, headers={'content-length': '11'}), SourceTooLarge),
    ],
)
async def test_presigned_get_failures(workspace: Workspace, response: httpx.Response, error: type[Exception]):
    with pytest.raises(error) as raised:
        await _presigned(lambda request: response).get(workspace)

    assert 'secret' not in str(raised.value)


async def test_presigned_get_transport_error_hides_the_url(workspace: Workspace):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('refused', request=request)

    with pytest.raises(SourceFetchFailed) as raised:
        await _presigned(handler).get(workspace)

    assert 'secret' not in str(raised.value)
    assert raised.value.__cause__ is None


async def test_presigned_put(tmp_path: Path):
    local = tmp_path / 'out.md'
    local.write_bytes(b'# hi' * 1000)
    requests: list[tuple[httpx.Request, bytes]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request, await request.aread()))
        return httpx.Response(200)

    delivered = await _presigned(handler).put(local, 'text/markdown')

    assert (delivered.uri, delivered.size) == ('https://s3.test/bucket/dir/doc.pdf', 4000)
    ((request, body),) = requests
    assert (request.method, str(request.url), body) == ('PUT', SIGNED, b'# hi' * 1000)
    assert request.headers['content-length'] == '4000'
    assert request.headers['content-type'] == 'text/markdown'
    assert 'transfer-encoding' not in request.headers


@pytest.mark.parametrize('status', [301, 403, 500])
async def test_presigned_put_failure_hides_storage_errors(tmp_path: Path, status: int):
    local = tmp_path / 'out.md'
    local.write_text('# hi')
    response = httpx.Response(status, text='<Error>secret</Error>', headers={'location': 'https://x.test'})

    with pytest.raises(DestinationFailed, match=f'returned HTTP {status}') as raised:
        await _presigned(lambda request: response).put(local, 'text/markdown')

    assert 'secret' not in str(raised.value)


async def test_presigned_put_transport_error(tmp_path: Path):
    local = tmp_path / 'out.md'
    local.write_text('# hi')

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout('slow', request=request)

    with pytest.raises(DestinationFailed, match='ReadTimeout') as raised:
        await _presigned(handler).put(local, 'text/markdown')

    assert 'secret' not in str(raised.value)
