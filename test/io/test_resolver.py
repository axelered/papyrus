from pathlib import Path

import httpx
import pytest

from server.config import LocationsConfig, S3Connector
from server.errors import LocationForbidden, UnknownConnector, UnsupportedUri
from server.io.locations import HttpLocation, PartLocation, S3Location, S3PresignedLocation
from server.io.resolver import Direction, Resolver
from server.types.storage import S3Locator, S3PresignedLocator
from server.utils.problem import ValidationFailed
from test.fixtures.http import FetcherFactory

SOURCE, DESTINATION = Direction.SOURCE, Direction.DESTINATION


@pytest.fixture
def make_resolver(s3_connectors: dict[str, S3Connector], make_fetcher: FetcherFactory):
    def make(**locations: bool) -> Resolver:
        fetcher = make_fetcher(lambda request: httpx.Response(200, content=b'remote'))
        presigned = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
        return Resolver(s3_connectors, LocationsConfig(**locations), fetcher, presigned, max_file_size=10)

    return make


@pytest.fixture
def resolver(make_resolver) -> Resolver:
    return make_resolver()


def test_resolves_connector_uri_literally(resolver: Resolver):
    location = resolver.resolve('s3://store/bucket/dir/a b%20?#.pdf', {}, SOURCE)

    assert isinstance(location, S3Location)
    assert location.display == 's3://store/bucket/dir/a b%20?#.pdf'
    assert location._path == 'bucket/dir/a b%20?#.pdf'


def test_resolves_part(resolver: Resolver, tmp_path: Path):
    assert isinstance(resolver.resolve('file://file', {'file': tmp_path / 'a.pdf'}, SOURCE), PartLocation)


@pytest.mark.parametrize('raw', ['http://example.com', 'https://example.com/a.pdf?x=1'])
def test_resolves_http(resolver: Resolver, raw: str):
    location = resolver.resolve(raw, {}, SOURCE)

    assert isinstance(location, HttpLocation)
    assert location.url == raw


def test_caches_connector_filesystem(resolver: Resolver):
    first = resolver.resolve('s3://store/bucket/a', {}, SOURCE)
    second = resolver.resolve('s3://store/bucket/b', {}, SOURCE)

    assert first._filesystem is second._filesystem


@pytest.mark.parametrize(
    'raw',
    [
        'no-scheme',
        '/local/path.pdf',
        'S3://store/bucket/a',
        '1s3://store/bucket/a',
        'ftp://example.com/a',
        'memory://store/bucket/a',
        's3:///bucket/a',
        's3://store',
        's3://store/',
        's3://store/bucket',
        's3://store/bucket/',
        's3://store//a',
        'file://file/extra',
        'file://',
    ],
)
def test_rejects_invalid_uris(resolver: Resolver, raw: str):
    with pytest.raises(UnsupportedUri):
        resolver.resolve(raw, {'file': Path('a')}, SOURCE)


def test_missing_part_is_validation_error(resolver: Resolver):
    with pytest.raises(ValidationFailed):
        resolver.resolve('file://other', {}, SOURCE)


def test_rejects_unknown_connector(resolver: Resolver):
    with pytest.raises(UnknownConnector):
        resolver.resolve('s3://other/bucket/a', {}, SOURCE)


@pytest.mark.parametrize('destination', ['file://file', 'https://example.com/a'])
def test_destination_must_be_writable(resolver: Resolver, destination: str):
    with pytest.raises(LocationForbidden, match='cannot be a destination'):
        resolver.resolve(destination, {'file': Path('a')}, DESTINATION)


def test_connector_is_a_destination(resolver: Resolver):
    assert resolver.resolve('s3://store/out/a.md', {}, DESTINATION).writable


@pytest.mark.parametrize('direction', [SOURCE, DESTINATION])
def test_disabled_connector_uris_are_forbidden(make_resolver, direction: Direction):
    with pytest.raises(LocationForbidden, match='connector URIs are disabled'):
        make_resolver(connector_uris=False).resolve('s3://store/out/a.md', {}, direction)


def test_disabled_connector_uris_keep_http(make_resolver):
    assert isinstance(make_resolver(connector_uris=False).resolve('https://axelered.com/', {}, SOURCE), HttpLocation)


@pytest.mark.parametrize('url', ['https://axelered.com/', 'http://example.com/a'])
def test_page_accepts_http(resolver: Resolver, url: str):
    assert resolver.page(url).url == url


@pytest.mark.parametrize('url', ['s3://store/bucket/a.html', 'file://file', 'axelered.com'])
def test_page_rejects_other_schemes(resolver: Resolver, url: str):
    with pytest.raises(UnsupportedUri):
        resolver.page(url)


@pytest.fixture
def objects(make_resolver) -> Resolver:
    return make_resolver(objects=True)


def _locator(**fields: str) -> S3Locator:
    return S3Locator(type='s3', bucket='bucket', key='dir/a b.pdf', **fields)


@pytest.mark.parametrize('direction', [SOURCE, DESTINATION])
@pytest.mark.parametrize(
    'locator', [_locator(connector='store'), S3PresignedLocator(type='s3presigned', url='https://s3.test/a?X=1')]
)
def test_objects_are_disabled_by_default(resolver: Resolver, locator, direction: Direction):
    with pytest.raises(LocationForbidden, match='location objects are disabled'):
        resolver.resolve(locator, {}, direction)


def test_connector_object_shares_the_connector_filesystem(objects: Resolver):
    location = objects.resolve(_locator(connector='store'), {}, DESTINATION)
    uri = objects.resolve('s3://store/bucket/other', {}, SOURCE)

    assert isinstance(location, S3Location)
    assert location.display == 's3://store/bucket/dir/a b.pdf'
    assert location._path == 'bucket/dir/a b.pdf'
    assert location._filesystem is uri._filesystem
    assert not location._owned


def test_connector_object_works_without_connector_uris(make_resolver):
    resolver = make_resolver(objects=True, connector_uris=False)

    assert resolver.resolve(_locator(connector='store'), {}, SOURCE).readable


def test_connector_object_rejects_unknown_connector(objects: Resolver):
    with pytest.raises(UnknownConnector):
        objects.resolve(_locator(connector='other'), {}, SOURCE)


def test_inline_object_owns_an_uncached_filesystem(objects: Resolver):
    fields = {'endpoint': 'http://minio:9000/', 'access_key_id': 'id', 'secret_access_key': 'secret'}
    first = objects.resolve(_locator(**fields), {}, SOURCE)
    second = objects.resolve(_locator(**fields), {}, SOURCE)

    assert first.display == 'http://minio:9000/bucket/dir/a b.pdf'
    assert first._owned
    assert first._filesystem is not second._filesystem
    assert (first._filesystem.key, first._filesystem.anon) == ('id', False)


def test_inline_object_without_keys_is_anonymous(objects: Resolver):
    location = objects.resolve(_locator(region='eu-west-1'), {}, DESTINATION)

    assert location.display == 'https://s3.eu-west-1.amazonaws.com/bucket/dir/a b.pdf'
    assert location._filesystem.anon


def test_inline_object_display_defaults_to_aws(objects: Resolver):
    assert objects.resolve(_locator(), {}, SOURCE).display == 'https://s3.amazonaws.com/bucket/dir/a b.pdf'


@pytest.mark.parametrize('direction', [SOURCE, DESTINATION])
def test_presigned_object_hides_the_signature(objects: Resolver, direction: Direction):
    url = 'http://10.0.0.5:9000/bucket/a.pdf?X-Amz-Signature=secret#frag'

    location = objects.resolve(S3PresignedLocator(type='s3presigned', url=url), {}, direction)

    assert isinstance(location, S3PresignedLocation)
    assert location.display == 'http://10.0.0.5:9000/bucket/a.pdf'
    assert location._url == url
